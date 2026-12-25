"""Offline CLI contract, exit code, dry-run, and security tests for run_batch.py."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from tests.fixtures.mock_clients import build_dummy_settings
from tests.unit.batch.test_planner_and_runner import (
    _build_manifest_payload,
    _create_mock_comfyui_transport,
)

from operating.batch.cli import build_arg_parser, run_cli
from operating.clients.base import RetryPolicy
from operating.clients.comfyui import ComfyUIClient

REPO_ROOT = Path(__file__).resolve().parents[3]


def _write_manifest(tmp_path: Path, count: int, batch_id: str) -> Path:
    payload = _build_manifest_payload(count=count, output_root=tmp_path, batch_id=batch_id)
    path = tmp_path / f"{batch_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_cli_exposes_no_secret_or_model_override_arguments() -> None:
    parser = build_arg_parser()
    option_strings: set[str] = set()
    for action in parser._actions:
        option_strings.update(action.option_strings)

    forbidden_tokens = ("api-key", "apikey", "secret", "token", "password", "override-model")
    for opt in option_strings:
        lowered = opt.lower()
        for bad in forbidden_tokens:
            assert bad not in lowered, f"Forbidden CLI option exposed: {opt}"

    assert "--manifest" in option_strings
    assert "--dry-run" in option_strings
    assert "--resume" in option_strings
    assert "--rerun-failed" in option_strings
    assert "--task-id" in option_strings
    assert "--allow-over-budget" in option_strings


def test_cli_dry_run_exits_zero_with_zero_prompt_calls(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path, count=3, batch_id="batch-dry")
    recorded_prompts: list[dict[str, Any]] = []
    settings = build_dummy_settings()

    with ComfyUIClient(
        settings,
        transport=_create_mock_comfyui_transport(recorded_prompts=recorded_prompts),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as client:
        out = io.StringIO()
        code = run_cli(
            ["--manifest", str(manifest_path), "--dry-run"],
            settings=settings,
            comfyui_client=client,
            stdout=out,
        )

    assert code == 0
    assert len(recorded_prompts) == 0
    result = json.loads(out.getvalue())
    assert result["dry_run"] is True
    assert result["batch_id"] == "batch-dry"
    assert result["total_items"] == 3
    assert "DUMMY_ARK_KEY_OFFLINE_001" not in out.getvalue()


def test_cli_full_success_exits_zero_and_writes_jsonl_log(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path, count=2, batch_id="batch-ok")
    settings = build_dummy_settings()

    with ComfyUIClient(
        settings,
        transport=_create_mock_comfyui_transport(),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as client:
        out = io.StringIO()
        code = run_cli(
            ["--manifest", str(manifest_path), "--max-concurrency", "2"],
            settings=settings,
            comfyui_client=client,
            stdout=out,
        )

    assert code == 0
    summary = json.loads(out.getvalue())
    assert summary["succeeded"] == 2
    assert summary["failed"] == 0
    assert (tmp_path / "batch-ok" / "batch.jsonl").is_file()


def test_cli_partial_failure_exits_two(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path, count=3, batch_id="batch-partial")
    settings = build_dummy_settings()

    # Determine deterministic task_id for item 2 by dry-run first.
    dry_out = io.StringIO()
    assert (
        run_cli(["--manifest", str(manifest_path), "--dry-run"], settings=settings, stdout=dry_out)
        == 0
    )
    plan_json = json.loads(dry_out.getvalue())
    failing_task_id = plan_json["items"][1]["task_id"]

    with ComfyUIClient(
        settings,
        transport=_create_mock_comfyui_transport(fail_task_ids_once={failing_task_id}),
        retry_policy=RetryPolicy(max_retries=0, base_delay_sec=0.0),
        sleep_fn=lambda _: None,
    ) as client:
        out = io.StringIO()
        code = run_cli(
            ["--manifest", str(manifest_path)],
            settings=settings,
            comfyui_client=client,
            stdout=out,
        )

    assert code == 2
    summary = json.loads(out.getvalue())
    assert summary["succeeded"] == 2
    assert summary["failed"] == 1
    assert summary["failed_by_stage"] == {"04_tts_audio": 1}


def test_cli_budget_exceeded_and_invalid_manifest_exit_one(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path, count=20, batch_id="batch-overbudget")
    low_budget_settings = build_dummy_settings(operating_daily_budget_cny=10.0)

    out_budget = io.StringIO()
    code_budget = run_cli(
        ["--manifest", str(manifest_path)],
        settings=low_budget_settings,
        stdout=out_budget,
    )
    assert code_budget == 1
    err_budget = json.loads(out_budget.getvalue())
    assert err_budget["error"]["code"] == "E7003_BUDGET_EXCEEDED"

    out_missing = io.StringIO()
    code_missing = run_cli(
        ["--manifest", str(tmp_path / "does_not_exist.json")],
        settings=low_budget_settings,
        stdout=out_missing,
    )
    assert code_missing == 1
    err_missing = json.loads(out_missing.getvalue())
    assert err_missing["error"]["code"] == "E7001_BATCH_MANIFEST_INVALID"


def test_root_run_batch_help_and_dry_run_execute_without_ai_agent(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "run_batch.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--manifest" in proc.stdout
    assert "--dry-run" in proc.stdout

    manifest_path = _write_manifest(tmp_path, count=2, batch_id="batch-subproc-dry")
    dry_proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "run_batch.py"),
            "--manifest",
            str(manifest_path),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_proc.returncode == 0
    dry_payload = json.loads(dry_proc.stdout)
    assert dry_payload["dry_run"] is True
    assert dry_payload["total_items"] == 2
