from __future__ import annotations

import datetime as dt
import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/terraform-nonprod-apply.yml").read_text()
APPLY = WORKFLOW.split("\n  apply:\n", 1)[1]
SPEC = importlib.util.spec_from_file_location(
    "freshness_preflight", ROOT / "scripts/cloud/gcp_permission_preflight.py"
)
assert SPEC and SPEC.loader
PREFLIGHT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREFLIGHT)


def checkpoint(kind: str) -> str:
    name = {
        "preinit": "Verify post-approval permissions before Terraform initialization",
        "preexecution": "Recheck permissions immediately before Apply",
    }[kind]
    step = APPLY.split(f"      - name: {name}\n", 1)[1].split("\n      - name:", 1)[0]
    body = step.split("        run: |\n", 1)[1]
    return "\n".join(line[10:] for line in body.splitlines())


class TestApplyFreshness(unittest.TestCase):
    def test_checkpoint_order_and_no_fixture_bypass(self) -> None:
        names = re.findall(r"^      - name: (.+)$", APPLY, re.MULTILINE)
        auth = names.index("Authenticate to Google Cloud")
        first = names.index(
            "Verify post-approval permissions before Terraform initialization"
        )
        setup = names.index("Set up Terraform")
        init = names.index("Initialize with committed lock")
        integrity = names.index("Verify approved plan integrity")
        second = names.index("Recheck permissions immediately before Apply")
        execute = names.index("Apply exact approved plan")
        self.assertLess(auth, first)
        self.assertLess(first, setup)
        self.assertLess(first, init)
        self.assertEqual(second, integrity + 1)
        self.assertEqual(execute, second + 1)
        self.assertNotIn("--fixture-dir", WORKFLOW)
        self.assertNotIn("continue-on-error:", APPLY)
        self.assertIn("needs: final_plan", APPLY)
        self.assertIn("environment: fitnessos-nonprod", APPLY)
        for kind in ("preinit", "preexecution"):
            body = checkpoint(kind)
            self.assertEqual(body.count("python3 "), 1)
            self.assertIn("--minimum-remaining-minutes 20", body)
            self.assertIn('--activation-time "$RECOVERY_ACTIVATION_UTC"', body)
            self.assertIn('--expiration-time "$RECOVERY_EXPIRATION_UTC"', body)
            upload = APPLY.split(
                f"      - name: Upload Apply {kind} permission evidence\n", 1
            )[1]
            upload = upload.split("\n      - name:", 1)[0]
            self.assertIn("if: ${{ always() }}", upload)
            self.assertIn("if-no-files-found: error", upload)
            self.assertIn("retention-days: 30", upload)
            for field in ("github.sha", "github.run_id", "github.run_attempt"):
                self.assertIn(field, upload)
            self.assertGreater(
                names.index(f"Upload Apply {kind} permission evidence"), execute
            )

    def test_actual_checkpoint_shell_blocks_downstream_on_failures(self) -> None:
        for kind in ("preinit", "preexecution"):
            for mode in (
                "success",
                "helper-failure",
                "second-helper-failure",
                "missing-report",
                "empty-report",
                "checksum-failure",
                "empty-checksum",
                "helper-failure-missing-report",
                "helper-failure-empty-report",
                "helper-failure-checksum-failure",
                "helper-failure-empty-checksum",
            ):
                with (
                    self.subTest(kind=kind, mode=mode),
                    tempfile.TemporaryDirectory() as temp,
                ):
                    path = Path(temp)
                    bindir = path / "bin"
                    bindir.mkdir()
                    helper = bindir / "python3"
                    helper.write_text(
                        "#!/bin/bash\n"
                        'while [ "$#" -gt 0 ]; do\n'
                        '  if [ "$1" = "--output" ]; then report="$2"; break; fi\n'
                        "  shift\n"
                        "done\n"
                        'printf "%s\\n" "$report" >> helper-calls\n'
                        'case "$TEST_MODE" in\n'
                        "  missing-report) exit 0;;\n"
                        "  helper-failure-missing-report) exit 7;;\n"
                        '  helper-failure-empty-report) : > "$report"; exit 7;;\n'
                        '  empty-report) : > "$report"; exit 0;;\n'
                        "esac\n"
                        'printf "{\\"result\\":\\"synthetic\\"}\\n" > "$report"\n'
                        'if [[ "$TEST_MODE" == helper-failure* ]]; then exit 7; fi\n'
                        'if [ "$TEST_MODE" = "second-helper-failure" ] '
                        '&& [[ "$report" == *preexecution* ]]; then exit 7; fi\n'
                    )
                    helper.chmod(0o755)
                    checksum = bindir / "sha256sum"
                    checksum.write_text(
                        "#!/bin/bash\n"
                        'if [[ "$TEST_MODE" == *checksum-failure ]]; then exit 8; fi\n'
                        'if [[ "$TEST_MODE" == *empty-checksum ]]; then exit 0; fi\n'
                        'printf "synthetic-checksum %s\\n" "$1"\n'
                    )
                    checksum.chmod(0o755)
                    env = {
                        **os.environ,
                        "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
                        "TEST_MODE": mode,
                        "RECOVERY_ACTIVATION_UTC": "2026-12-14T19:00:00Z",
                        "RECOVERY_EXPIRATION_UTC": "2026-12-14T20:00:00Z",
                    }
                    prefix = ""
                    if mode == "second-helper-failure" and kind == "preexecution":
                        prefix = (
                            "(\n"
                            + checkpoint("preinit")
                            + "\n)\nprintf executed > setup\n"
                        )
                    script = (
                        "set -euo pipefail\n"
                        + prefix
                        + "(\n"
                        + checkpoint(kind)
                        + "\n)\nprintf executed > downstream\n"
                    )
                    result = subprocess.run(
                        ["bash", "-c", script],
                        cwd=path,
                        env=env,
                        capture_output=True,
                        check=False,
                    )
                    success = mode == "success" or (
                        mode == "second-helper-failure" and kind == "preinit"
                    )
                    self.assertEqual((path / "downstream").exists(), success)
                    if success:
                        self.assertEqual(result.returncode, 0)
                    else:
                        self.assertNotEqual(result.returncode, 0)
                    if mode.startswith("helper-failure"):
                        self.assertEqual(result.returncode, 7)
                    if mode == "helper-failure":
                        self.assertEqual(result.returncode, 7)
                        evidence = path / "apply-preflight-evidence" / kind
                        self.assertTrue(
                            (evidence / f"apply-{kind}-permission-report.json")
                            .stat()
                            .st_size
                        )
                        self.assertTrue(
                            (evidence / f"apply-{kind}-checksums.sha256").stat().st_size
                        )
                    if mode == "second-helper-failure" and kind == "preexecution":
                        self.assertTrue((path / "setup").exists())
                        self.assertEqual(result.returncode, 7)
                        self.assertEqual(
                            len((path / "helper-calls").read_text().splitlines()), 2
                        )

    def test_temporal_boundary_after_approval_wait(self) -> None:
        activation = "2026-12-14T19:00:00Z"
        expiration = "2026-12-14T20:00:00Z"
        principal = "offline@example.invalid"
        policy = {
            "version": 3,
            "bindings": [
                {
                    "role": PREFLIGHT.EXPECTED_PROJECT_ROLE,
                    "members": ["serviceAccount:" + principal],
                    "condition": {
                        "title": PREFLIGHT.EXPECTED_CONDITION_TITLE,
                        "expression": f'request.time < timestamp("{expiration}")',
                        "description": (
                            f"activation_utc={activation};expiration_utc={expiration};"
                            "maximum_minutes=60"
                        ),
                    },
                }
            ],
        }
        for clock, expected in (
            ("2026-12-14T19:39:00Z", "PASS"),
            ("2026-12-14T19:40:00Z", "PASS"),
            ("2026-12-14T19:40:01Z", "FAIL"),
            ("2026-12-14T20:00:00Z", "FAIL"),
            ("2026-12-14T18:59:59Z", "FAIL"),
        ):
            with self.subTest(clock=clock):
                result = PREFLIGHT.validate_temporary_binding(
                    policy,
                    role=PREFLIGHT.EXPECTED_PROJECT_ROLE,
                    principal=principal,
                    activation_time=activation,
                    expiration_time=expiration,
                    execution_time=dt.datetime.fromisoformat(clock),
                    minimum_remaining_minutes=20,
                )
                self.assertEqual(result["result"], expected)


if __name__ == "__main__":
    unittest.main()
