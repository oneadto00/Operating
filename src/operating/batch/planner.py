"""Batch manifest validation, deterministic seed planning, workflow check, and budget guard."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import redact_text
from operating.config.settings import OperatingSettings
from operating.core.cost import DEFAULT_MODEL_PRICING_CNY, CostEstimator, ModelPricing
from operating.core.schemas import ApprovedTopic
from operating.core.workflow import (
    NodeContractSpec,
    WorkflowValidationReport,
    derive_stage_seed,
    validate_workflow,
)

MAX_BATCH_TOPICS = 50
_SAFE_ID_CHAR_RE = re.compile(r"[^A-Za-z0-9_-]+")

BATCH_MODEL_PRICING_CNY: dict[str, ModelPricing] = {
    **DEFAULT_MODEL_PRICING_CNY,
    "doubao-pro-32k-241215": ModelPricing(
        input_per_1k_tokens=0.0008,
        output_per_1k_tokens=0.0020,
    ),
    "doubao-tts-v1-202501": ModelPricing(per_1k_chars=0.03),
    "volc-visual-enhance-v1-202501": ModelPricing(per_image=0.02),
}


def default_node_specs() -> dict[str, NodeContractSpec]:
    """Return canonical NodeContractSpec definitions for static workflow validation."""
    raw_specs: dict[str, tuple[dict[str, Any], list[str]]] = {
        "CSLoadApprovedTopic": (
            {
                "required": {
                    "topic_json": ("STRING",),
                    "task_id": ("STRING",),
                    "batch_id": ("STRING",),
                    "output_root": ("STRING",),
                }
            },
            ["CS_TOPIC", "CS_META_CTX"],
        ),
        "CSArkScriptGen": (
            {
                "required": {
                    "topic": ("CS_TOPIC",),
                    "meta_ctx": ("CS_META_CTX",),
                    "model_id": ("STRING",),
                    "prompt_version": ("STRING",),
                    "seed": ("INT",),
                    "temperature": ("FLOAT",),
                }
            },
            ["CS_SCRIPT", "CS_META_CTX"],
        ),
        "CSComplianceGate": (
            {
                "required": {
                    "topic": ("CS_TOPIC",),
                    "script": ("CS_SCRIPT",),
                    "meta_ctx": ("CS_META_CTX",),
                    "ruleset_path": ("STRING",),
                }
            },
            ["CS_SCRIPT", "CS_COMPLIANCE", "CS_META_CTX"],
        ),
        "CSDoubaoTTS": (
            {
                "required": {
                    "script": ("CS_SCRIPT",),
                    "meta_ctx": ("CS_META_CTX",),
                    "model_id": ("STRING",),
                    "voice_id": ("STRING",),
                    "seed": ("INT",),
                    "speed": ("FLOAT",),
                }
            },
            ["STRING", "CS_SUBTITLE_SEGMENTS", "CS_META_CTX"],
        ),
        "CSArkSeedream": (
            {
                "required": {
                    "script": ("CS_SCRIPT",),
                    "meta_ctx": ("CS_META_CTX",),
                    "model_id": ("STRING",),
                    "seed": ("INT",),
                    "width": ("INT",),
                    "height": ("INT",),
                }
            },
            ["STRING", "CS_META_CTX"],
        ),
        "CSArkSeedance": (
            {
                "required": {
                    "script": ("CS_SCRIPT",),
                    "reference_image_path": ("STRING",),
                    "meta_ctx": ("CS_META_CTX",),
                    "model_id": ("STRING",),
                    "seed": ("INT",),
                    "duration_sec": ("INT",),
                }
            },
            ["STRING", "CS_META_CTX"],
        ),
        "CSVolcVisualProcess": (
            {
                "required": {
                    "image_path": ("STRING",),
                    "meta_ctx": ("CS_META_CTX",),
                    "model_id": ("STRING",),
                    "operation": (["enhance", "safety_check"],),
                    "seed": ("INT",),
                }
            },
            ["STRING", "CS_META_CTX"],
        ),
        "CSSubtitleGenerate": (
            {
                "required": {
                    "subtitle_segments": ("CS_SUBTITLE_SEGMENTS",),
                    "compliance_report": ("CS_COMPLIANCE",),
                    "meta_ctx": ("CS_META_CTX",),
                }
            },
            ["STRING", "CS_META_CTX"],
        ),
        "CSFFmpegAssemble": (
            {
                "required": {
                    "video_clip_path": ("STRING",),
                    "audio_path": ("STRING",),
                    "ass_path": ("STRING",),
                    "meta_ctx": ("CS_META_CTX",),
                    "width": ("INT",),
                    "height": ("INT",),
                    "fps": ("INT",),
                },
                "optional": {
                    "bgm_audio_path": ("STRING",),
                },
            },
            ["STRING", "STRING", "CS_META_CTX"],
        ),
        "CSQualityCheck": (
            {
                "required": {
                    "video_path": ("STRING",),
                    "meta_ctx": ("CS_META_CTX",),
                    "fail_on_qc_error": ("BOOLEAN",),
                }
            },
            ["CS_QC_REPORT", "CS_META_CTX"],
        ),
        "CSBuildPublishPackage": (
            {
                "required": {
                    "topic": ("CS_TOPIC",),
                    "script": ("CS_SCRIPT",),
                    "compliance_report": ("CS_COMPLIANCE",),
                    "qc_report": ("CS_QC_REPORT",),
                    "video_path": ("STRING",),
                    "cover_path": ("STRING",),
                    "ass_path": ("STRING",),
                    "meta_ctx": ("CS_META_CTX",),
                }
            },
            ["STRING", "STRING"],
        ),
    }
    return {
        class_type: NodeContractSpec.from_input_types(
            class_type=class_type,
            input_types=input_types,
            return_types=return_types,
        )
        for class_type, (input_types, return_types) in raw_specs.items()
    }


def node_specs_from_object_info(
    object_info: Mapping[str, Any],
) -> dict[str, NodeContractSpec]:
    """Convert ComfyUI GET /object_info payload into NodeContractSpec mapping."""
    specs: dict[str, NodeContractSpec] = {}
    for class_type, info in object_info.items():
        if not isinstance(info, Mapping):
            continue
        raw_input = info.get("input", {})
        raw_output = info.get("output", [])
        if not isinstance(raw_input, Mapping) or not isinstance(raw_output, list):
            continue
        specs[str(class_type)] = NodeContractSpec.from_input_types(
            class_type=str(class_type),
            input_types=raw_input,
            return_types=[str(item) for item in raw_output],
        )
    return specs


def derive_task_id(batch_id: str, index: int, topic_id: str) -> str:
    """Derive a deterministic, filesystem-safe task_id matching ^[A-Za-z0-9_-]{1,64}$."""
    _ = batch_id
    cleaned_topic = _SAFE_ID_CHAR_RE.sub("-", topic_id.strip()).strip("-_") or "item"
    candidate = f"task-{index + 1:03d}-{cleaned_topic}"
    return candidate[:64]


def derive_item_base_seed(batch_id: str, topic_id: str, batch_seed: int) -> int:
    """Derive a deterministic 31-bit base_seed per topic from the batch root seed."""
    return derive_stage_seed(batch_seed, f"{batch_id}:{topic_id}")


class BatchManifest(BaseModel):
    """Input manifest declaring 1..50 human-approved topics for standalone batch production."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    batch_seed: int = Field(ge=0, le=2147483647)
    workflow_path: str = Field(default="workflows/course_short_v1_api.json", min_length=1)
    output_root: str = Field(default="outputs", min_length=1)
    bgm_audio_path: str = ""
    topics: list[ApprovedTopic]

    @field_validator("topics", mode="after")
    @classmethod
    def _validate_topics_bounds_and_uniqueness(
        cls,
        topics: list[ApprovedTopic],
    ) -> list[ApprovedTopic]:
        if not topics or len(topics) > MAX_BATCH_TOPICS:
            raise OperatingError(
                code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=(
                    f"BatchManifest 'topics' must contain between 1 and {MAX_BATCH_TOPICS} items, "
                    f"got {len(topics)}"
                ),
                retryable=False,
                details={"topic_count": len(topics), "max_topics": MAX_BATCH_TOPICS},
            )
        seen_ids: set[str] = set()
        for topic in topics:
            if topic.topic_id in seen_ids:
                raise OperatingError(
                    code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
                    stage=PipelineStage.TOPIC_LOAD,
                    message=f"Duplicate topic_id '{topic.topic_id}' in BatchManifest",
                    retryable=False,
                    details={"topic_id": topic.topic_id},
                )
            seen_ids.add(topic.topic_id)
        return topics


