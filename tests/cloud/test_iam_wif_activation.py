from __future__ import annotations

import base64
import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
MANIFEST_PATH = ROOT / "config/cloud/iam-wif-activation.json"


def module(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec and spec.loader
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


ACTIVATION = module("scripts/cloud/iam_wif_activation.py", "activation")
OIDC = module("scripts/cloud/oidc_claim_evidence.py", "oidc")
MANIFEST = json.loads(MANIFEST_PATH.read_text())


def token(claim_values: object) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claim_values).encode()).decode()
    return f"header.{payload.rstrip('=')}.signature"


def claims(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "repository": "seantmyers4-source/FitnessOS",
        "repository_owner": "seantmyers4-source",
        "workflow_ref": (
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-plan.yml@refs/heads/main"
        ),
        "event_name": "push",
        "ref": "refs/heads/main",
        "sha": "a" * 40,
        "run_id": "123",
        "run_attempt": "1",
        "sub": "repo:seantmyers4-source/FitnessOS:ref:refs/heads/main",
        "aud": "not-retained",
    }
    value.update(overrides)
    return value


def rejected_manifest(candidate: dict[str, object]) -> None:
    with pytest.raises(ACTIVATION.ActivationError):
        ACTIVATION.validate_manifest(candidate)


def test_approved_manifest_passes() -> None:
    ACTIVATION.validate_manifest(MANIFEST)


@pytest.mark.parametrize("role", ["plan", "apply"])
def test_each_read_role_uses_code_owned_exact_allowlist(role: str) -> None:
    assert (
        frozenset(MANIFEST["custom_roles"][role]["permissions"])
        == ACTIVATION.EXPECTED_READ_PERMISSIONS
    )


def test_both_read_roles_cannot_add_same_prohibited_permission() -> None:
    candidate = copy.deepcopy(MANIFEST)
    for role in ("plan", "apply"):
        candidate["custom_roles"][role]["permissions"].append(
            "resourcemanager.projects.setIamPolicy"
        )
    rejected_manifest(candidate)


def test_both_read_roles_cannot_lose_same_required_permission() -> None:
    candidate = copy.deepcopy(MANIFEST)
    for role in ("plan", "apply"):
        candidate["custom_roles"][role]["permissions"].remove(
            "billing.resourcebudgets.read"
        )
    rejected_manifest(candidate)


@pytest.mark.parametrize("role", ["plan", "apply"])
def test_duplicate_read_permission_is_rejected(role: str) -> None:
    candidate = copy.deepcopy(MANIFEST)
    candidate["custom_roles"][role]["permissions"].append(
        candidate["custom_roles"][role]["permissions"][0]
    )
    rejected_manifest(candidate)


@pytest.mark.parametrize("role", ["plan", "apply"])
def test_single_role_missing_or_extra_permission_is_rejected(role: str) -> None:
    missing = copy.deepcopy(MANIFEST)
    missing["custom_roles"][role]["permissions"].pop()
    rejected_manifest(missing)
    extra = copy.deepcopy(MANIFEST)
    extra["custom_roles"][role]["permissions"].append(
        "resourcemanager.projects.setIamPolicy"
    )
    rejected_manifest(extra)


def test_provider_condition_true_is_rejected() -> None:
    candidate = copy.deepcopy(MANIFEST)
    candidate["wif"]["provider_condition"] = "true"
    rejected_manifest(candidate)


def test_altered_state_lineage_is_rejected() -> None:
    candidate = copy.deepcopy(MANIFEST)
    candidate["state_baseline"]["lineage"] = "different"
    rejected_manifest(candidate)


def test_arbitrary_trust_workflow_is_rejected() -> None:
    candidate = copy.deepcopy(MANIFEST)
    candidate["trust"][0]["workflow"] = (
        "someone/other/.github/workflows/anything.yml"
    )
    rejected_manifest(candidate)


@pytest.mark.parametrize(
    ("section", "field"),
    [
        ("identities", "plan"),
        ("backend", "condition"),
        ("wif", "provider"),
        ("state_baseline", "serial"),
    ],
)
def test_missing_approved_manifest_input_is_rejected(
    section: str, field: str
) -> None:
    candidate = copy.deepcopy(MANIFEST)
    del candidate[section][field]
    rejected_manifest(candidate)


