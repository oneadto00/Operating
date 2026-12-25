"""Content compliance violations, AI disclosure metadata, and compliance report models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ComplianceViolation(BaseModel):
    """Single structured compliance violation found during offline preflight checks."""

    model_config = ConfigDict(extra="forbid")

    rule_category: Literal[
        "ad_law_superlative",
        "platform_forbidden",
        "fact_mismatch",
        "ai_label_missing",
    ]
    severity: Literal["block", "warn"]
    matched_term: str = Field(min_length=1)
    field_path: str = Field(min_length=1)
    message: str = Field(min_length=1)


class AIGeneratedDisclosure(BaseModel):
    """AI-generated content disclosure required by China AI content labeling regulation."""

    model_config = ConfigDict(extra="forbid")

    ai_generated: Literal[True] = True
    regulation_ref: str = Field(default="《人工智能生成合成内容标识办法》", min_length=1)
    overlay_text: str = Field(min_length=1)
    caption_notice: str = Field(min_length=1)
    generator_id: str = Field(default="operating-comfyui", min_length=1)


class ComplianceReport(BaseModel):
    """Aggregate result of forbidden word, fact verification, and AI disclosure checks."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    ruleset_version: str = Field(min_length=1)
    violations: list[ComplianceViolation] = Field(default_factory=list)
    disclosure: AIGeneratedDisclosure
