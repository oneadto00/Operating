"""Publish package completeness, AI disclosure, QC verdict, and secret-safety validator."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import assert_no_exposed_secret
from operating.core.compliance import REGULATION_TITLE, validate_ai_disclosure
from operating.core.schemas import MetaRecord, PublishPackageManifest

REQUIRED_PACKAGE_FILES: tuple[str, ...] = (
    "video.mp4",
    "cover.png",
    "subtitles.ass",
    "copy.txt",
    "meta.json",
)


def validate_publish_package(package_dir: Path) -> PublishPackageManifest:
    """Validate all files, AI disclosure notices, QC pass status, and zero secrets in package."""
    stage = PipelineStage.PUBLISH_PACKAGE
    if not package_dir.is_dir():
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=stage,
            message=f"Publish package directory does not exist: {package_dir}",
            retryable=False,
            details={"package_dir": str(package_dir)},
        )

    for filename in REQUIRED_PACKAGE_FILES:
        file_path = package_dir / filename
        if not file_path.is_file() or file_path.stat().st_size == 0:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=stage,
                message=f"Publish package missing or empty required file '{filename}'",
                retryable=False,
                details={"missing_file": filename},
            )

    ass_text = (package_dir / "subtitles.ass").read_text(encoding="utf-8")
    if "Style: AIDisclosure" not in ass_text or "AIDisclosure" not in ass_text:
        raise OperatingError(
            code=ErrorCode.E2005_AI_LABEL_MISSING,
            stage=stage,
            message="subtitles.ass is missing mandatory 'Style: AIDisclosure' overlay",
            retryable=False,
            details={"file": "subtitles.ass"},
        )

    copy_text = (package_dir / "copy.txt").read_text(encoding="utf-8")
    if REGULATION_TITLE not in copy_text and "人工智能生成合成内容标识办法" not in copy_text:
        raise OperatingError(
            code=ErrorCode.E2005_AI_LABEL_MISSING,
            stage=stage,
            message="copy.txt is missing mandatory AI content disclosure regulation reference",
            retryable=False,
            details={"file": "copy.txt"},
        )

    raw_meta = (package_dir / "meta.json").read_text(encoding="utf-8")
    assert_no_exposed_secret(raw_meta)

    try:
        parsed_meta_dict = json.loads(raw_meta)
    except json.JSONDecodeError as exc:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=stage,
            message=f"meta.json is not valid JSON: {exc}",
            retryable=False,
        ) from exc

    assert_no_exposed_secret(parsed_meta_dict)

    try:
        meta = MetaRecord.model_validate(parsed_meta_dict)
    except ValidationError as exc:
        raise OperatingError(
            code=ErrorCode.E2002_SCHEMA_INVALID,
            stage=stage,
            message=f"meta.json failed MetaRecord schema validation: {exc}",
            retryable=False,
        ) from exc

    disclosure = validate_ai_disclosure(meta.ai_disclosure)

    if not meta.compliance_result.passed:
        raise OperatingError(
            code=ErrorCode.E2003_FORBIDDEN_WORD,
            stage=stage,
            message="Publish package meta.json indicates compliance check did not pass",
            retryable=False,
        )

    if meta.qc_result is None or not meta.qc_result.passed:
        first_qc_err = (
            next((c.error_code for c in meta.qc_result.checks if c.error_code), None)
            if meta.qc_result is not None
            else None
        )
        raise OperatingError(
            code=first_qc_err or ErrorCode.E5001_QC_DURATION_FAIL,
            stage=stage,
            message="Publish package meta.json indicates 4D QC did not pass",
            retryable=False,
        )

    return PublishPackageManifest(
        task_id=meta.task_id,
        topic_id=meta.topic_id,
        video_file="video.mp4",
        cover_file="cover.png",
        subtitle_file="subtitles.ass",
        copy_file="copy.txt",
        meta_file="meta.json",
        disclosure=disclosure,
    )
