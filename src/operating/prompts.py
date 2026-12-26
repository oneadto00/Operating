"""Parameterized Jinja2 prompt renderer and advertising-law compliance scanner."""

from __future__ import annotations

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from operating.config import PROMPTS_DIR
from operating.schemas import CourseScript, TopicInput


class PromptLibrary:
    """Loads versioned Jinja2 templates and forbidden-word compliance rules."""

    def __init__(self, prompts_dir: Path | None = None) -> None:
        self.prompts_dir = prompts_dir or PROMPTS_DIR
        self._env = Environment(
            loader=FileSystemLoader(str(self.prompts_dir)),
            undefined=StrictUndefined,
            autoescape=False,
            trim_blocks=False,
        )
        self._forbidden_words = self._load_forbidden_words()

    def _load_forbidden_words(self) -> list[str]:
        rules_file = self.prompts_dir / "forbidden_words.json"
        if not rules_file.is_file():
            return []
        payload = json.loads(rules_file.read_text(encoding="utf-8"))
        words = payload.get("forbidden_words", [])
        return [str(w).strip() for w in words if str(w).strip()]

    def render_script_prompt(self, topic: TopicInput) -> str:
        """Render the parameterized storyboard script prompt for a TopicInput."""
        template = self._env.get_template("course_script.j2")
        return template.render(
            title=topic.title,
            audience=topic.audience,
            visual_style=topic.visual_style,
            duration_seconds=topic.duration_seconds,
            scene_count=topic.scene_count,
            selling_points=topic.selling_points,
        ).strip()

    def render_visual_prompt(self, scene_visual_prompt: str, visual_style: str) -> str:
        """Render unified visual prompt ensuring consistent style across all scenes."""
        template = self._env.get_template("visual_prompt.j2")
        return template.render(
            scene_visual_prompt=scene_visual_prompt,
            visual_style=visual_style,
        ).strip()

    def scan_forbidden_words(self, script: CourseScript) -> list[str]:
        """Return distinct forbidden ad-law / platform terms found in script text."""
        combined = "\n".join(
            [
                script.title,
                script.hook,
                script.caption_summary,
                *(scene.narration for scene in script.scenes),
            ]
        )
        return sorted({word for word in self._forbidden_words if word in combined})
