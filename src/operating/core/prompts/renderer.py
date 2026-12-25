"""Versioned Jinja2 prompt template loader and deterministic strict renderer."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError
from pydantic import BaseModel, ConfigDict, Field

from operating.config.errors import ErrorCode, OperatingError, PipelineStage

_TEMPLATE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SEMVER_RE = re.compile(r"^v?(\d+\.\d+\.\d+)$")


class RenderedPrompt(BaseModel):
    """Deterministic prompt rendering output with content hash for reproducibility."""

    model_config = ConfigDict(extra="forbid")

    template_name: str = Field(min_length=1)
    template_version: str = Field(min_length=1)
    content: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class PromptRenderer:
    """Loads versioned `.j2` files under `prompts/` using Jinja2 StrictUndefined."""

    def __init__(self, prompts_root: Path) -> None:
        self._prompts_root = prompts_root.resolve()
        self._env = Environment(
            loader=FileSystemLoader(str(self._prompts_root)),
            undefined=StrictUndefined,
            autoescape=False,
            keep_trailing_newline=True,
        )

    def render(
        self,
        template_name: str,
        version: str,
        context: Mapping[str, Any],
    ) -> RenderedPrompt:
        """Render `<template_name>/v<version>.j2` strictly without silent undefined fallbacks."""
        if not _TEMPLATE_NAME_RE.fullmatch(template_name):
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Invalid prompt template name: {template_name!r}",
                retryable=False,
                details={"template_name": template_name},
            )

        ver_match = _SEMVER_RE.fullmatch(version)
        if ver_match is None:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Invalid prompt template semver version: {version!r}",
                retryable=False,
                details={"template_name": template_name, "version": version},
            )
        clean_version = ver_match.group(1)

        rel_path = Path(template_name) / f"v{clean_version}.j2"
        resolved_path = (self._prompts_root / rel_path).resolve()
        if not resolved_path.is_relative_to(self._prompts_root) or not resolved_path.is_file():
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message=f"Prompt template '{template_name}' v{clean_version} was not found",
                retryable=False,
                details={
                    "template_name": template_name,
                    "template_version": clean_version,
                },
            )

        try:
            template = self._env.get_template(rel_path.as_posix())
            content = template.render(**dict(context))
        except TemplateError as exc:
            raise OperatingError(
                code=ErrorCode.E2002_SCHEMA_INVALID,
                stage=PipelineStage.SCRIPT_GEN,
                message=(f"Failed rendering template '{template_name}' v{clean_version}: {exc}"),
                retryable=False,
                details={
                    "template_name": template_name,
                    "template_version": clean_version,
                },
            ) from exc

        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return RenderedPrompt(
            template_name=template_name,
            template_version=clean_version,
            content=content,
            sha256=digest,
        )
