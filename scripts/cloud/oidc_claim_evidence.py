#!/usr/bin/env python3
"""Sanitize and validate GitHub OIDC claims without retaining a token."""

from __future__ import annotations

import argparse
import base64
import json
import re
from pathlib import Path
from typing import Any

ALLOWED_OUTPUT = {
    "repository",
    "repository_owner",
    "workflow_ref",
    "event_name",
    "ref",
    "base_ref",
    "sha",
    "run_id",
    "run_attempt",
}
REQUIRED_PROVENANCE = {
    "repository",
    "repository_owner",
    "workflow_ref",
    "event_name",
    "ref",
    "sha",
    "run_id",
    "run_attempt",
}
EXPECTED_REPOSITORY = "seantmyers4-source/FitnessOS"
EXPECTED_OWNER = "seantmyers4-source"
SHA_PATTERN = re.compile(r"[0-9a-f]{40}\Z")
POSITIVE_INTEGER_PATTERN = re.compile(r"[1-9][0-9]*\Z")
EXPECTED_TRUST = [
    {
        "identity": "plan",
        "workflow": (
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-plan.yml"
        ),
        "event": "pull_request",
        "ref_prefix": "refs/pull/",
        "base_ref": "refs/heads/main",
    },
    {
        "identity": "plan",
        "workflow": (
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-plan.yml"
        ),
        "event": "push",
        "ref": "refs/heads/main",
    },
    {
        "identity": "plan",
        "workflow": (
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-drift.yml"
        ),
        "event": "schedule",
        "ref": "refs/heads/main",
    },
    {
        "identity": "plan",
        "workflow": (
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-drift.yml"
        ),
        "event": "workflow_dispatch",
        "ref": "refs/heads/main",
    },
    {
        "identity": "apply",
        "workflow": (
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-apply.yml"
        ),
        "event": "workflow_dispatch",
        "ref": "refs/heads/main",
        "environment": "fitnessos-nonprod",
    },
]


class ClaimError(ValueError):
    """Fail-closed OIDC claim error."""


def decode_payload(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise ClaimError("malformed JWT")
    padded = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded)
        value = json.loads(decoded)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClaimError("malformed JWT payload") from exc
    if not isinstance(value, dict):
        raise ClaimError("claim payload must be an object")
    return value


def sanitize(claims: dict[str, Any]) -> dict[str, Any]:
    return {key: claims.get(key) for key in sorted(ALLOWED_OUTPUT)}


def _nonempty_string_claims(claims: dict[str, Any]) -> bool:
    return all(
        isinstance(claims.get(name), str) and bool(claims[name].strip())
        for name in REQUIRED_PROVENANCE
    )


def _provenance_format_is_valid(claims: dict[str, Any]) -> bool:
    return bool(
        SHA_PATTERN.fullmatch(claims["sha"])
        and POSITIVE_INTEGER_PATTERN.fullmatch(claims["run_id"])
        and POSITIVE_INTEGER_PATTERN.fullmatch(claims["run_attempt"])
    )


def _manifest_trust_is_approved(manifest: dict[str, Any]) -> bool:
    return manifest.get("trust") == EXPECTED_TRUST


def _workflow_parts(workflow_ref: Any) -> tuple[str, str] | None:
    if not isinstance(workflow_ref, str) or workflow_ref.count("@") != 1:
        return None
    workflow, source_ref = workflow_ref.split("@", 1)
    if not workflow or not source_ref:
        return None
    return workflow, source_ref


def _apply_subject_matches(rule: dict[str, Any], claims: dict[str, Any]) -> bool:
    environment = rule.get("environment")
    if environment is None:
        return True
    return claims.get("sub") == (
        f"repo:{EXPECTED_REPOSITORY}:environment:{environment}"
    )


def match_claims(manifest: dict[str, Any], identity: str, claims: dict[str, Any]) -> bool:
    if not isinstance(manifest, dict) or not _manifest_trust_is_approved(manifest):
        return False
    if identity not in {"plan", "apply"} or not _nonempty_string_claims(claims):
        return False
    if not _provenance_format_is_valid(claims):
        return False
    if claims["repository"] != EXPECTED_REPOSITORY:
        return False
    if claims["repository_owner"] != EXPECTED_OWNER:
        return False
    workflow_parts = _workflow_parts(claims["workflow_ref"])
    if workflow_parts is None:
        return False
    workflow, source_ref = workflow_parts
    if source_ref != claims["ref"]:
        return False

    for rule in manifest.get("trust", []):
        if not isinstance(rule, dict):
            return False
        if rule.get("identity") != identity or rule.get("workflow") != workflow:
            continue
        if rule.get("event") != claims["event_name"]:
            continue
        if "ref" in rule and rule["ref"] != claims["ref"]:
            continue
        if "ref_prefix" in rule and not claims["ref"].startswith(rule["ref_prefix"]):
            continue
        if "base_ref" in rule and rule["base_ref"] != claims.get("base_ref"):
            continue
        if not _apply_subject_matches(rule, claims):
            continue
        return True
    return False


def evidence(manifest: dict[str, Any], identity: str, token: str) -> dict[str, Any]:
    claims = decode_payload(token)
    safe = sanitize(claims)
    passed = match_claims(manifest, identity, claims)
    expected_environment = "fitnessos-nonprod" if identity == "apply" else None
    if identity == "apply":
        environment_subject_check = (
            "PASS"
            if claims.get("sub")
            == f"repo:{EXPECTED_REPOSITORY}:environment:{expected_environment}"
            else "FAIL"
        )
    else:
        environment_subject_check = "NOT_EVALUATED"
    return {
        "result": "PASS" if passed else "FAIL",
        "identity_class": identity,
        "expected_environment": expected_environment,
        "environment_subject_check": environment_subject_check,
        "claims": safe,
        "raw_token_retained": False,
        "terraform_eligible": False,
        "cloud_mutation": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--identity", choices=("plan", "apply"), required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    token = args.token_file.read_text().strip()
    report = evidence(manifest, args.identity, token)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
