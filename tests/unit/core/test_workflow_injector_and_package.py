"""Unit tests for deterministic seed derivation, whitelist param injection, and package checks."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.fixtures.mock_clients import (
    TINY_MP4_BYTES,
    TINY_PNG_BYTES,
    build_sample_approved_topic_dict,
)

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import clear_registered_secrets, register_secrets
from operating.core.compliance import build_ai_disclosure
from operating.core.cost import build_meta_record, write_meta_json
from operating.core.schemas import (
    ApprovedTopic,
    ComplianceReport,
    QCCheckItem,
    QCReport,
    StepExecutionMetric,
)
from operating.core.workflow import (
    WorkflowRuntimeParams,
    derive_stage_seed,
    inject_runtime_params,
    validate_publish_package,
)

WORKFLOW_PATH = Path(__file__).resolve().parents[3] / "workflows" / "course_short_v1_api.json"
PARAMS_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "contracts" / "workflow_params.schema.json"
)


def _sample_topic() -> ApprovedTopic:
    return ApprovedTopic.model_validate(build_sample_approved_topic_dict())


def _create_valid_publish_package(pkg_dir: Path) -> None:
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "video.mp4").write_bytes(TINY_MP4_BYTES)
    (pkg_dir / "cover.png").write_bytes(TINY_PNG_BYTES)
    (pkg_dir / "subtitles.ass").write_text(
        "[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\n"
        "Style: AIDisclosure,Noto Sans CJK SC,28,&H40FFFFFF,0,0,0,0,0,0,0,100,100,"
        "0,0,1,2,0,9,36,36,48,1\n"
        "[Events]\nDialogue: 1,0:00:00.00,0:00:45.00,AIDisclosure,,0,0,0,,AI生成内容\n",
        encoding="utf-8",
    )
    disclosure = build_ai_disclosure()
    (pkg_dir / "copy.txt").write_text(
        f"标题：课程短视频\n合规声明（{disclosure.regulation_ref}）：{disclosure.caption_notice}\n",
        encoding="utf-8",
    )
    comp = ComplianceReport(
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
            ),
            QCCheckItem(
                dimension="black_frame",
                passed=True,
                measured_value=0.0,
                threshold_desc="total <= 1.0",
                error_code=None,
            ),
            QCCheckItem(
                dimension="loudness",
                passed=True,
                measured_value=-16.0,
                threshold_desc="-18.0 <= lufs <= -14.0",
                error_code=None,
            ),
            QCCheckItem(
                dimension="av_sync",
                passed=True,
                measured_value=0.02,
                threshold_desc="drift <= 0.15",
                error_code=None,
            ),
        ],
    )
    step = StepExecutionMetric(
        stage=PipelineStage.SCRIPT_GEN,
        model_id="doubao-pro-32k-241215",
        seed=42,
        params={},
        duration_ms=500,
        retries=0,
        cost_cny=0.01,
        status="ok",
    )
    meta = build_meta_record(
        task_id="task-001",
        batch_id="batch-001",
        topic_id="topic-001",
        topic_title="三步拆解 Python 列表推导式",
        template_version="v1.0.0",
        prompt_version="1.0.0",
        prompt_sha256="b" * 64,
        steps=[step],
        compliance_result=comp,
        qc_result=qc,
        ai_disclosure=disclosure,
        created_at=datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC),
    )
    write_meta_json(meta, pkg_dir / "meta.json")


def test_derive_stage_seed_is_deterministic_and_distinct_per_stage() -> None:
    s1_a = derive_stage_seed(2026, "2:CSArkScriptGen")
    s1_b = derive_stage_seed(2026, "2:CSArkScriptGen")
    s2 = derive_stage_seed(2026, "4:CSDoubaoTTS")
    s3 = derive_stage_seed(2026, "5:CSArkSeedream")
    s4 = derive_stage_seed(2027, "2:CSArkScriptGen")

    assert s1_a == s1_b
    assert 1 <= s1_a <= 2147483647
    assert len({s1_a, s2, s3, s4}) == 4


def test_inject_runtime_params_preserves_topology_defaults_and_rejects_extra_fields() -> None:
    schema = json.loads(PARAMS_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert set(WorkflowRuntimeParams.model_fields.keys()) == set(schema["properties"].keys())

    # Attempting to pass non-whitelisted model_id override is strictly rejected.
    with pytest.raises(ValidationError):
        WorkflowRuntimeParams.model_validate(
            {
                "topic": build_sample_approved_topic_dict(),
                "task_id": "t-001",
                "batch_id": "b-001",
                "base_seed": 2026,
                "model_id": "hijacked-model",
            }
        )

    template = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    template_snapshot = copy.deepcopy(template)

    params = WorkflowRuntimeParams(
        topic=_sample_topic(),
        task_id="task-2026-01",
        batch_id="batch-2026",
        output_root="outputs",
        base_seed=2026,
        bgm_audio_path="assets/bgm.wav",
    )

    patched_a = inject_runtime_params(template, params)
    patched_b = inject_runtime_params(template, params)

    # Template must remain untouched and repeated injection must be byte-identical.
    assert template == template_snapshot
    assert json.dumps(patched_a, sort_keys=True) == json.dumps(patched_b, sort_keys=True)

    # Topology & locked defaults must remain 100% invariant.
    assert set(patched_a.keys()) == set(template.keys())
    for nid in template:
        assert patched_a[nid]["class_type"] == template[nid]["class_type"]
    assert patched_a["2"]["inputs"]["model_id"] == template["2"]["inputs"]["model_id"]
    assert patched_a["2"]["inputs"]["prompt_version"] == template["2"]["inputs"]["prompt_version"]
    assert patched_a["3"]["inputs"]["ruleset_path"] == template["3"]["inputs"]["ruleset_path"]
    assert patched_a["4"]["inputs"]["model_id"] == template["4"]["inputs"]["model_id"]
    assert patched_a["5"]["inputs"]["model_id"] == template["5"]["inputs"]["model_id"]
    assert patched_a["6"]["inputs"]["model_id"] == template["6"]["inputs"]["model_id"]
    assert patched_a["7"]["inputs"]["model_id"] == template["7"]["inputs"]["model_id"]

    # Whitelist fields and deterministic seeds must be updated.
    assert patched_a["1"]["inputs"]["task_id"] == "task-2026-01"
    assert patched_a["1"]["inputs"]["batch_id"] == "batch-2026"
    assert patched_a["9"]["inputs"]["bgm_audio_path"] == "assets/bgm.wav"
    derived_seeds = [patched_a[nid]["inputs"]["seed"] for nid in ("2", "4", "5", "6", "7")]
    assert len(set(derived_seeds)) == 5


def test_validate_publish_package_success_and_failure_modes(tmp_path: Path) -> None:
    clear_registered_secrets()
    pkg_dir = tmp_path / "publish_package"
    _create_valid_publish_package(pkg_dir)

    manifest = validate_publish_package(pkg_dir)
    assert manifest.task_id == "task-001"
    assert manifest.video_file == "video.mp4"
    assert manifest.disclosure.ai_generated is True

    # Missing required file -> E2002_SCHEMA_INVALID
    missing_video_dir = tmp_path / "missing_video"
    _create_valid_publish_package(missing_video_dir)
    (missing_video_dir / "video.mp4").unlink()
    with pytest.raises(OperatingError) as exc_missing:
        validate_publish_package(missing_video_dir)
    assert exc_missing.value.code == ErrorCode.E2002_SCHEMA_INVALID

    # Missing AI disclosure in copy.txt -> E2005_AI_LABEL_MISSING
    missing_label_dir = tmp_path / "missing_label"
    _create_valid_publish_package(missing_label_dir)
    (missing_label_dir / "copy.txt").write_text("普通课程文案，没有任何声明。\n", encoding="utf-8")
    with pytest.raises(OperatingError) as exc_label:
        validate_publish_package(missing_label_dir)
    assert exc_label.value.code == ErrorCode.E2005_AI_LABEL_MISSING

    # Leaked secret in meta.json -> E1002_SECRET_EXPOSED
    leaked_dir = tmp_path / "leaked_meta"
    _create_valid_publish_package(leaked_dir)
    secret_val = "DUMMY_LEAKED_META_SECRET_999"
    register_secrets([secret_val])
    meta_file = leaked_dir / "meta.json"
    meta_file.write_text(
        meta_file.read_text(encoding="utf-8").replace("batch-001", secret_val),
        encoding="utf-8",
    )
    with pytest.raises(OperatingError) as exc_secret:
        validate_publish_package(leaked_dir)
    assert exc_secret.value.code == ErrorCode.E1002_SECRET_EXPOSED