def test_duplicate_trust_rule_is_rejected() -> None:
    candidate = copy.deepcopy(MANIFEST)
    candidate["trust"].append(copy.deepcopy(candidate["trust"][0]))
    rejected_manifest(candidate)


def test_unexpected_manifest_field_is_rejected() -> None:
    candidate = copy.deepcopy(MANIFEST)
    candidate["unapproved"] = True
    rejected_manifest(candidate)


@pytest.mark.parametrize("field", ["sha", "run_id", "run_attempt"])
def test_missing_provenance_claim_is_rejected(field: str) -> None:
    candidate = claims()
    del candidate[field]
    assert not OIDC.match_claims(MANIFEST, "plan", candidate)


@pytest.mark.parametrize("field", ["sha", "run_id", "run_attempt"])
def test_empty_provenance_claim_is_rejected(field: str) -> None:
    assert not OIDC.match_claims(MANIFEST, "plan", claims(**{field: ""}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("sha", "not-a-sha"),
        ("sha", "A" * 40),
        ("sha", "a" * 39),
        ("sha", "a" * 41),
        ("run_id", "not-a-run"),
        ("run_id", "0"),
        ("run_id", "-1"),
        ("run_id", "01"),
        ("run_attempt", "not-an-attempt"),
        ("run_attempt", "0"),
        ("run_attempt", "-1"),
        ("run_attempt", "01"),
    ],
)
def test_malformed_provenance_claim_is_rejected(field: str, value: str) -> None:
    assert not OIDC.match_claims(MANIFEST, "plan", claims(**{field: value}))


def test_unapproved_workflow_ref_suffix_is_rejected() -> None:
    assert not OIDC.match_claims(
        MANIFEST,
        "plan",
        claims(
            workflow_ref=(
                "seantmyers4-source/FitnessOS/.github/workflows/"
                "terraform-nonprod-plan.yml@refs/heads/unapproved"
            )
        ),
    )


def test_mutated_manifest_trust_cannot_authorize_matching_claims() -> None:
    candidate = copy.deepcopy(MANIFEST)
    candidate["trust"][1]["workflow"] = (
        "seantmyers4-source/FitnessOS/.github/workflows/unapproved.yml"
    )
    value = claims(
        workflow_ref=(
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "unapproved.yml@refs/heads/main"
        )
    )
    assert not OIDC.match_claims(candidate, "plan", value)
    assert OIDC.evidence(candidate, "plan", token(value))["result"] == "FAIL"


@pytest.mark.parametrize(
    "mutation",
    ["missing", "duplicate", "not-a-list"],
)
def test_malformed_manifest_trust_fails_closed_in_evidence_path(
    mutation: str,
) -> None:
    candidate = copy.deepcopy(MANIFEST)
    if mutation == "missing":
        del candidate["trust"]
    elif mutation == "duplicate":
        candidate["trust"].append(copy.deepcopy(candidate["trust"][0]))
    else:
        candidate["trust"] = {}
    assert not OIDC.match_claims(candidate, "plan", claims())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repository", "someone/FitnessOS"),
        ("repository_owner", "someone"),
        ("event_name", "schedule"),
        ("ref", "refs/heads/feature"),
    ],
)
def test_wrong_trust_claim_is_rejected(field: str, value: str) -> None:
    assert not OIDC.match_claims(MANIFEST, "plan", claims(**{field: value}))


@pytest.mark.parametrize("base_ref", [None, "refs/heads/develop"])
def test_wrong_or_missing_pr_base_ref_is_rejected(base_ref: str | None) -> None:
    value = claims(
        workflow_ref=(
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-plan.yml@refs/pull/20/merge"
        ),
        event_name="pull_request",
        ref="refs/pull/20/merge",
        base_ref=base_ref,
    )
    assert not OIDC.match_claims(MANIFEST, "plan", value)


@pytest.mark.parametrize(
    "bad_ref",
    [
        "missing-at-sign",
        "workflow@ref@extra",
        "@refs/heads/main",
        "workflow@",
    ],
)
def test_malformed_workflow_ref_is_rejected(bad_ref: str) -> None:
    assert not OIDC.match_claims(
        MANIFEST, "plan", claims(workflow_ref=bad_ref)
    )


def test_apply_requires_exact_environment_subject() -> None:
    value = claims(
        workflow_ref=(
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-apply.yml@refs/heads/main"
        ),
        event_name="workflow_dispatch",
    )
    assert not OIDC.match_claims(MANIFEST, "apply", value)
    value["sub"] = (
        "repo:seantmyers4-source/FitnessOS:environment:fitnessos-nonprod"
    )
    assert OIDC.match_claims(MANIFEST, "apply", value)


