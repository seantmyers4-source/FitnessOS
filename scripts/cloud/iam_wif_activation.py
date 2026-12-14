#!/usr/bin/env python3
"""Validate and dry-run the FitnessOS IAM/WIF activation manifest.

This module never calls a cloud API and never writes an IAM policy.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any

POLICY_VERSION = 3
EXPECTED_PROJECT = "fitnessos-nonprod"
EXPECTED_REGION = "us-west1"
EXPECTED_IDENTITIES = {
    "plan": "fitnessos-tf-plan-np@fitnessos-nonprod.iam.gserviceaccount.com",
    "apply": "fitnessos-tf-nonprod@fitnessos-nonprod.iam.gserviceaccount.com",
}
EXPECTED_READ_PERMISSIONS = frozenset(
    {
        "resourcemanager.projects.get",
        "serviceusage.services.get",
        "serviceusage.services.list",
        "iam.serviceAccounts.get",
        "iam.serviceAccounts.list",
        "artifactregistry.locations.get",
        "artifactregistry.locations.list",
        "artifactregistry.repositories.get",
        "artifactregistry.repositories.list",
        "secretmanager.locations.get",
        "secretmanager.locations.list",
        "secretmanager.secrets.get",
        "secretmanager.secrets.list",
        "logging.buckets.get",
        "billing.resourcebudgets.read",
    }
)
EXPECTED_ROLE_IDS = {
    "plan": "projects/fitnessos-nonprod/roles/fitnessosTerraformPlanRead",
    "apply": "projects/fitnessos-nonprod/roles/fitnessosTerraformApplyRead",
    "backend": "projects/fitnessos-nonprod/roles/fitnessosTerraformBackend",
}
EXPECTED_BACKEND_PERMISSIONS = frozenset(
    {
        "storage.objects.get",
        "storage.objects.list",
        "storage.objects.create",
        "storage.objects.delete",
    }
)
EXPECTED_BACKEND = {
    "bucket": "fitnessos-nonprod-tfstate-578189272278",
    "state_object": "fitnessos/nonprod/foundation/default.tfstate",
    "lock_object": "fitnessos/nonprod/foundation/default.tfstate.tflock",
    "canonical_prefix": (
        "projects/_/buckets/fitnessos-nonprod-tfstate-578189272278/"
        "objects/fitnessos/nonprod/foundation/"
    ),
}
EXPECTED_BACKEND["condition"] = (
    f'resource.name.startsWith("{EXPECTED_BACKEND["canonical_prefix"]}")'
)
EXPECTED_WIF_PROVIDER = (
    "projects/578189272278/locations/global/workloadIdentityPools/"
    "github-fitnessos/providers/github-actions"
)
EXPECTED_ATTRIBUTE_MAPPING = {
    "google.subject": "assertion.sub",
    "attribute.repository": "assertion.repository",
    "attribute.repository_owner": "assertion.repository_owner",
    "attribute.ref": "assertion.ref",
    "attribute.base_ref": "assertion.base_ref",
    "attribute.event_name": "assertion.event_name",
    "attribute.workflow_ref": "assertion.workflow_ref",
}
EXPECTED_PROVIDER_CONDITION = (
    'assertion.repository_owner == "seantmyers4-source" && '
    'assertion.repository == "seantmyers4-source/FitnessOS"'
)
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
EXPECTED_RECOVERY = {
    "maximum_minutes": 60,
    "minimum_remaining_minutes": 20,
    "self_extension": False,
    "manual_revocation": True,
}
EXPECTED_STATE_BASELINE = {
    "serial": 2,
    "lineage": "f285f528-7515-e12d-6012-5908c9e041bc",
    "objects": [
        "terraform_data.foundation_guard",
        'google_project_service.required["iam.googleapis.com"]',
        'google_project_service.required["logging.googleapis.com"]',
    ],
}
EXPECTED_BILLING_BUDGET = {
    "resource": "google_billing_budget.nonprod",
    "preferred_permissions": [
        "resourcemanager.projects.get",
        "billing.resourcebudgets.read",
    ],
    "fallback_requires_new_approval": [
        "billing.budgets.get",
        "billing.budgets.list",
    ],
}


class ActivationError(ValueError):
    """Fail-closed activation package error."""


def load_manifest(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ActivationError("manifest must be an object")
    return value


def _require_exact_keys(value: Any, expected: set[str], label: str) -> None:
    if not isinstance(value, dict) or set(value) != expected:
        raise ActivationError(f"{label} fields differ from the approved baseline")


def _require_unique_strings(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ActivationError(f"{label} must be a nonempty list")
    if any(not isinstance(item, str) or not item for item in value):
        raise ActivationError(f"{label} must contain nonempty strings")
    if len(value) != len(set(value)):
        raise ActivationError(f"{label} contains duplicates")
    return value


def validate_manifest(manifest: dict[str, Any]) -> None:
    _require_exact_keys(
        manifest,
        {
            "schema_version",
            "project",
            "region",
            "identities",
            "custom_roles",
            "backend",
            "wif",
            "trust",
            "temporary_recovery",
            "state_baseline",
            "billing_budget",
        },
        "manifest",
    )
    if manifest["schema_version"] != 1:
        raise ActivationError("schema version differs from the approved baseline")
    if manifest["project"] != EXPECTED_PROJECT or manifest["region"] != EXPECTED_REGION:
        raise ActivationError("project or region differs from the approved baseline")
    if manifest["identities"] != EXPECTED_IDENTITIES:
        raise ActivationError("identity baseline changed")

    roles = manifest["custom_roles"]
    _require_exact_keys(roles, {"plan", "apply", "backend"}, "custom roles")
    for role_name in ("plan", "apply"):
        role = roles[role_name]
        _require_exact_keys(
            role,
            {"id", "title", "description", "stage", "permissions", "assignee"},
            f"{role_name} role",
        )
        permissions = _require_unique_strings(
            role["permissions"], f"{role_name} role permissions"
        )
        if frozenset(permissions) != EXPECTED_READ_PERMISSIONS:
            raise ActivationError(f"{role_name} role permission baseline changed")
        if role["id"] != EXPECTED_ROLE_IDS[role_name]:
            raise ActivationError(f"{role_name} role ID changed")
        if role["stage"] != "GA" or role["assignee"] != role_name:
            raise ActivationError(f"{role_name} role metadata changed")

    backend_role = roles["backend"]
    _require_exact_keys(
        backend_role,
        {"id", "title", "description", "stage", "permissions", "assignee"},
        "backend role",
    )
    backend_permissions = _require_unique_strings(
        backend_role["permissions"], "backend role permissions"
    )
    if frozenset(backend_permissions) != EXPECTED_BACKEND_PERMISSIONS:
        raise ActivationError("backend permission ceiling violated")
    if backend_role["id"] != EXPECTED_ROLE_IDS["backend"]:
        raise ActivationError("backend role ID changed")
    if backend_role["stage"] != "GA" or backend_role["assignee"] != ["plan", "apply"]:
        raise ActivationError("backend role metadata changed")

    if manifest["backend"] != EXPECTED_BACKEND:
        raise ActivationError("backend namespace baseline changed")
    wif = manifest["wif"]
    _require_exact_keys(
        wif,
        {"provider", "attribute_mapping", "provider_condition"},
        "WIF",
    )
    if wif["provider"] != EXPECTED_WIF_PROVIDER:
        raise ActivationError("WIF provider changed")
    if wif["attribute_mapping"] != EXPECTED_ATTRIBUTE_MAPPING:
        raise ActivationError("WIF mapping differs from approved mapping")
    if wif["provider_condition"] != EXPECTED_PROVIDER_CONDITION:
        raise ActivationError("WIF provider condition changed")
    if manifest["trust"] != EXPECTED_TRUST:
        raise ActivationError("workflow trust baseline changed")
    if manifest["temporary_recovery"] != EXPECTED_RECOVERY:
        raise ActivationError("temporary recovery boundary changed")
    if manifest["state_baseline"] != EXPECTED_STATE_BASELINE:
        raise ActivationError("state baseline changed")
    if manifest["billing_budget"] != EXPECTED_BILLING_BUDGET:
        raise ActivationError("billing budget baseline changed")


def _canonical(binding: dict[str, Any]) -> str:
    return json.dumps(binding, sort_keys=True, separators=(",", ":"))


def _binding_identity(binding: dict[str, Any]) -> tuple[str, str]:
    if not isinstance(binding, dict):
        raise ActivationError("each policy binding must be an object")
    if set(binding) - {"role", "members", "condition"}:
        raise ActivationError("policy binding contains unexpected fields")
    role = binding.get("role")
    members = binding.get("members")
    if not isinstance(role, str) or not role.strip():
        raise ActivationError("policy binding role must be a nonempty string")
    if (
        not isinstance(members, list)
        or not members
        or any(not isinstance(member, str) or not member.strip() for member in members)
        or len(members) != len(set(members))
    ):
        raise ActivationError("policy binding members must be unique nonempty strings")

    condition = binding.get("condition")
    if condition is None:
        condition_key = ""
    else:
        if not isinstance(condition, dict):
            raise ActivationError("policy binding condition must be an object")
        if set(condition) - {"title", "description", "expression"}:
            raise ActivationError("policy binding condition contains unexpected fields")
        if not {"title", "expression"}.issubset(condition):
            raise ActivationError("policy binding condition requires title and expression")
        if any(
            not isinstance(value, str) or not value.strip()
            for value in condition.values()
        ):
            raise ActivationError("policy binding condition values must be nonempty strings")
        condition_key = json.dumps(condition, sort_keys=True, separators=(",", ":"))
    return role, condition_key


def _validate_existing_bindings(bindings: list[Any]) -> None:
    identities: set[tuple[str, str]] = set()
    for item in bindings:
        identity = _binding_identity(item)
        if identity in identities:
            raise ActivationError("duplicate or conflicting role/condition binding")
        identities.add(identity)


def _validate_policy_etag(policy: dict[str, Any], expected_etag: str) -> None:
    policy_etag = policy.get("etag")
    if policy.get("version") != POLICY_VERSION:
        raise ActivationError("policy version must be 3")
    if not isinstance(expected_etag, str) or not expected_etag.strip():
        raise ActivationError("expected etag must be a nonempty string")
    if not isinstance(policy_etag, str) or not policy_etag.strip():
        raise ActivationError("policy etag must be a nonempty string")
    if policy_etag != expected_etag:
        raise ActivationError("policy etag mismatch")
    if not isinstance(policy.get("bindings", []), list):
        raise ActivationError("policy bindings must be a list")


def insert_binding(
    policy: dict[str, Any], binding: dict[str, Any], *, expected_etag: str
) -> dict[str, Any]:
    _validate_policy_etag(policy, expected_etag)
    result = copy.deepcopy(policy)
    bindings = result.setdefault("bindings", [])
    _validate_existing_bindings(bindings)
    proposed_identity = _binding_identity(binding)
    if (
        proposed_identity in {_binding_identity(item) for item in bindings}
        and not any(_canonical(item) == _canonical(binding) for item in bindings)
    ):
        raise ActivationError("conflicting role/condition binding")
    if any(_canonical(item) == _canonical(binding) for item in bindings):
        return result
    bindings.append(copy.deepcopy(binding))
    return result


def remove_binding(
    policy: dict[str, Any], binding: dict[str, Any], *, expected_etag: str
) -> dict[str, Any]:
    _validate_policy_etag(policy, expected_etag)
    result = copy.deepcopy(policy)
    bindings = result.get("bindings", [])
    _validate_existing_bindings(bindings)
    proposed_identity = _binding_identity(binding)
    if (
        proposed_identity in {_binding_identity(item) for item in bindings}
        and not any(_canonical(item) == _canonical(binding) for item in bindings)
    ):
        raise ActivationError("conflicting role/condition binding")
    result["bindings"] = [
        item for item in bindings if _canonical(item) != _canonical(binding)
    ]
    return result


def dry_run(manifest: dict[str, Any]) -> dict[str, Any]:
    validate_manifest(manifest)
    return {
        "result": "PASS",
        "mode": "DRY_RUN",
        "cloud_mutation": False,
        "identities": manifest["identities"],
        "custom_role_ids": [role["id"] for role in manifest["custom_roles"].values()],
        "backend_condition": manifest["backend"]["condition"],
        "trust_binding_count": len(manifest["trust"]),
        "state_baseline": manifest["state_baseline"],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = dry_run(load_manifest(args.manifest))
    except Exception as exc:
        report = {
            "result": "FAIL",
            "mode": "DRY_RUN",
            "cloud_mutation": False,
            "error": type(exc).__name__,
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
