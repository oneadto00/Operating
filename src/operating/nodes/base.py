"""Shared thin-adapter utilities, MetaContext carrier, and RuntimeRegistry for CS* nodes."""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from operating.clients import ArkClient, DoubaoTTSClient, VolcVisualClient
from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.logging import get_logger
from operating.config.redaction import redact_text
from operating.config.settings import OperatingSettings, load_runtime_settings
from operating.core.cost import DEFAULT_MODEL_PRICING_CNY, CostEstimator, ModelPricing
from operating.core.schemas import StepExecutionMetric

_logger = get_logger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PROMPTS_ROOT = REPO_ROOT / "prompts"

NODE_MODEL_PRICING_CNY: dict[str, ModelPricing] = {
    **DEFAULT_MODEL_PRICING_CNY,
    "doubao-pro-32k-241215": ModelPricing(
        input_per_1k_tokens=0.0008,
        output_per_1k_tokens=0.0020,
    ),
    "doubao-tts-v1-202501": ModelPricing(per_1k_chars=0.03),
    "volc-visual-enhance-v1-202501": ModelPricing(per_image=0.02),
    "local-topic-v1": ModelPricing(),
    "local-compliance-v1": ModelPricing(),
    "local-package-v1": ModelPricing(),
}


class CommandResult(BaseModel):
    """Structured result from executing an external media command without a shell."""

    model_config = ConfigDict(extra="forbid")

    returncode: int
    stdout: str = ""
    stderr: str = ""


class SubprocessRunner(Protocol):
    """Protocol for injectable command execution (real subprocess or offline mock)."""

    def run(self, command: list[str], *, stage: PipelineStage) -> CommandResult: ...


class DefaultSubprocessRunner:
    """Safe subprocess runner strictly forbidding shell=True execution."""

    def run(self, command: list[str], *, stage: PipelineStage) -> CommandResult:
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
            )
        except OSError as exc:
            err_code = (
                ErrorCode.E4004_MEDIA_PROBE_FAILED
                if stage == PipelineStage.QC_CHECK
                else ErrorCode.E4003_FFMPEG_EXEC_FAILED
            )
            raise OperatingError(
                code=err_code,
                stage=stage,
                message=f"Failed to execute media binary '{command[0]}': {redact_text(str(exc))}",
                retryable=True,
                details={"binary": command[0]},
            ) from exc
        return CommandResult(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )


