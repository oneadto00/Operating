"""Unit and contract tests for CostEstimator and MetaRecord serialization."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import (
    REDACTED_PLACEHOLDER,
    clear_registered_secrets,
    register_secrets,
)
from operating.core.compliance import build_ai_disclosure
from operating.core.cost import (
    CostEstimator,
    build_meta_record,
    serialize_meta_json,
    write_meta_json,
)
from operating.core.schemas import (
    ComplianceReport,
    MetaRecord,
    QCCheckItem,
    QCReport,
    StepExecutionMetric,
)

META_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "meta.schema.json"


def test_cost_estimator_calculates_pinned_model_costs_and_rejects_unpinned() -> None:
    estimator = CostEstimator()

    llm_cost = estimator.estimate_llm_cost(
        model_id="doubao-1-5-pro-32k-250115",
        input_tokens=2000,
        output_tokens=1000,
    )
    assert llm_cost > 0.0

    image_cost = estimator.estimate_image_cost(
        model_id="doubao-seedream-3-0-t2i-250415",
        image_count=4,
    )
    assert image_cost > 0.0

    tts_cost = estimator.estimate_tts_cost(
        model_id="volcano-tts-zh-v1",
        characters=500,
    )
    assert tts_cost > 0.0

    video_cost = estimator.estimate_video_cost(
        model_id="doubao-seedance-1-0-lite-i2v-250428",
        duration_sec=5.0,
    )
    assert video_cost > 0.0

    for bad_id in ("doubao-pro-latest", "unknown-unpinned-model"):
        with pytest.raises(OperatingError) as exc_info:
            estimator.estimate_llm_cost(model_id=bad_id, input_tokens=100, output_tokens=100)
        assert exc_info.value.code == ErrorCode.E1003_MODEL_UNPINNED


def test_build_and_serialize_meta_json_matches_contract_and_redacts_secrets(
    tmp_path: Path,
    dummy_secrets: dict[str, str],
) -> None:
    clear_registered_secrets()
    secret_val = dummy_secrets["ARK_API_KEY"]
    register_secrets([secret_val])

    disclosure = build_ai_disclosure()
    compliance = ComplianceReport(
        passed=True,
        ruleset_version="1.0.0",
        violations=[],
        disclosure=disclosure,
    )
    qc = QCReport(
        passed=True,
        checks=[
            QCCheckItem(
                dimension="duration",
                passed=True,
                measured_value=45.0,
                threshold_desc="15.0 <= duration <= 90.0",
                error_code=None,
            )
        ],
    )
    steps = [
        StepExecutionMetric(
            stage=PipelineStage.SCRIPT_GEN,
            model_id="doubao-1-5-pro-32k-250115",
            seed=1001,
            params={"temperature": 0.2, "debug_header": f"Bearer {secret_val}"},
            duration_ms=1100,
            retries=0,
            cost_cny=0.012,
            status="ok",
            error_code=None,
        ),
        StepExecutionMetric(
            stage=PipelineStage.VISUAL_GEN,
            model_id="doubao-seedream-3-0-t2i-250415",
            seed=1002,
            params={"width": 1080, "height": 1920, "api_key": secret_val},
            duration_ms=2400,
            retries=1,
            cost_cny=0.32,
            status="ok",
            error_code=None,
        ),
    ]

    meta = build_meta_record(
        task_id="task-20261225-001",
        batch_id="batch-20261225",
        topic_id="topic-gd-01",
        topic_title="梯度下降的核心直觉",
        template_version="v1.0.0",
        prompt_version="1.0.0",
        prompt_sha256="a" * 64,
        steps=steps,
        compliance_result=compliance,
        qc_result=qc,
        ai_disclosure=disclosure,
        created_at=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
    )
    assert isinstance(meta, MetaRecord)
    assert meta.total_duration_ms == 3500
    assert meta.total_retries == 1
    assert meta.total_cost_cny == pytest.approx(0.332, rel=1e-6)

    raw_json = serialize_meta_json(meta)
    assert secret_val not in raw_json
    assert REDACTED_PLACEHOLDER in raw_json

    out_file = tmp_path / "meta.json"
    write_meta_json(meta, out_file)
    written_text = out_file.read_text(encoding="utf-8")
    assert secret_val not in written_text

    parsed = json.loads(written_text)
    schema = json.loads(META_SCHEMA_PATH.read_text(encoding="utf-8"))

    # Exact top-level key compliance (`additionalProperties: false`)
    assert set(parsed.keys()) == set(schema["required"])
    assert parsed["schema_version"] == schema["properties"]["schema_version"]["const"]
    assert re.fullmatch(schema["properties"]["prompt_sha256"]["pattern"], parsed["prompt_sha256"])

    step_required = set(schema["properties"]["steps"]["items"]["required"])
    for step_dict in parsed["steps"]:
        assert step_required.issubset(step_dict.keys())

    ai_required = set(schema["properties"]["ai_disclosure"]["required"])
    assert ai_required.issubset(parsed["ai_disclosure"].keys())
    assert parsed["ai_disclosure"]["ai_generated"] is True
