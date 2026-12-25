"""Public Pydantic v2 domain schema exports."""

from operating.core.schemas.compliance import (
    AIGeneratedDisclosure,
    ComplianceReport,
    ComplianceViolation,
)
from operating.core.schemas.feedback import RejectionReasonTag, RejectionRecord
from operating.core.schemas.meta import MetaRecord, StepExecutionMetric, validate_pinned_model_id
from operating.core.schemas.publish import PublishPackageManifest
from operating.core.schemas.qc import QCCheckItem, QCReport
from operating.core.schemas.script import CourseScript, FactClaim, SceneShot, SubtitleSegment
from operating.core.schemas.topic import ApprovedTopic, CourseFactRef, validate_approved_topic

__all__ = [
    "AIGeneratedDisclosure",
    "ApprovedTopic",
    "ComplianceReport",
    "ComplianceViolation",
    "CourseFactRef",
    "CourseScript",
    "FactClaim",
    "MetaRecord",
    "PublishPackageManifest",
    "QCCheckItem",
    "QCReport",
    "RejectionReasonTag",
    "RejectionRecord",
    "SceneShot",
    "StepExecutionMetric",
    "SubtitleSegment",
    "validate_approved_topic",
    "validate_pinned_model_id",
]
