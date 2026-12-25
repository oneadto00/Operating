"""Publish package manifest schema."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from operating.core.schemas.compliance import AIGeneratedDisclosure


class PublishPackageManifest(BaseModel):
    """Contract describing all required files in a manual-publish output package."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1)
    topic_id: str = Field(min_length=1)
    video_file: str = Field(min_length=1)
    cover_file: str = Field(min_length=1)
    subtitle_file: str = Field(min_length=1)
    copy_file: str = Field(min_length=1)
    meta_file: str = Field(min_length=1)
    disclosure: AIGeneratedDisclosure
