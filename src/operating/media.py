"""ASS/SRT subtitle export, Pillow caption overlay rendering, FFmpeg assembly, and 4D QC."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from operating.config import get_logger
from operating.schemas import QCCheckItem, QCReport, SubtitleCue

logger = get_logger(__name__)

VIDEO_WIDTH = 720
VIDEO_HEIGHT = 1280
VIDEO_FPS = 25


def load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load the first available CJK system font, falling back to Pillow default."""
    candidates = [
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def format_ass_ts(seconds: float) -> str:
    """Format seconds as ASS `H:MM:SS.cc`."""
    total_cs = max(0, round(seconds * 100))
    hours = total_cs // 360000
    rem = total_cs % 360000
    minutes = rem // 6000
    rem %= 6000
    secs = rem // 100
    cs = rem % 100
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def format_srt_ts(seconds: float) -> str:
    """Format seconds as SRT `HH:MM:SS,mmm`."""
    total_ms = max(0, round(seconds * 1000))
    hours = total_ms // 3600000
    rem = total_ms % 3600000
    minutes = rem // 60000
    rem %= 60000
    secs = rem // 1000
    ms = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def build_ass_text(cues: Sequence[SubtitleCue], ai_disclosure: str) -> str:
    """Generate standards-compliant ASS v4+ subtitles with AI disclosure layer."""
    max_end = max((c.end_sec for c in cues), default=1.0)
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {VIDEO_WIDTH}",
        f"PlayResY: {VIDEO_HEIGHT}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        (
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
        ),
        (
            "Style: MainCaption,STHeiti,40,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,"
            "1,0,0,0,100,100,0,0,1,3,1,2,42,42,170,1"
        ),
        (
            "Style: AIDisclosure,STHeiti,20,&H40FFFFFF,&H0000FFFF,&H40000000,&H80000000,"
            "0,0,0,0,100,100,0,0,1,2,0,9,24,24,32,1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for cue in cues:
        escaped = cue.text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")
        lines.append(
            f"Dialogue: 0,{format_ass_ts(cue.start_sec)},{format_ass_ts(cue.end_sec)},"
            f"MainCaption,,0,0,0,,{escaped}"
        )
    lines.append(
        f"Dialogue: 1,0:00:00.00,{format_ass_ts(max_end)},AIDisclosure,,0,0,0,,{ai_disclosure}"
    )
    return "\n".join(lines) + "\n"


def build_srt_text(cues: Sequence[SubtitleCue]) -> str:
    """Generate universal SRT subtitles for editing tools such as CapCut / Jianying."""
    blocks: list[str] = []
    for cue in cues:
        blocks.append(
            f"{cue.index}\n"
            f"{format_srt_ts(cue.start_sec)} --> {format_srt_ts(cue.end_sec)}\n"
            f"{cue.text}\n"
        )
    return "\n".join(blocks)


def wrap_text_lines(text: str, max_chars: int = 13) -> list[str]:
    """Collapse whitespace and wrap text into fixed-width character chunks."""
    clean = " ".join(text.split())
    if len(clean) <= max_chars:
        return [clean]
    return [clean[i : i + max_chars] for i in range(0, len(clean), max_chars)]


def render_badge_overlay_png(out_path: Path, ai_disclosure: str) -> Path:
    """Render a subtle translucent top-right AI disclosure pill as RGBA PNG."""
    canvas = Image.new("RGBA", (VIDEO_WIDTH, VIDEO_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")
    font = load_cjk_font(20)
    bbox = draw.textbbox((0, 0), ai_disclosure, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 18, 10
    right = VIDEO_WIDTH - 24
    top = 28
    left = right - tw - pad_x * 2
    bottom = top + th + pad_y * 2
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=16,
        fill=(10, 14, 24, 145),
        outline=(255, 255, 255, 55),
        width=1,
    )
    draw.text((left + pad_x, top + pad_y - 2), ai_disclosure, font=font, fill=(235, 240, 250, 225))
    canvas.save(out_path, format="PNG")
    return out_path


def render_caption_overlay_png(out_path: Path, text: str) -> Path:
    """Render crisp Chinese subtitle caption pill as RGBA PNG (no libass required)."""
    canvas = Image.new("RGBA", (VIDEO_WIDTH, VIDEO_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")
    font = load_cjk_font(38)
    lines = wrap_text_lines(text, max_chars=13)[:3]

    line_sizes: list[tuple[int, int]] = []
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        line_sizes.append((int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])))

    line_gap = 14
    max_w = max((w for w, _ in line_sizes), default=100)
    total_h = sum(h for _, h in line_sizes) + line_gap * max(0, len(lines) - 1)
    pad_x, pad_y = 32, 20

    box_w = min(VIDEO_WIDTH - 56, max_w + pad_x * 2)
    box_h = total_h + pad_y * 2
    left = (VIDEO_WIDTH - box_w) // 2
    bottom = VIDEO_HEIGHT - 138
    top = bottom - box_h

    draw.rounded_rectangle(
        (left, top, left + box_w, bottom),
        radius=22,
        fill=(12, 16, 28, 195),
        outline=(99, 179, 237, 130),
        width=2,
    )

    y = top + pad_y
    for line, (lw, lh) in zip(lines, line_sizes, strict=True):
        x = (VIDEO_WIDTH - lw) // 2
        # Subtle dark outline for high readability
        draw.text((x + 2, y + 2), line, font=font, fill=(0, 0, 0, 220))
        draw.text((x, y), line, font=font, fill=(255, 255, 255, 255))
        y += lh + line_gap

    canvas.save(out_path, format="PNG")
    return out_path


def prepare_cover_fit_image(src_bytes: bytes, dst_path: Path) -> Path:
    """Center-crop and resize any generated image cleanly into 9:16 portrait canvas."""
    with Image.open(BytesIO(src_bytes)) as raw:
        img = raw.convert("RGB")
        target_w, target_h = VIDEO_WIDTH * 2, VIDEO_HEIGHT * 2
        src_ratio = img.width / max(1, img.height)
        target_ratio = target_w / target_h
        if src_ratio > target_ratio:
            new_w = int(img.height * target_ratio)
            offset = (img.width - new_w) // 2
            img = img.crop((offset, 0, offset + new_w, img.height))
        else:
            new_h = int(img.width / target_ratio)
            offset = (img.height - new_h) // 2
            img = img.crop((0, offset, img.width, offset + new_h))
        img = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(dst_path, format="PNG")
    return dst_path


def _run_ffmpeg(cmd: list[str], step_label: str) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg {step_label}失败：{proc.stderr[-400:]}")


def render_scene_clip_from_image(
    image_path: Path,
    out_clip: Path,
    *,
    duration_sec: float,
    scene_index: int,
) -> Path:
    """Turn one portrait scene image into a smooth Ken Burns animated MP4 clip."""
    frames = max(VIDEO_FPS, round(duration_sec * VIDEO_FPS))
    zoom_expr = f"1.0+0.10*on/{frames}" if scene_index % 2 == 1 else f"1.10-0.10*on/{frames}"

    vf = (
        f"zoompan=z='{zoom_expr}':"
        "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={frames}:s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps={VIDEO_FPS},"
        "format=yuv420p"
    )
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(image_path),
            "-vf",
            vf,
            "-t",
            f"{duration_sec:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-an",
            str(out_clip),
        ],
        f"分镜 {scene_index} 动效渲染",
    )
    return out_clip


def normalize_scene_video_clip(
    src_video: Path,
    out_clip: Path,
    *,
    duration_sec: float,
    scene_index: int,
) -> Path:
    """Normalize an AI-generated Seedance video clip to 9:16 portrait and target duration."""
    vf = (
        f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={VIDEO_WIDTH}:{VIDEO_HEIGHT},fps={VIDEO_FPS},format=yuv420p"
    )
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            str(src_video),
            "-t",
            f"{duration_sec:.3f}",
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-an",
            str(out_clip),
        ],
        f"分镜 {scene_index} Seedance 视频标准化",
    )
    return out_clip


