"""Human-only local CLI (`operating-hitl`) for out-of-band HITL gate & template diff approvals."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from operating.config.errors import OperatingError
from operating.config.redaction import redact_value
from operating.core.hitl.diff_proposal import TemplateDiffManager
from operating.core.hitl.gates import HITLGateController, HumanDecision

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[4]


def _write_json(stream: TextIO, payload: Any) -> None:
    stream.write(json.dumps(redact_value(payload), ensure_ascii=False, indent=2) + "\n")
    stream.flush()


def build_arg_parser() -> argparse.ArgumentParser:
    """Build local human-only HITL CLI parser."""
    parser = argparse.ArgumentParser(
        prog="operating-hitl",
        description="Human-only local CLI for out-of-band HITL gate and template diff approvals.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    approve_diff = sub.add_parser(
        "approve-diff",
        help="Issue an out-of-band human approval receipt for a pending template diff proposal.",
    )
    approve_diff.add_argument("--proposal-id", required=True, help="Pending proposal ID.")
    approve_diff.add_argument("--reviewer", required=True, help="Human reviewer identifier.")
    approve_diff.add_argument("--note", default="", help="Optional review note.")
    approve_diff.add_argument(
        "--repo-root",
        default=str(_DEFAULT_REPO_ROOT),
        help="Repository root containing prompts/.",
    )
    approve_diff.add_argument(
        "--proposals-dir",
        default=None,
        help="Directory holding template diff proposals (default: <repo-root>/outputs/proposals).",
    )

    approve_topic = sub.add_parser(
        "approve-topic",
        help="Record Gate 1 human topic approval for a task.",
    )
    approve_topic.add_argument("--task-id", required=True)
    approve_topic.add_argument("--topic-id", required=True)
    approve_topic.add_argument("--reviewer", required=True)
    approve_topic.add_argument("--note", default="")
    approve_topic.add_argument(
        "--gate-store",
        default=str(_DEFAULT_REPO_ROOT / "outputs" / "hitl" / "gates.json"),
    )

    mark_rendered = sub.add_parser(
        "mark-rendered",
        help="Advance a topic-approved task to rendered_pending_review.",
    )
    mark_rendered.add_argument("--task-id", required=True)
    mark_rendered.add_argument(
        "--gate-store",
        default=str(_DEFAULT_REPO_ROOT / "outputs" / "hitl" / "gates.json"),
    )

    record_publish = sub.add_parser(
        "record-publish",
        help="Record Gate 3 manual human publish completion for a final-approved task.",
    )
    record_publish.add_argument("--task-id", required=True)
    record_publish.add_argument("--reviewer", required=True)
    record_publish.add_argument("--platform", default="")
    record_publish.add_argument("--publish-url", default="")
    record_publish.add_argument("--note", default="")
    record_publish.add_argument(
        "--gate-store",
        default=str(_DEFAULT_REPO_ROOT / "outputs" / "hitl" / "gates.json"),
    )

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Execute the human-only HITL CLI and return exit code 0 on success or 1 on error."""
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr
    parser = build_arg_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        return 0 if code == 0 else 1

    try:
        if args.command == "approve-diff":
            repo_root = Path(args.repo_root).resolve()
            proposals_dir = (
                Path(args.proposals_dir).resolve()
                if args.proposals_dir
                else repo_root / "outputs" / "proposals"
            )
            manager = TemplateDiffManager(repo_root=repo_root, proposals_dir=proposals_dir)
            receipt = manager.approve_proposal(
                proposal_id=args.proposal_id,
                decision=HumanDecision(
                    actor_role="human",
                    reviewer_id=args.reviewer,
                    note=args.note,
                ),
            )
            _write_json(out_stream, receipt.model_dump(mode="json"))
            return 0

        if args.command == "approve-topic":
            controller = HITLGateController(storage_path=Path(args.gate_store))
            if not controller.has_record(args.task_id):
                controller.create_record(task_id=args.task_id, topic_id=args.topic_id)
            rec = controller.approve_topic(
                args.task_id,
                HumanDecision(actor_role="human", reviewer_id=args.reviewer, note=args.note),
            )
            _write_json(out_stream, rec.model_dump(mode="json"))
            return 0

        if args.command == "mark-rendered":
            controller = HITLGateController(storage_path=Path(args.gate_store))
            rec = controller.mark_rendered_pending_review(args.task_id)
            _write_json(out_stream, rec.model_dump(mode="json"))
            return 0

        if args.command == "record-publish":
            controller = HITLGateController(storage_path=Path(args.gate_store))
            rec = controller.record_manual_publish(
                args.task_id,
                HumanDecision(actor_role="human", reviewer_id=args.reviewer, note=args.note),
                platform=args.platform,
                publish_url=args.publish_url,
            )
            _write_json(out_stream, rec.model_dump(mode="json"))
            return 0

        return 1
    except OperatingError as exc:
        _write_json(err_stream, {"ok": False, "error": exc.to_dict()})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