def test_valid_plan_push_claims_pass() -> None:
    assert OIDC.match_claims(MANIFEST, "plan", claims())


def test_valid_plan_pull_request_claims_pass() -> None:
    assert OIDC.match_claims(
        MANIFEST,
        "plan",
        claims(
            workflow_ref=(
                "seantmyers4-source/FitnessOS/.github/workflows/"
                "terraform-nonprod-plan.yml@refs/pull/20/merge"
            ),
            event_name="pull_request",
            ref="refs/pull/20/merge",
            base_ref="refs/heads/main",
        ),
    )


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_valid_drift_claims_pass(event: str) -> None:
    assert OIDC.match_claims(
        MANIFEST,
        "plan",
        claims(
            workflow_ref=(
                "seantmyers4-source/FitnessOS/.github/workflows/"
                "terraform-nonprod-drift.yml@refs/heads/main"
            ),
            event_name=event,
        ),
    )


def test_cross_identity_impersonation_is_rejected() -> None:
    apply_claims = claims(
        workflow_ref=(
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-apply.yml@refs/heads/main"
        ),
        event_name="workflow_dispatch",
        sub="repo:seantmyers4-source/FitnessOS:environment:fitnessos-nonprod",
    )
    assert not OIDC.match_claims(MANIFEST, "apply", claims())
    assert not OIDC.match_claims(MANIFEST, "plan", apply_claims)


@pytest.mark.parametrize(
    "bad_token",
    ["", "two.parts", "too.many.parts.here", "a.@@@.c"],
)
def test_malformed_token_is_rejected(bad_token: str) -> None:
    with pytest.raises(OIDC.ClaimError):
        OIDC.decode_payload(bad_token)


def test_non_object_claim_payload_is_rejected() -> None:
    with pytest.raises(OIDC.ClaimError):
        OIDC.decode_payload(token(["not", "an", "object"]))


@pytest.mark.parametrize("operation", ["insert", "remove"])
def test_missing_policy_etag_is_rejected(operation: str) -> None:
    policy = {"version": 3, "bindings": []}
    binding = {"role": "x", "members": ["y"]}
    function = getattr(ACTIVATION, f"{operation}_binding")
    with pytest.raises(ACTIVATION.ActivationError):
        function(policy, binding, expected_etag=None)


@pytest.mark.parametrize("etag", ["", "   ", None])
def test_empty_expected_etag_is_rejected(etag: str | None) -> None:
    policy = {"version": 3, "etag": "current", "bindings": []}
    with pytest.raises(ACTIVATION.ActivationError):
        ACTIVATION.insert_binding(
            policy, {"role": "x", "members": ["y"]}, expected_etag=etag
        )


def test_etag_conflict_fails_closed() -> None:
    policy = {"version": 3, "etag": "current", "bindings": []}
    with pytest.raises(ACTIVATION.ActivationError):
        ACTIVATION.insert_binding(
            policy,
            {"role": "x", "members": ["y"]},
            expected_etag="stale",
        )


def test_malformed_bindings_are_rejected() -> None:
    policy = {"version": 3, "etag": "current", "bindings": {}}
    with pytest.raises(ACTIVATION.ActivationError):
        ACTIVATION.insert_binding(
            policy,
            {"role": "x", "members": ["y"]},
            expected_etag="current",
        )


@pytest.mark.parametrize(
    "binding",
    [
        None,
        {},
        {"role": "", "members": ["user:a@example.invalid"]},
        {"role": "roles/viewer", "members": []},
        {"role": "roles/viewer", "members": [""]},
        {"role": "roles/viewer", "members": ["user:a", "user:a"]},
        {"role": "roles/viewer", "members": "user:a"},
        {"role": "roles/viewer", "members": ["user:a"], "extra": True},
        {"role": "roles/viewer", "members": ["user:a"], "condition": "x"},
        {"role": "roles/viewer", "members": ["user:a"], "condition": {}},
        {
            "role": "roles/viewer",
            "members": ["user:a"],
            "condition": {"title": "t", "expression": ""},
        },
    ],
)
@pytest.mark.parametrize("operation", ["insert", "remove"])
def test_malformed_existing_or_proposed_binding_is_rejected(
    binding: object, operation: str
) -> None:
    valid = {"role": "roles/viewer", "members": ["user:a@example.invalid"]}
    function = getattr(ACTIVATION, f"{operation}_binding")
    with pytest.raises(ACTIVATION.ActivationError):
        function(
            {"version": 3, "etag": "e", "bindings": [binding]},
            valid,
            expected_etag="e",
        )
    with pytest.raises(ACTIVATION.ActivationError):
        function(
            {"version": 3, "etag": "e", "bindings": []},
            binding,
            expected_etag="e",
        )


