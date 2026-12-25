"""Course material factual claim verification against approved CourseFactRef records."""

from __future__ import annotations

import re

from operating.core.schemas.compliance import ComplianceViolation
from operating.core.schemas.script import CourseScript
from operating.core.schemas.topic import ApprovedTopic

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")


class CourseFactChecker:
    """Verifies script fact_claims against authoritative topic course_facts."""

    @staticmethod
    def _extract_numbers(text: str) -> set[str]:
        return set(_NUMBER_RE.findall(text))

    def check(self, topic: ApprovedTopic, script: CourseScript) -> list[ComplianceViolation]:
        """Return fact_mismatch violations for unknown fact IDs or contradicted numbers/terms."""
        facts_by_id = {fact.fact_id: fact for fact in topic.course_facts}
        violations: list[ComplianceViolation] = []

        for idx, claim in enumerate(script.fact_claims):
            ref = facts_by_id.get(claim.fact_id)
            if ref is None:
                violations.append(
                    ComplianceViolation(
                        rule_category="fact_mismatch",
                        severity="block",
                        matched_term=claim.fact_id,
                        field_path=f"fact_claims[{idx}].fact_id",
                        message=(f"Fact claim references unknown course fact ID '{claim.fact_id}'"),
                    )
                )
                continue

            ref_numbers = self._extract_numbers(ref.statement)
            for kw in ref.keywords:
                ref_numbers.update(self._extract_numbers(kw))
            claim_numbers = self._extract_numbers(claim.claim_text)

            if ref_numbers and claim_numbers:
                unexpected = sorted(claim_numbers - ref_numbers)
                if unexpected:
                    violations.append(
                        ComplianceViolation(
                            rule_category="fact_mismatch",
                            severity="block",
                            matched_term=", ".join(unexpected),
                            field_path=f"fact_claims[{idx}].claim_text",
                            message=(
                                f"Fact claim for '{claim.fact_id}' introduces numbers "
                                f"{unexpected} inconsistent with course fact {sorted(ref_numbers)}"
                            ),
                        )
                    )
                    continue

            if ref.keywords and not any(kw in claim.claim_text for kw in ref.keywords):
                violations.append(
                    ComplianceViolation(
                        rule_category="fact_mismatch",
                        severity="block",
                        matched_term=claim.fact_id,
                        field_path=f"fact_claims[{idx}].claim_text",
                        message=(
                            f"Fact claim for '{claim.fact_id}' does not align with any "
                            f"course fact keywords {ref.keywords}"
                        ),
                    )
                )

        return violations