class BatchItemPlan(BaseModel):
    """Deterministic per-item execution plan produced by BatchPlanner."""

    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0)
    task_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    topic_id: str = Field(min_length=1)
    topic: ApprovedTopic
    base_seed: int = Field(ge=0, le=2147483647)
    estimated_cost_cny: float = Field(ge=0.0)
    package_dir: str = Field(min_length=1)


class BatchPlan(BaseModel):
    """Validated batch execution plan with workflow report and cost budget estimate."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    batch_seed: int = Field(ge=0, le=2147483647)
    workflow_path: str = Field(min_length=1)
    output_root: str = Field(min_length=1)
    bgm_audio_path: str = ""
    workflow_report: WorkflowValidationReport
    items: list[BatchItemPlan]
    estimated_unit_cost_cny: float = Field(ge=0.0)
    estimated_total_cost_cny: float = Field(ge=0.0)
    daily_budget_cny: float = Field(gt=0.0)
    over_budget: bool = False


class BatchPlanner:
    """Validate manifests, statically verify workflows, plan seeds, and enforce daily budgets."""

    def __init__(
        self,
        settings: OperatingSettings,
        *,
        cost_estimator: CostEstimator | None = None,
        node_specs: Mapping[str, NodeContractSpec] | None = None,
        estimated_unit_cost_cny: float | None = None,
    ) -> None:
        self._settings = settings
        self._cost_estimator = cost_estimator or CostEstimator(pricing=BATCH_MODEL_PRICING_CNY)
        self._node_specs = dict(node_specs) if node_specs is not None else default_node_specs()
        self._estimated_unit_cost_override = estimated_unit_cost_cny

    def load_manifest(self, manifest_path: str | Path) -> BatchManifest:
        """Read and validate a BatchManifest JSON file."""
        path = Path(manifest_path)
        if not path.is_file():
            raise OperatingError(
                code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Batch manifest file does not exist: {path}",
                retryable=False,
                details={"manifest_path": str(path)},
            )
        try:
            raw_data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OperatingError(
                code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Failed to parse batch manifest JSON: {redact_text(str(exc))}",
                retryable=False,
                details={"manifest_path": str(path)},
            ) from exc

        if not isinstance(raw_data, dict):
            raise OperatingError(
                code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message="Batch manifest root JSON value must be an object",
                retryable=False,
                details={"manifest_path": str(path)},
            )

        try:
            return BatchManifest.model_validate(raw_data)
        except OperatingError:
            raise
        except ValidationError as exc:
            raise OperatingError(
                code=ErrorCode.E7001_BATCH_MANIFEST_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Batch manifest schema validation failed: {redact_text(str(exc))}",
                retryable=False,
                details={"manifest_path": str(path)},
            ) from exc

    def load_workflow(self, workflow_path: str | Path) -> dict[str, Any]:
        """Load a ComfyUI API-format workflow JSON file."""
        path = Path(workflow_path)
        if not path.is_file():
            raise OperatingError(
                code=ErrorCode.E6001_WORKFLOW_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Workflow file does not exist: {path}",
                retryable=False,
                details={"workflow_path": str(path)},
            )
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OperatingError(
                code=ErrorCode.E6001_WORKFLOW_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message=f"Failed to parse workflow JSON: {redact_text(str(exc))}",
                retryable=False,
                details={"workflow_path": str(path)},
            ) from exc
        if not isinstance(parsed, dict):
            raise OperatingError(
                code=ErrorCode.E6001_WORKFLOW_INVALID,
                stage=PipelineStage.TOPIC_LOAD,
                message="Workflow JSON root value must be an object",
                retryable=False,
                details={"workflow_path": str(path)},
            )
        return parsed

    def _estimate_unit_budget(self, workflow: Mapping[str, Any]) -> float:
        if self._estimated_unit_cost_override is not None:
            return round(self._estimated_unit_cost_override, 6)

        llm_model = "doubao-1-5-pro-32k-250115"
        image_model = "doubao-seedream-3-0-t2i-250415"
        tts_model = "volcano-tts-zh-v1"
        video_model = "doubao-seedance-1-0-lite-i2v-250428"
        visual_process_model: str | None = None
        video_seconds = 5.0

        for node_def in workflow.values():
            if not isinstance(node_def, Mapping):
                continue
            class_type = str(node_def.get("class_type", ""))
            inputs = node_def.get("inputs")
            if not isinstance(inputs, Mapping):
                continue
            model_id = inputs.get("model_id")
            if not isinstance(model_id, str) or not model_id.strip():
                continue
            if class_type == "CSArkScriptGen":
                llm_model = model_id.strip()
            elif class_type == "CSArkSeedream":
                image_model = model_id.strip()
            elif class_type == "CSDoubaoTTS":
                tts_model = model_id.strip()
            elif class_type == "CSArkSeedance":
                video_model = model_id.strip()
                raw_dur = inputs.get("duration_sec")
                if isinstance(raw_dur, (int, float)) and raw_dur > 0:
                    video_seconds = float(raw_dur)
            elif class_type == "CSVolcVisualProcess":
                visual_process_model = model_id.strip()

        unit_cost = self._cost_estimator.estimate_video_unit_budget(
            llm_model_id=llm_model,
            image_model_id=image_model,
            tts_model_id=tts_model,
            video_model_id=video_model,
            image_count=1,
            video_seconds=video_seconds,
            narration_chars=300,
        )
        if visual_process_model is not None:
            unit_cost = round(
                unit_cost
                + self._cost_estimator.estimate_image_cost(
                    model_id=visual_process_model,
                    image_count=1,
                ),
                6,
            )
        return unit_cost

    def build_plan(
        self,
        manifest: BatchManifest,
        *,
        workflow_path_override: str | Path | None = None,
        allow_over_budget: bool = False,
        node_specs: Mapping[str, NodeContractSpec] | None = None,
    ) -> tuple[BatchPlan, dict[str, Any]]:
        """Validate workflow, compute deterministic seeds, and enforce daily budget cap."""
        effective_wf_path = str(
            workflow_path_override if workflow_path_override is not None else manifest.workflow_path
        )
        template_workflow = self.load_workflow(effective_wf_path)
        active_specs = node_specs if node_specs is not None else self._node_specs
        wf_report = validate_workflow(template_workflow, active_specs)

        unit_cost = self._estimate_unit_budget(template_workflow)
        total_cost = round(unit_cost * len(manifest.topics), 6)
        daily_budget = self._settings.operating_daily_budget_cny
        over_budget = total_cost > daily_budget

        if over_budget and not allow_over_budget:
            raise OperatingError(
                code=ErrorCode.E7003_BUDGET_EXCEEDED,
                stage=PipelineStage.TOPIC_LOAD,
                message=(
                    f"Estimated batch cost {total_cost:.2f} CNY exceeds daily budget "
                    f"{daily_budget:.2f} CNY for {len(manifest.topics)} items"
                ),
                retryable=False,
                details={
                    "batch_id": manifest.batch_id,
                    "item_count": len(manifest.topics),
                    "estimated_unit_cost_cny": unit_cost,
                    "estimated_total_cost_cny": total_cost,
                    "daily_budget_cny": daily_budget,
                },
            )

        items: list[BatchItemPlan] = []
        for idx, topic in enumerate(manifest.topics):
            task_id = derive_task_id(manifest.batch_id, idx, topic.topic_id)
            base_seed = derive_item_base_seed(
                manifest.batch_id,
                topic.topic_id,
                manifest.batch_seed,
            )
            package_dir = str(
                Path(manifest.output_root) / manifest.batch_id / task_id / "publish_package"
            )
            items.append(
                BatchItemPlan(
                    index=idx,
                    task_id=task_id,
                    topic_id=topic.topic_id,
                    topic=topic,
                    base_seed=base_seed,
                    estimated_cost_cny=unit_cost,
                    package_dir=package_dir,
                )
            )

        plan = BatchPlan(
            batch_id=manifest.batch_id,
            batch_seed=manifest.batch_seed,
            workflow_path=effective_wf_path,
            output_root=manifest.output_root,
            bgm_audio_path=manifest.bgm_audio_path,
            workflow_report=wf_report,
            items=items,
            estimated_unit_cost_cny=unit_cost,
            estimated_total_cost_cny=total_cost,
            daily_budget_cny=daily_budget,
            over_budget=over_budget,
        )
        return plan, template_workflow

    def build_plan_from_file(
        self,
        manifest_path: str | Path,
        *,
        workflow_path_override: str | Path | None = None,
        allow_over_budget: bool = False,
        node_specs: Mapping[str, NodeContractSpec] | None = None,
    ) -> tuple[BatchPlan, dict[str, Any]]:
        """Load manifest JSON from disk and build the validated BatchPlan."""
        manifest = self.load_manifest(manifest_path)
        return self.build_plan(
            manifest,
            workflow_path_override=workflow_path_override,
            allow_over_budget=allow_over_budget,
            node_specs=node_specs,
        )
