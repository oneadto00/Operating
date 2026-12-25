"""Golden-file and security boundary unit tests for FFmpeg command builder."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.core.media.ffmpeg_builder import (
    AssembleSpec,
    CoverSpec,
    build_assemble_command,
    build_cover_command,
    escape_ffmpeg_filter_path,
)

GOLDEN_DIR = Path(__file__).resolve().parents[2] / "golden"
GOLDEN_ASSEMBLE_PATH = GOLDEN_DIR / "ffmpeg_assemble_cmd.json"
GOLDEN_ASSEMBLE_LOOP_PATH = GOLDEN_DIR / "ffmpeg_assemble_loop_cmd.json"
GOLDEN_COVER_PATH = GOLDEN_DIR / "ffmpeg_cover_cmd.json"


def test_build_assemble_command_with_bgm_matches_golden_file() -> None:
    spec = AssembleSpec(
        video_path="inputs/scene_concat.mp4",
        voice_audio_path="inputs/voice.wav",
        subtitle_ass_path="inputs/subtitles.ass",
        output_path="outputs/task_001/final.mp4",
        bgm_audio_path="inputs/bgm.mp3",
        bgm_volume=0.12,
        width=1080,
        height=1920,
        fps=30,
        video_crf=20,
        video_preset="medium",
        target_lufs=-16.0,
        target_true_peak=-1.5,
        target_lra=11.0,
    )
    actual = build_assemble_command(spec)
    expected = json.loads(GOLDEN_ASSEMBLE_PATH.read_text(encoding="utf-8"))
    assert actual == expected


def test_build_assemble_command_with_loop_video_matches_golden_file() -> None:
    spec = AssembleSpec(
        video_path="inputs/video_clip.mp4",
        voice_audio_path="inputs/voice.wav",
        subtitle_ass_path="inputs/subtitles.ass",
        output_path="outputs/task_003/final.mp4",
        bgm_audio_path=None,
        loop_video=True,
    )
    actual = build_assemble_command(spec)
    expected = json.loads(GOLDEN_ASSEMBLE_LOOP_PATH.read_text(encoding="utf-8"))
    assert actual == expected


def test_build_cover_command_matches_golden_file() -> None:
    spec = CoverSpec(
        video_path="outputs/task_001/final.mp4",
        output_image_path="outputs/task_001/cover.png",
        timestamp_sec=1.0,
    )
    actual = build_cover_command(spec)
    expected = json.loads(GOLDEN_COVER_PATH.read_text(encoding="utf-8"))
    assert actual == expected


def test_build_assemble_command_without_bgm_uses_single_audio_track() -> None:
    spec = AssembleSpec(
        video_path="inputs/scene_concat.mp4",
        voice_audio_path="inputs/voice.wav",
        subtitle_ass_path="inputs/subtitles.ass",
        output_path="outputs/task_002/final.mp4",
        bgm_audio_path=None,
    )
    cmd = build_assemble_command(spec)
    assert cmd.count("-i") == 2
    fc_idx = cmd.index("-filter_complex") + 1
    filter_complex = cmd[fc_idx]
    assert "amix=" not in filter_complex
    assert "loudnorm=I=-16:TP=-1.5:LRA=11[aout]" in filter_complex


def test_escape_ffmpeg_filter_path_handles_special_chars_and_windows_separators() -> None:
    escaped = escape_ffmpeg_filter_path(r"C:\work\clip's [1]:demo.ass")
    assert escaped == r"C\:/work/clip\'s \[1\]\:demo.ass"


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"video_path": "  "},
        {"voice_audio_path": ""},
        {"subtitle_ass_path": ""},
        {"output_path": ""},
        {"width": 0},
        {"height": -1920},
        {"fps": 0},
        {"bgm_volume": 0.0},
        {"bgm_volume": 1.5},
    ],
)
def test_invalid_assemble_spec_raises_e4002(bad_kwargs: dict[str, object]) -> None:
    base: dict[str, object] = {
        "video_path": "inputs/v.mp4",
        "voice_audio_path": "inputs/a.wav",
        "subtitle_ass_path": "inputs/s.ass",
        "output_path": "outputs/out.mp4",
    }
    base.update(bad_kwargs)
    with pytest.raises(OperatingError) as exc_info:
        AssembleSpec(**base)  # type: ignore[arg-type]
    assert exc_info.value.code == ErrorCode.E4002_FFMPEG_CMD_INVALID
    assert exc_info.value.stage == PipelineStage.SUBTITLE_ASSEMBLY


def test_invalid_cover_spec_raises_e4002() -> None:
    with pytest.raises(OperatingError) as exc_neg:
        CoverSpec(video_path="v.mp4", output_image_path="c.png", timestamp_sec=-0.5)
    assert exc_neg.value.code == ErrorCode.E4002_FFMPEG_CMD_INVALID

    with pytest.raises(OperatingError) as exc_empty:
        CoverSpec(video_path="", output_image_path="c.png", timestamp_sec=1.0)
    assert exc_empty.value.code == ErrorCode.E4002_FFMPEG_CMD_INVALID
