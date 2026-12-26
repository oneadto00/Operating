"""Zero-API-key offline demo generators for realistic Chinese scripts and 9:16 storyboard cards."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw

from operating.media import load_cjk_font, wrap_text_lines
from operating.schemas import CourseScript, SceneItem, TopicInput

_PALETTES = (
    ((16, 24, 52), (56, 40, 128), (56, 189, 248)),
    ((15, 36, 54), (16, 98, 118), (45, 212, 191)),
    ((38, 20, 62), (112, 36, 110), (244, 114, 182)),
    ((24, 30, 56), (52, 72, 146), (129, 140, 248)),
    ((22, 38, 42), (38, 96, 86), (74, 222, 128)),
)


def build_offline_script(topic: TopicInput) -> CourseScript:
    """Build a realistic multi-scene Chinese course script for zero-key offline demo mode."""
    points = topic.selling_points or [
        "告别手动重复操作，把流程拆成可复用的标准化步骤",
        "使用参数化提示词模板，换选题也能稳定保持统一风格",
        "自动串联配音、字幕与质检，单条耗时与成本完全透明",
    ]
    per_scene = round(max(4.0, topic.duration_seconds / topic.scene_count), 1)
    hook_text = f"别再一条条手动剪视频了！今天带你用清晰工作流搞定《{topic.title}》。"

    scenes: list[SceneItem] = [
        SceneItem(
            scene_index=1,
            narration=hook_text,
            visual_prompt=f"极简科技工作室特写，大屏展示《{topic.title}》创意灵感卡片，光影层次丰富",
            estimated_duration_sec=per_scene,
        )
    ]

    for idx in range(2, topic.scene_count):
        point = points[(idx - 2) % len(points)]
        scenes.append(
            SceneItem(
                scene_index=idx,
                narration=f"第{idx - 1}步关键技巧：{point}，照着做就能快速上手。",
                visual_prompt=f"可视化流程图与现代UI界面展示：{point}，清晰聚焦主体",
                estimated_duration_sec=per_scene,
            )
        )

    scenes.append(
        SceneItem(
            scene_index=topic.scene_count,
            narration=f"总结一下，{topic.audience}只要跑通这套模板化流程，就能持续稳定产出高质量短视频。",
            visual_prompt="干净高级的课程成果展示画面，多张精美短视频卡片整齐排列，温暖高光收尾",
            estimated_duration_sec=per_scene,
        )
    )

    return CourseScript(
        title=topic.title[:40],
        hook=hook_text,
        caption_summary=(
            f"{topic.title}｜一套可复现的 AI 内容生产工作流演示 #AI课程 #自动化工作流 #短视频运营"
        ),
        scenes=scenes,
    )


def render_offline_scene_image(
    scene_index: int,
    total_scenes: int,
    title: str,
    visual_prompt: str,
    width: int = 1080,
    height: int = 1920,
) -> bytes:
    """Render a sleek 9:16 storyboard slide PNG locally for offline demo mode."""
    c_top, c_bot, accent = _PALETTES[(scene_index - 1) % len(_PALETTES)]

    img = Image.new("RGB", (width, height), c_top)
    draw = ImageDraw.Draw(img, "RGBA")

    # Vertical smooth gradient
    for y in range(height):
        t = y / max(1, height - 1)
        r = int(c_top[0] * (1 - t) + c_bot[0] * t)
        g = int(c_top[1] * (1 - t) + c_bot[1] * t)
        b = int(c_top[2] * (1 - t) + c_bot[2] * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b))

    # Decorative glowing geometric circles
    cx = int(width * (0.25 + 0.15 * (scene_index % 3)))
    cy = int(height * 0.30)
    draw.ellipse((cx - 340, cy - 340, cx + 340, cy + 340), fill=(*accent, 38))
    draw.ellipse((cx - 210, cy - 210, cx + 210, cy + 210), fill=(*accent, 60))
    draw.ellipse(
        (width - 260, int(height * 0.56), width + 180, int(height * 0.56) + 440),
        fill=(255, 255, 255, 22),
    )

    # Frosted center storyboard card
    card_margin = 84
    card_top = 340
    card_bottom = 1280
    draw.rounded_rectangle(
        (card_margin, card_top, width - card_margin, card_bottom),
        radius=44,
        fill=(10, 15, 30, 148),
        outline=(*accent, 170),
        width=4,
    )

    badge_font = load_cjk_font(38)
    title_font = load_cjk_font(62)
    body_font = load_cjk_font(42)
    hint_font = load_cjk_font(30)

    # Scene pill badge
    pill_text = f"SCENE {scene_index:02d} / {total_scenes:02d}"
    draw.rounded_rectangle(
        (card_margin + 56, card_top + 60, card_margin + 410, card_top + 132),
        radius=28,
        fill=(*accent, 220),
    )
    draw.text((card_margin + 88, card_top + 76), pill_text, font=badge_font, fill=(10, 14, 26))

    # Wrapped course title
    y_cursor = card_top + 190
    for line in wrap_text_lines(title, 13)[:3]:
        draw.text((card_margin + 56, y_cursor), line, font=title_font, fill=(255, 255, 255))
        y_cursor += 86

    # Divider line
    y_cursor += 26
    draw.rectangle(
        (card_margin + 56, y_cursor, card_margin + 220, y_cursor + 8),
        fill=(*accent, 255),
    )
    y_cursor += 48

    # Wrapped scene prompt preview
    for line in wrap_text_lines(visual_prompt, 18)[:6]:
        draw.text((card_margin + 56, y_cursor), line, font=body_font, fill=(220, 232, 248))
        y_cursor += 64

    draw.text(
        (card_margin + 56, card_bottom - 90),
        "OFFLINE PREVIEW · 填入 API Key 后自动替换为 AI 分镜图",
        font=hint_font,
        fill=(165, 185, 215),
    )

    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