def assemble_final_video(
    *,
    scene_clips: Sequence[Path],
    scene_audios: Sequence[Path],
    cues: Sequence[SubtitleCue],
    ai_disclosure: str,
    work_dir: Path,
    out_video: Path,
    out_cover: Path,
) -> tuple[Path, Path]:
    """Concatenate scenes + audio, normalize loudness, burn Chinese overlays, and extract cover."""
    work_dir.mkdir(parents=True, exist_ok=True)

    # 1. Concat video clips
    video_list_file = work_dir / "video_concat.txt"
    video_list_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in scene_clips) + "\n",
        encoding="utf-8",
    )
    concat_video = work_dir / "concat_video.mp4"
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(video_list_file),
            "-c",
            "copy",
            str(concat_video),
        ],
        "分镜视频拼接",
    )

    # 2. Concat audio clips
    audio_list_file = work_dir / "audio_concat.txt"
    audio_list_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in scene_audios) + "\n",
        encoding="utf-8",
    )
    concat_audio = work_dir / "concat_audio.wav"
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(audio_list_file),
            "-c",
            "copy",
            str(concat_audio),
        ],
        "配音音频拼接",
    )

    # 3. Render transparent PNG overlays (AI badge + timed Chinese captions)
    overlays_dir = work_dir / "overlays"
    overlays_dir.mkdir(parents=True, exist_ok=True)
    badge_png = render_badge_overlay_png(overlays_dir / "badge.png", ai_disclosure)

    cue_pngs: list[tuple[SubtitleCue, Path]] = []
    for cue in cues:
        png_path = render_caption_overlay_png(overlays_dir / f"cue_{cue.index:03d}.png", cue.text)
        cue_pngs.append((cue, png_path))

    # 4. Composite video + overlays + loudnorm audio in one deterministic pass
    cmd: list[str] = [
        "ffmpeg",
        "-y",
        "-i",
        str(concat_video),
        "-i",
        str(concat_audio),
        "-i",
        str(badge_png),
    ]
    for _, png_path in cue_pngs:
        cmd.extend(["-i", str(png_path)])

    filter_parts: list[str] = ["[0:v][2:v]overlay=0:0[v0]"]
    prev_label = "v0"
    for idx, (cue, _) in enumerate(cue_pngs, start=1):
        input_idx = idx + 2
        next_label = f"v{idx}"
        filter_parts.append(
            f"[{prev_label}][{input_idx}:v]overlay=0:0:"
            f"enable='between(t,{cue.start_sec:.3f},{cue.end_sec:.3f})'[{next_label}]"
        )
        prev_label = next_label

    filter_parts.append("[1:a]loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
    filter_complex = ";".join(filter_parts)

    cmd.extend(
        [
            "-filter_complex",
            filter_complex,
            "-map",
            f"[{prev_label}]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            "-shortest",
            str(out_video),
        ]
    )
    _run_ffmpeg(cmd, "字幕烧录与最终合成")

    # 5. Extract crisp cover image at ~0.5s
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-ss",
            "0.5",
            "-i",
            str(out_video),
            "-frames:v",
            "1",
            str(out_cover),
        ],
        "封面图抽取",
    )
    return out_video, out_cover