@pytest.mark.parametrize("operation", ["insert", "remove"])
def test_duplicate_or_conflicting_binding_identity_is_rejected(operation: str) -> None:
    first = {"role": "roles/viewer", "members": ["user:a@example.invalid"]}
    conflict = {"role": "roles/viewer", "members": ["user:b@example.invalid"]}
    function = getattr(ACTIVATION, f"{operation}_binding")
    with pytest.raises(ACTIVATION.ActivationError):
        function(
            {"version": 3, "etag": "e", "bindings": [first, conflict]},
            {"role": "roles/editor", "members": ["user:c@example.invalid"]},
            expected_etag="e",
        )
    with pytest.raises(ACTIVATION.ActivationError):
        function(
            {"version": 3, "etag": "e", "bindings": [first]},
            conflict,
            expected_etag="e",
        )


def test_unrelated_bindings_are_preserved() -> None:
    existing = {
        "role": "roles/viewer",
        "members": ["user:operator@example.invalid"],
    }
    policy = {"version": 3, "etag": "e", "bindings": [existing]}
    binding = {
        "role": "roles/custom",
        "members": ["serviceAccount:example.invalid"],
    }
    result = ACTIVATION.insert_binding(policy, binding, expected_etag="e")
    assert result["bindings"][0] == existing


def test_activation_and_revocation_are_idempotent() -> None:
    policy = {"version": 3, "etag": "e", "bindings": []}
    binding = {
        "role": "roles/custom",
        "members": ["serviceAccount:example.invalid"],
    }
    once = ACTIVATION.insert_binding(policy, binding, expected_etag="e")
    twice = ACTIVATION.insert_binding(once, binding, expected_etag="e")
    assert once == twice
    removed = ACTIVATION.remove_binding(once, binding, expected_etag="e")
    assert ACTIVATION.remove_binding(removed, binding, expected_etag="e") == removed


def test_raw_tokens_and_sensitive_claims_are_not_evidence() -> None:
    report = OIDC.evidence(MANIFEST, "plan", token(claims()))
    serialized = json.dumps(report)
    assert report["result"] == "PASS"
    assert report["raw_token_retained"] is False
    assert "not-retained" not in serialized
    assert "signature" not in serialized


def test_apply_evidence_records_sanitized_environment_subject_result() -> None:
    value = claims(
        workflow_ref=(
            "seantmyers4-source/FitnessOS/.github/workflows/"
            "terraform-nonprod-apply.yml@refs/heads/main"
        ),
        event_name="workflow_dispatch",
        sub="repo:seantmyers4-source/FitnessOS:environment:fitnessos-nonprod",
    )
    report = OIDC.evidence(MANIFEST, "apply", token(value))
    assert report["result"] == "PASS"
    assert report["expected_environment"] == "fitnessos-nonprod"
    assert report["environment_subject_check"] == "PASS"
    assert "sub" not in report["claims"]
    value["sub"] = "repo:seantmyers4-source/FitnessOS:ref:refs/heads/main"
    report = OIDC.evidence(MANIFEST, "apply", token(value))
    assert report["result"] == "FAIL"
    assert report["environment_subject_check"] == "FAIL"


def test_plan_evidence_does_not_evaluate_environment_subject() -> None:
    report = OIDC.evidence(MANIFEST, "plan", token(claims()))
    assert report["expected_environment"] is None
    assert report["environment_subject_check"] == "NOT_EVALUATED"


def test_validation_contains_no_terraform_apply_or_cloud_write() -> None:
    for path in (
        ROOT / "scripts/cloud/iam_wif_activation.py",
        ROOT / "scripts/cloud/oidc_claim_evidence.py",
    ):
        source = path.read_text()
        assert "terraform apply" not in source
        assert "set-iam-policy" not in source
        assert "setIamPolicy" not in source
