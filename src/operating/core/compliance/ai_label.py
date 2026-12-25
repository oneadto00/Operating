"""AI-generated content disclosure builder and validator."""

from __future__ import annotations

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.schemas.compliance import AIGeneratedDisclosure

REGULATION_TITLE = "《人工智能生成合成内容标识办法》"
DEFAULT_OVERLAY_TEXT = "本视频由AI辅助生成，内容仅供学习参考"
DEFAULT_CAPTION_NOTICE = (
    "合规声明：本视频含AI生成合成内容，仅供课程学习参考（依据《人工智能生成合成内容标识办法》）。"
)


def build_ai_disclosure(
    *,
    overlay_text: str = DEFAULT_OVERLAY_TEXT,
    caption_notice: str = DEFAULT_CAPTION_NOTICE,
    generator_id: str = "operating-comfyui",
) -> AIGeneratedDisclosure:
    """Build a compliant AI-generated content disclosure payload."""
    disclosure = AIGeneratedDisclosure(
        ai_generated=True,
        regulation_ref=REGULATION_TITLE,
        overlay_text=overlay_text.strip(),
        caption_notice=caption_notice.strip(),
        generator_id=generator_id.strip(),
    )
    return validate_ai_disclosure(disclosure)


def validate_ai_disclosure(
    disclosure: AIGeneratedDisclosure | None,
) -> AIGeneratedDisclosure:
    """Validate that required AI-generated content labeling fields are present and non-empty."""
    if disclosure is None:
        raise OperatingError(
            code=ErrorCode.E2005_AI_LABEL_MISSING,
            stage=PipelineStage.COMPLIANCE_CHECK,
            message="Missing mandatory AI-generated content disclosure",
            retryable=False,
            details={"regulation_ref": REGULATION_TITLE},
        )

    if (
        disclosure.ai_generated is not True
        or "人工智能生成合成内容标识办法" not in disclosure.regulation_ref
        or not disclosure.overlay_text.strip()
        or not disclosure.caption_notice.strip()
        or not disclosure.generator_id.strip()
    ):
        raise OperatingError(
            code=ErrorCode.E2005_AI_LABEL_MISSING,
            stage=PipelineStage.COMPLIANCE_CHECK,
            message="Incomplete AI-generated content disclosure fields",
            retryable=False,
            details={"regulation_ref": disclosure.regulation_ref},
        )
    return disclosure
