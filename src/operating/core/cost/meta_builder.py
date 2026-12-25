"""MetaRecord builder and redacted meta.json serializer."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from operating.config.redaction import assert_no_exposed_secret, redact_mapping
from operating.core.compliance.ai_label import validate_ai_disclosure
from operating.core.schemas.compliance import AIGeneratedDisclosure, ComplianceReport
from operating.core.schemas.meta import MetaRecord, StepExecutionMetric
from operating.core.schemas.qc import QCReport


def build_meta_record(
    *,
    task_id: str,
    batch_id: str,
    topic_id: str,
    topic_title: str,
    template_version: str,
    prompt_version: str,
    prompt_sha256: str,
    steps: list[StepExecutionMetric],
    compliance_result: ComplianceReport,
    qc_result: QCReport | None,
    ai_disclosure: AIGeneratedDisclosure,
    created_at: datetime | None = None,
) -> MetaRecord:
    """Assemble a validated MetaRecord with redacted step parameters and cost totals."""
    validated_disclosure = validate_ai_disclosure(ai_disclosure)
    sanitized_steps = [
        step.model_copy(update={"params": redact_mapping(step.params)}) for step in steps
    ]

    total_duration_ms = sum(step.duration_ms for step in sanitized_steps)
    total_retries = sum(step.retries for step in sanitized_steps)
    total_cost_cny = round(sum(step.cost_cny for step in sanitized_steps), 6)

    return MetaRecord(
        task_id=task_id,
        batch_id=batch_id,
        topic_id=topic_id,
        topic_title=topic_title,
        template_version=template_version,
        prompt_version=prompt_version,
        prompt_sha256=prompt_sha256,
        steps=sanitized_steps,
        total_duration_ms=total_duration_ms,
        total_retries=total_retries,
        total_cost_cny=total_cost_cny,
        compliance_result=compliance_result,
        qc_result=qc_result,
        ai_disclosure=validated_disclosure,
        created_at=created_at if created_at is not None else datetime.now(tz=UTC),
    )


def serialize_meta_json(meta: MetaRecord) -> str:
    """Serialize MetaRecord to formatted UTF-8 JSON after redaction and secret check."""
    raw_dict = meta.model_dump(mode="json")
    sanitized = redact_mapping(raw_dict)
    assert_no_exposed_secret(sanitized)
    return json.dumps(sanitized, ensure_ascii=False, indent=2) + "\n"


def write_meta_json(meta: MetaRecord, output_path: Path) -> Path:
    """Atomically write redacted meta.json to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = serialize_meta_json(meta)
    tmp_path = output_path.with_suffix(f"{output_path.suffix}.tmp")
    tmp_path.write_text(rendered, encoding="utf-8")
    os.replace(tmp_path, output_path)
    return output_path
