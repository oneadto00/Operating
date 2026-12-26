"""Zero-API-key Chinese TTS engine (Edge-TTS neural voice + macOS say / offline fallbacks)."""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from pathlib import Path

from operating.config import get_logger
from operating.schemas import SubtitleCue

logger = get_logger(__name__)

_SPLIT_RE = re.compile(r"([，。！？；：、,!?;])")


def split_narration_to_phrases(text: str, max_chars: int = 16) -> list[str]:
    """Split a scene's Chinese narration into clean, readable subtitle chunks."""
    clean = " ".join(text.strip().split())
    if not clean:
        return ["..."]

    tokens = _SPLIT_RE.split(clean)
    clauses: list[str] = []
    idx = 0
    while idx < len(tokens):
        part = tokens[idx].strip()
        punct = tokens[idx + 1] if idx + 1 < len(tokens) else ""
        merged = (part + punct).strip()
        if merged:
            clauses.append(merged)
        idx += 2

    chunks: list[str] = []
    buf = ""
    for clause in clauses:
        if len(clause) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            for start in range(0, len(clause), max_chars):
                chunks.append(clause[start : start + max_chars])
        elif not buf:
            buf = clause
        elif len(buf) + len(clause) <= max_chars:
            buf += clause
        else:
            chunks.append(buf)
            buf = clause
    if buf:
        chunks.append(buf)
    return chunks or [clean]


def build_cues_for_scene(
    text: str,
    *,
    start_offset_sec: float,
    spoken_duration_sec: float,
    start_index: int,
) -> list[SubtitleCue]:
    """Allocate scene spoken duration proportionally across readable subtitle phrases."""
    phrases = split_narration_to_phrases(text)
    weights = [max(1, len(p)) for p in phrases]
    total_weight = sum(weights)
    cursor = start_offset_sec
    cues: list[SubtitleCue] = []
    for i, (phrase, weight) in enumerate(zip(phrases, weights, strict=True)):
        seg_dur = max(0.35, spoken_duration_sec * (weight / total_weight))
        end_sec = (
            start_offset_sec + spoken_duration_sec
            if i == len(phrases) - 1
            else min(start_offset_sec + spoken_duration_sec, cursor + seg_dur)
        )
        if end_sec <= cursor:
            end_sec = cursor + 0.25
        cues.append(
            SubtitleCue(
                index=start_index + i,
                start_sec=round(cursor, 3),
                end_sec=round(end_sec, 3),
                text=phrase,
            )
        )
        cursor = end_sec
    return cues


def probe_audio_duration(audio_path: Path) -> float:
    """Measure exact audio duration in seconds via ffprobe."""
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        try:
            dur = float(proc.stdout.strip())
            if dur > 0.1:
                return dur
        except ValueError:
            pass
    return 4.0


def _normalize_to_wav(src_path: Path, dst_wav: Path, *, pad_sec: float = 0.25) -> float:
    """Convert any audio clip to 44.1kHz stereo WAV with a natural breathing pause tail."""
    spoken_dur = probe_audio_duration(src_path)
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src_path),
            "-af",
            f"apad=pad_dur={pad_sec:.2f}",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(dst_wav),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg 音频标准化失败：{proc.stderr[:240]}")
    return spoken_dur


async def _synthesize_edge_tts_async(text: str, voice: str, out_mp3: Path) -> None:
    import edge_tts

    communicator = edge_tts.Communicate(text=text, voice=voice, rate="+4%")
    await communicator.save(str(out_mp3))


def _run_edge_tts(text: str, voice: str, out_mp3: Path) -> None:
    """Invoke Edge-TTS safely whether or not an asyncio loop is active in another thread."""
    asyncio.run(_synthesize_edge_tts_async(text, voice, out_mp3))


def _run_macos_say(text: str, out_aiff: Path) -> bool:
    """Use macOS native Chinese voice (Tingting) as offline fallback."""
    say_bin = shutil.which("say")
    if not say_bin:
        return False
    proc = subprocess.run(
        [say_bin, "-v", "Tingting", "-r", "205", "-o", str(out_aiff), text],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and out_aiff.is_file() and out_aiff.stat().st_size > 0


def _run_offline_tone(duration_sec: float, out_wav: Path) -> None:
    """Generate a gentle warm chord audio bed when running fully offline without system TTS."""
    dur = max(2.0, min(12.0, duration_sec))
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=220:sample_rate=44100:duration={dur:.2f}",
            "-af",
            "volume=0.06,afade=t=in:st=0:d=0.3",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg 生成离线演示音轨失败：{proc.stderr[:240]}")


def synthesize_scene_audio(
    text: str,
    out_wav: Path,
    *,
    engine: str = "edge",
    voice: str = "zh-CN-XiaoxiaoNeural",
    estimated_duration_sec: float = 5.0,
    pause_after_sec: float = 0.25,
) -> tuple[float, float, str]:
    """Synthesize narration for one scene into normalized WAV.

    Returns (spoken_duration_sec, total_wav_duration_sec, actual_engine_used).
    """
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    raw_mp3 = out_wav.with_suffix(".raw.mp3")
    raw_aiff = out_wav.with_suffix(".raw.aiff")
    raw_tone = out_wav.with_suffix(".raw.wav")

    actual_engine = engine
    src_file: Path | None = None

    if engine == "edge":
        try:
            _run_edge_tts(text, voice, raw_mp3)
            if raw_mp3.is_file() and raw_mp3.stat().st_size > 256:
                src_file = raw_mp3
        except Exception as exc:
            logger.warning("Edge-TTS failed (%s), falling back to local TTS", exc)

    if src_file is None and engine in {"edge", "macos"} and _run_macos_say(text, raw_aiff):
        src_file = raw_aiff
        actual_engine = "macos_say(Tingting)"

    if src_file is None:
        # Estimate natural Chinese speaking pace (~4.8 chars/sec) for offline demo bed.
        fallback_dur = max(2.5, min(estimated_duration_sec, max(3.0, len(text) / 4.8)))
        _run_offline_tone(fallback_dur, raw_tone)
        src_file = raw_tone
        actual_engine = "offline_synth"

    spoken_dur = _normalize_to_wav(src_file, out_wav, pad_sec=pause_after_sec)
    total_dur = probe_audio_duration(out_wav)

    for tmp in (raw_mp3, raw_aiff, raw_tone):
        if tmp.exists():
            tmp.unlink(missing_ok=True)

    return spoken_dur, total_dur, actual_engine