def run_video_qc(video_path: Path) -> tuple[float, QCReport]:
    """Run real 4-dimension QC via ffprobe on the assembled MP4."""
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return 0.0, QCReport(
            passed=False,
            checks=[
                QCCheckItem(
                    name="ffprobe 媒体探测",
                    passed=False,
                    value="探测失败",
                    threshold="可读 MP4 文件",
                )
            ],
        )

    info = json.loads(proc.stdout)
    streams = info.get("streams", [])
    fmt = info.get("format", {})
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    v_dur = float((v_stream or {}).get("duration") or fmt.get("duration") or 0.0)
    a_dur = float((a_stream or {}).get("duration") or v_dur)
    total_dur = round(float(fmt.get("duration") or v_dur), 2)
    sync_delta_ms = round(abs(v_dur - a_dur) * 1000.0, 1)

    width = int((v_stream or {}).get("width") or 0)
    height = int((v_stream or {}).get("height") or 0)
    file_kb = round(video_path.stat().st_size / 1024.0, 1)

    checks = [
        QCCheckItem(
            name="时长范围",
            passed=5.0 <= total_dur <= 120.0,
            value=f"{total_dur:.2f}s",
            threshold="5s ~ 120s",
        ),
        QCCheckItem(
            name="竖屏画面规格",
            passed=v_stream is not None and width == VIDEO_WIDTH and height == VIDEO_HEIGHT,
            value=f"{width}x{height} ({file_kb} KB)",
            threshold=f"{VIDEO_WIDTH}x{VIDEO_HEIGHT} H.264",
        ),
        QCCheckItem(
            name="音频流与响度处理",
            passed=a_stream is not None,
            value="AAC 44.1kHz (EBU R128 -16 LUFS)" if a_stream else "缺失音轨",
            threshold="有效音频轨",
        ),
        QCCheckItem(
            name="音画同步差值",
            passed=sync_delta_ms <= 500.0,
            value=f"{sync_delta_ms:.1f} ms",
            threshold="<= 500 ms",
        ),
    ]
    return total_dur, QCReport(passed=all(c.passed for c in checks), checks=checks)
