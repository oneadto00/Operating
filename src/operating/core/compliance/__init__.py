"""Unified offline content compliance engine (forbidden words, fact check, AI disclosure)."""

from __future__ import annotations

from pathlib import Path

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.compliance.ai_label import (
    DEFAULT_CAPTION_NOTICE,
    DEFAULT_OVERLAY_TEXT,
    REGULATION_TITLE,
    build_ai_disclosure,
    validate_ai_disclosure,
)
from operating.core.compliance.fact_check import CourseFactChecker
from operating.core.compliance.words import ForbiddenWordChecker
from operating.core.schemas.compliance import (
    AIGeneratedDisclosure,
    ComplianceReport,
    ComplianceViolation,
)
from operating.core.schemas.script import CourseScript
from operating.core.schemas.topic import ApprovedTopic

_DEFAULT_RULESET_PATH = (
    Path(__file__).resolve().parents[4] / "prompts" / "compliance" / "v1.0.0.json"
)


def run_compliance_check(
    topic: ApprovedTopic,
    script: CourseScript,
    disclosure: AIGeneratedDisclosure | None,
    *,
    ruleset_path: Path | None = None,
) -> ComplianceReport:
    """Run forbidden-word, course-fact, and AI disclosure compliance checks offline."""
    validated_disclosure = validate_ai_disclosure(disclosure)
    word_checker = ForbiddenWordChecker(ruleset_path or _DEFAULT_RULESET_PATH)
    fact_checker = CourseFactChecker()

    violations: list[ComplianceViolation] = []
    violations.extend(word_checker.scan_script(script))
    violations.extend(fact_checker.check(topic, script))

    passed = not any(v.severity == "block" for v in violations)
    return ComplianceReport(
        passed=passed,
        ruleset_version=word_checker.version,
        violations=violations,
        disclosure=validated_disclosure,
    )


def check_script_compliance(
    topic: ApprovedTopic,
    script: CourseScript,
    *,
    disclosure: AIGeneratedDisclosure | None = None,
    ruleset_path: Path | None = None,
) -> ComplianceReport:
    """Convenience entrypoint that supplies the default AI disclosure when omitted."""
    active_disclosure = disclosure if disclosure is not None else build_ai_disclosure()
    return run_compliance_check(
        topic=topic,
        script=script,
        disclosure=active_disclosure,
        ruleset_path=ruleset_path,
    )


def enforce_compliance_report(report: ComplianceReport) -> None:
    """Raise an OperatingError with the appropriate E2003-E2005 code if compliance failed."""
    if report.passed:
        return

    blocking = [v for v in report.violations if v.severity == "block"]
    categories = {v.rule_category for v in blocking}
    if "ad_law_superlative" in categories or "platform_forbidden" in categories:
        code = ErrorCode.E2003_FORBIDDEN_WORD
        summary = "Script contains forbidden Advertising Law or platform terms"
    elif "fact_mismatch" in categories:
        code = ErrorCode.E2004_FACT_MISMATCH
        summary = "Script contains unverified or contradictory course facts"
    else:
        code = ErrorCode.E2005_AI_LABEL_MISSING
        summary = "AI-generated content disclosure validation failed"

    raise OperatingError(
        code=code,
        stage=PipelineStage.COMPLIANCE_CHECK,
        message=summary,
        retryable=False,
        details={
            "ruleset_version": report.ruleset_version,
            "violation_count": len(blocking),
            "violations": [v.model_dump(mode="json") for v in blocking],
        },
    )


__all__ = [
    "DEFAULT_CAPTION_NOTICE",
    "DEFAULT_OVERLAY_TEXT",
    "REGULATION_TITLE",
    "CourseFactChecker",
    "ForbiddenWordChecker",
    "build_ai_disclosure",
    "check_script_compliance",
    "enforce_compliance_report",
    "run_compliance_check",
    "validate_ai_disclosure",
]
