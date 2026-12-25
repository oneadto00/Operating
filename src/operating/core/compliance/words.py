"""Advertising Law superlative and platform forbidden vocabulary scanner."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.schemas.compliance import ComplianceViolation
from operating.core.schemas.script import CourseScript

_RuleCategory = Literal["ad_law_superlative", "platform_forbidden"]


class ForbiddenWordChecker:
    """Deterministic offline forbidden-word scanner backed by versioned JSON rulesets."""

    def __init__(self, ruleset_path: Path) -> None:
        if not ruleset_path.is_file():
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.COMPLIANCE_CHECK,
                message=f"Compliance ruleset file not found: {ruleset_path}",
                retryable=False,
                details={"ruleset_path": str(ruleset_path)},
            )

        raw = json.loads(ruleset_path.read_text(encoding="utf-8"))
        self.version: str = str(raw["version"])

        terms: list[tuple[str, _RuleCategory]] = []
        for term in raw.get("ad_law_superlatives", []):
            if isinstance(term, str) and term.strip():
                terms.append((term, "ad_law_superlative"))
        for term in raw.get("platform_forbidden", []):
            if isinstance(term, str) and term.strip():
                terms.append((term, "platform_forbidden"))

        # Sort longest-first so composite phrases match cleanly without duplicate sub-hits.
        self._terms: list[tuple[str, _RuleCategory]] = sorted(
            terms,
            key=lambda item: len(item[0]),
            reverse=True,
        )
        self._allowlist_patterns: list[re.Pattern[str]] = [
            re.compile(pattern) for pattern in raw.get("allowlist_patterns", [])
        ]

    def _allowlist_spans(self, text: str) -> list[tuple[int, int]]:
        spans: list[tuple[int, int]] = []
        for pattern in self._allowlist_patterns:
            for match in pattern.finditer(text):
                spans.append((match.start(), match.end()))
        return spans

    @staticmethod
    def _overlaps(span: tuple[int, int], occupied: list[tuple[int, int]]) -> bool:
        start, end = span
        return any(not (end <= o_start or start >= o_end) for o_start, o_end in occupied)

    def scan_text(self, text: str, *, field_path: str) -> list[ComplianceViolation]:
        """Scan a single text field without mutating it and return all violations."""
        exempt_spans = self._allowlist_spans(text)
        matched_spans: list[tuple[int, int]] = []
        violations: list[ComplianceViolation] = []

        for term, category in self._terms:
            for match in re.finditer(re.escape(term), text, flags=re.IGNORECASE):
                span = (match.start(), match.end())
                if self._overlaps(span, exempt_spans) or self._overlaps(span, matched_spans):
                    continue
                matched_spans.append(span)
                violations.append(
                    ComplianceViolation(
                        rule_category=category,
                        severity="block",
                        matched_term=term,
                        field_path=field_path,
                        message=(
                            f"Forbidden term '{term}' ({category}) found at "
                            f"{field_path}[{span[0]}:{span[1]}]"
                        ),
                    )
                )
        return violations

    def scan_script(self, script: CourseScript) -> list[ComplianceViolation]:
        """Scan title, hook, all scenes, and caption summary of a CourseScript."""
        violations: list[ComplianceViolation] = []
        violations.extend(self.scan_text(script.title, field_path="title"))
        violations.extend(self.scan_text(script.hook, field_path="hook"))
        for idx, scene in enumerate(script.scenes):
            violations.extend(
                self.scan_text(scene.narration, field_path=f"scenes[{idx}].narration")
            )
            violations.extend(
                self.scan_text(scene.visual_prompt, field_path=f"scenes[{idx}].visual_prompt")
            )
        violations.extend(self.scan_text(script.caption_summary, field_path="caption_summary"))
        return violations
