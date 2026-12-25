"""Standalone argparse CLI for independent ComfyUI HTTP batch production."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from operating.batch.planner import BatchPlan, BatchPlanner
from operating.batch.runner import BatchRunner
from operating.clients.comfyui import ComfyUIClient
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import (
    JsonLinesFormatter,
    RedactingFilter,
    configure_logging,
    get_logger,
)
from operating.config.redaction import redact_value
from operating.config.settings import OperatingSettings, load_runtime_settings

_logger = get_logger(__name__)


def _positive_int(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected integer, got {raw!r}") from exc
    if val < 1:
        raise argparse.ArgumentTypeError("Value must be >= 1")
    return val


def build_arg_parser() -> argparse.ArgumentParser:
    """Build strict CLI parser exposing zero credential or model-override options."""
    parser = argparse.ArgumentParser(
        prog="run_batch.py",
        description=(
            "Standalone Operating batch runner driving ComfyUI strictly via HTTP API "
            "(zero AI agent dependency)."
        ),
    )
    parser.add_argument(
        "--manifest",
        required=True,
        help="Path to BatchManifest JSON containing 1..50 human-approved topics.",
    )
    parser.add_argument(
        "--workflow",
        default=None,
        help="Optional ComfyUI API workflow JSON path overriding manifest.workflow_path.",
    )
    parser.add_argument(
        "--comfyui-url",
        default=None,
        help="Optional ComfyUI HTTP API base URL overriding COMFYUI_BASE_URL.",
    )
    parser.add_argument(
        "--max-concurrency",
        type=_positive_int,
        default=2,
        help="Maximum concurrent ComfyUI workflow submissions (default: 2).",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip tasks that already have valid publish packages.",
    )
    parser.add_argument(
        "--rerun-failed",
        action="store_true",
        help="Re-run only tasks recorded as failed in batch_state.json.",
    )
    parser.add_argument(
        "--task-id",
        default=None,
        help="Run or re-run only a single specified task_id from the batch.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate manifest, workflow, and budget without submitting prompts to ComfyUI.",
    )
    parser.add_argument(
        "--allow-over-budget",
        action="store_true",
        help="Allow execution even when estimated batch cost exceeds OPERATING_DAILY_BUDGET_CNY.",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    return build_arg_parser().parse_args(list(argv) if argv is not None else None)


def _write_json(stream: TextIO, payload: Any) -> None:
    redacted = redact_value(payload)
    stream.write(json.dumps(redacted, ensure_ascii=False, indent=2) + "\n")
    stream.flush()


def _dry_run_payload(plan: BatchPlan) -> dict[str, Any]:
    return {
        "dry_run": True,
        "batch_id": plan.batch_id,
        "batch_seed": plan.batch_seed,
        "workflow_path": plan.workflow_path,
        "output_root": plan.output_root,
        "total_items": len(plan.items),
        "estimated_unit_cost_cny": plan.estimated_unit_cost_cny,
        "estimated_total_cost_cny": plan.estimated_total_cost_cny,
        "daily_budget_cny": plan.daily_budget_cny,
        "over_budget": plan.over_budget,
        "workflow_validation": plan.workflow_report.model_dump(mode="json"),
        "items": [
            {
                "index": item.index,
                "task_id": item.task_id,
                "topic_id": item.topic_id,
                "base_seed": item.base_seed,
                "estimated_cost_cny": item.estimated_cost_cny,
                "package_dir": item.package_dir,
            }
            for item in plan.items
        ],
    }


def _attach_batch_file_handler(batch_dir: Path, level: str) -> logging.FileHandler:
    batch_dir.mkdir(parents=True, exist_ok=True)
    log_path = batch_dir / "batch.jsonl"
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler.setFormatter(JsonLinesFormatter())
    handler.addFilter(RedactingFilter())
    logging.getLogger().addHandler(handler)
    return handler


def run_cli(
    argv: Sequence[str] | None = None,
    *,
    settings: OperatingSettings | None = None,
    comfyui_client: ComfyUIClient | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Execute the batch CLI workflow and return contract exit code (0, 1, or 2)."""
    out_stream = stdout if stdout is not None else sys.stdout
    parser = build_arg_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        raw_code = exc.code if isinstance(exc.code, int) else 1
        return 0 if raw_code == 0 else 1

    file_handler: logging.FileHandler | None = None
    owns_client = False
    client = comfyui_client

    try:
        active_settings = settings if settings is not None else load_runtime_settings()
        configure_logging(
            level=active_settings.operating_log_level,
            stream=sys.stderr,
            secrets=active_settings.all_secret_values(),
        )
        planner = BatchPlanner(active_settings)
        plan, template_workflow = planner.build_plan_from_file(
            args.manifest,
            workflow_path_override=args.workflow,
            allow_over_budget=bool(args.allow_over_budget),
        )

        if args.dry_run:
            _logger.info(
                "Batch dry-run preflight passed (batch_id=%s, items=%d)",
                plan.batch_id,
                len(plan.items),
                extra={"stage": PipelineStage.TOPIC_LOAD.value},
            )
            _write_json(out_stream, _dry_run_payload(plan))
            return 0

        batch_dir = Path(plan.output_root) / plan.batch_id
        file_handler = _attach_batch_file_handler(batch_dir, active_settings.operating_log_level)

        if client is None:
            client = ComfyUIClient(
                active_settings,
                base_url=args.comfyui_url,
                max_concurrency=args.max_concurrency,
            )
            owns_client = True

        _logger.info(
            "Starting standalone batch run (batch_id=%s, items=%d, concurrency=%d)",
            plan.batch_id,
            len(plan.items),
            args.max_concurrency,
            extra={"stage": PipelineStage.TOPIC_LOAD.value},
        )
        runner = BatchRunner(client, settings=active_settings)
        _, summary = runner.run(
            plan,
            template_workflow,
            max_concurrency=args.max_concurrency,
            resume=bool(args.resume),
            rerun_failed=bool(args.rerun_failed),
            task_id=args.task_id,
        )
        _write_json(out_stream, summary.model_dump(mode="json"))
        return 0 if summary.failed == 0 else 2

    except OperatingError as exc:
        _logger.error(
            "Batch CLI aborted before completion: %s",
            exc.message,
            extra={"stage": exc.stage.value, "error_code": exc.code.value},
        )
        _write_json(out_stream, {"ok": False, "error": exc.to_dict()})
        return 1
    except Exception as exc:  # noqa: BLE001
        wrapped = OperatingError(
            code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
            stage=PipelineStage.TOPIC_LOAD,
            message=f"Unexpected batch CLI failure: {exc}",
            retryable=False,
        )
        _logger.error(
            "Unexpected batch CLI failure: %s",
            wrapped.message,
            extra={"stage": wrapped.stage.value, "error_code": wrapped.code.value},
        )
        _write_json(out_stream, {"ok": False, "error": wrapped.to_dict()})
        return 1
    finally:
        if owns_client and client is not None:
            client.close()
        if file_handler is not None:
            logging.getLogger().removeHandler(file_handler)
            file_handler.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Console script entrypoint for operating-batch and run_batch.py."""
    return run_cli(argv)