class MetaContext(BaseModel):
    """Immutable observability and cost carrier passed across ComfyUI CS* nodes."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1)
    batch_id: str = Field(min_length=1)
    topic_id: str = Field(min_length=1)
    topic_title: str = Field(min_length=1)
    visual_style: str = Field(default="简洁教学视觉卡片风", min_length=1)
    template_version: str = Field(default="v1.0.0", min_length=1)
    prompt_version: str = Field(default="1.0.0", min_length=1)
    prompt_sha256: str = Field(default="0" * 64, pattern=r"^[a-f0-9]{64}$")
    work_dir: str = Field(min_length=1)
    steps: list[StepExecutionMetric] = Field(default_factory=list)

    def with_step(
        self,
        metric: StepExecutionMetric,
        *,
        prompt_version: str | None = None,
        prompt_sha256: str | None = None,
        template_version: str | None = None,
    ) -> MetaContext:
        """Return a new MetaContext appending `metric` and optional version fields."""
        updates: dict[str, Any] = {"steps": [*self.steps, metric]}
        if prompt_version is not None:
            updates["prompt_version"] = prompt_version
        if prompt_sha256 is not None:
            updates["prompt_sha256"] = prompt_sha256
        if template_version is not None:
            updates["template_version"] = template_version
        return self.model_copy(update=updates)

    def to_json(self) -> str:
        """Serialize MetaContext to canonical JSON string."""
        return self.model_dump_json()

    @classmethod
    def from_json(cls, raw: str, *, stage: PipelineStage) -> MetaContext:
        """Deserialize and validate MetaContext JSON string."""
        return parse_model_json(raw, cls, stage=stage, label="meta_ctx")


def compute_is_changed_hash(**kwargs: Any) -> str:
    """Compute a deterministic SHA-256 cache signature for ComfyUI IS_CHANGED."""
    canonical = json.dumps(
        kwargs,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_model_json(
    raw: str,
    model_cls: type[TModel],
    *,
    stage: PipelineStage,
    label: str,
) -> TModel:
    """Validate a JSON string into a Pydantic model or raise OperatingError(E2002)."""
    try:
        return model_cls.model_validate_json(raw)
    except OperatingError:
        raise
    except ValidationError as exc:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=stage,
            message=f"Invalid {label} JSON payload: {redact_text(str(exc))}",
            retryable=False,
            details={"field": label},
        ) from exc


def parse_list_json(
    raw: str,
    item_cls: type[TModel],
    *,
    stage: PipelineStage,
    label: str,
) -> list[TModel]:
    """Validate a JSON array string into a typed list of Pydantic models."""
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=stage,
            message=f"Invalid {label} JSON array: {redact_text(str(exc))}",
            retryable=False,
            details={"field": label},
        ) from exc

    if not isinstance(decoded, list):
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=stage,
            message=f"Expected JSON array for {label}",
            retryable=False,
            details={"field": label},
        )

    try:
        return [item_cls.model_validate(item) for item in decoded]
    except OperatingError:
        raise
    except ValidationError as exc:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=stage,
            message=f"Invalid {label} JSON array item: {redact_text(str(exc))}",
            retryable=False,
            details={"field": label},
        ) from exc


def resolve_repo_relative_path(raw_path: str) -> Path:
    """Resolve an absolute, CWD-relative, or repo-root-relative path."""
    candidate = Path(raw_path)
    if candidate.is_absolute() or candidate.exists():
        return candidate
    repo_candidate = REPO_ROOT / candidate
    if repo_candidate.exists():
        return repo_candidate
    return candidate


def elapsed_ms(started_monotonic: float) -> int:
    """Return non-negative elapsed milliseconds since `started_monotonic`."""
    return max(0, int((time.monotonic() - started_monotonic) * 1000))


class RuntimeContext:
    """Dependency container supplying env-backed clients and runners to thin CS* nodes."""

    def __init__(
        self,
        *,
        settings: OperatingSettings | None = None,
        ark_client: ArkClient | None = None,
        doubao_tts_client: DoubaoTTSClient | None = None,
        volc_visual_client: VolcVisualClient | None = None,
        subprocess_runner: SubprocessRunner | None = None,
        prompts_root: Path | None = None,
        cost_estimator: CostEstimator | None = None,
    ) -> None:
        self._settings = settings
        self._ark_client = ark_client
        self._doubao_tts_client = doubao_tts_client
        self._volc_visual_client = volc_visual_client
        self.subprocess_runner: SubprocessRunner = subprocess_runner or DefaultSubprocessRunner()
        self.prompts_root: Path = prompts_root or DEFAULT_PROMPTS_ROOT
        self.cost_estimator: CostEstimator = cost_estimator or CostEstimator(
            pricing=NODE_MODEL_PRICING_CNY
        )

    def get_settings(self) -> OperatingSettings:
        """Return injected or lazily loaded OperatingSettings."""
        if self._settings is None:
            self._settings = load_runtime_settings()
        return self._settings

    def get_ark_client(self) -> ArkClient:
        """Return injected or lazily initialized ArkClient."""
        if self._ark_client is None:
            self._ark_client = ArkClient(self.get_settings())
        return self._ark_client

    def get_doubao_tts_client(self) -> DoubaoTTSClient:
        """Return injected or lazily initialized DoubaoTTSClient."""
        if self._doubao_tts_client is None:
            self._doubao_tts_client = DoubaoTTSClient(self.get_settings())
        return self._doubao_tts_client

    def get_volc_visual_client(self) -> VolcVisualClient:
        """Return injected or lazily initialized VolcVisualClient."""
        if self._volc_visual_client is None:
            self._volc_visual_client = VolcVisualClient(self.get_settings())
        return self._volc_visual_client


class RuntimeRegistry:
    """Process-level registry with scoped override support for offline node testing."""

    _lock = threading.RLock()
    _stack: list[RuntimeContext] = []

    @classmethod
    def current(cls) -> RuntimeContext:
        """Return the active RuntimeContext (or default env-backed instance)."""
        with cls._lock:
            if cls._stack:
                return cls._stack[-1]
            return RuntimeContext()

    @classmethod
    @contextmanager
    def override(
        cls,
        *,
        settings: OperatingSettings | None = None,
        ark_client: ArkClient | None = None,
        doubao_tts_client: DoubaoTTSClient | None = None,
        volc_visual_client: VolcVisualClient | None = None,
        subprocess_runner: SubprocessRunner | None = None,
        prompts_root: Path | None = None,
        cost_estimator: CostEstimator | None = None,
    ) -> Iterator[RuntimeContext]:
        """Temporarily replace the active RuntimeContext for offline tests."""
        ctx = RuntimeContext(
            settings=settings,
            ark_client=ark_client,
            doubao_tts_client=doubao_tts_client,
            volc_visual_client=volc_visual_client,
            subprocess_runner=subprocess_runner,
            prompts_root=prompts_root,
            cost_estimator=cost_estimator,
        )
        with cls._lock:
            cls._stack.append(ctx)
        try:
            yield ctx
        finally:
            with cls._lock:
                cls._stack.pop()


def log_node_complete(stage: PipelineStage, node_name: str, task_id: str, duration_ms: int) -> None:
    """Emit structured JSONL info log after a node finishes cleanly."""
    _logger.info(
        "Node %s completed in %dms",
        node_name,
        duration_ms,
        extra={"stage": stage.value, "task_id": task_id},
    )
