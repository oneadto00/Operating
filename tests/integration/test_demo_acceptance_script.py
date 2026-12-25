"""Integration test executing scripts/run_demo_acceptance.py end-to-end offline."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from operating.config.redaction import SecretRedactor

REPO_ROOT = Path(__file__).resolve().parents[2]
ACCEPTANCE_SCRIPT = REPO_ROOT / "scripts" / "run_demo_acceptance.py"

EXPECTED_CHECKS: tuple[str, ...] = (
    "repro_locks_check",
    "workflow_validation",
    "single_package_smoke",
    "batch_20_simulation",
    "hitl_security_gates",
    "secret_scan",
)


def test_demo_acceptance_script_passes_all_six_checks_offline(tmp_path: Path) -> None:
    assert ACCEPTANCE_SCRIPT.is_file(), f"Missing acceptance script: {ACCEPTANCE_SCRIPT}"

    out_dir = tmp_path / "demo_accept"
    proc = subprocess.run(
        [sys.executable, str(ACCEPTANCE_SCRIPT), "--output-dir", str(out_dir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Demo acceptance failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )

    report_path = out_dir / "demo_acceptance_report.json"
    assert report_path.is_file(), "demo_acceptance_report.json was not generated"

    raw_report = report_path.read_text(encoding="utf-8")
    assert not SecretRedactor().contains_secret(raw_report)

    report = json.loads(raw_report)
    assert report["overall_status"] == "PASS"
    assert set(report["checks"].keys()) == set(EXPECTED_CHECKS)
    for check_name in EXPECTED_CHECKS:
        assert report["checks"][check_name] == "PASS", f"Check '{check_name}' did not PASS"

    batch_summary = report["batch_20_summary"]
    assert batch_summary["total"] == 20
    assert batch_summary["succeeded"] == 20
    assert batch_summary["failed"] == 0
    assert batch_summary["pass_rate"] == 1.0
