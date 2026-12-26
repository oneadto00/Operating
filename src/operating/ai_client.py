"""Unified HTTP client for LLM scripts, AI images (Seedream/OpenAI/SiliconFlow), and Seedance."""

from __future__ import annotations

import base64
import json
import re
import time
from collections.abc import Callable
from io import BytesIO
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont

from operating.config import (
    MODEL_PRICE_ESTIMATE_CNY,
    PROVIDER_PRESETS,
    get_logger,
    redact_secrets,
)
from operating.schemas import CourseScript, RuntimeAPIConfig, SceneItem, TopicInput

logger = get_logger(__name__)


class AIClientError(RuntimeError):
    """User-friendly error with redacted secrets and clear recovery hint."""


def _find_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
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


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON from an LLM response, gracefully stripping markdown fences."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    else:
        first_brace = cleaned.find("{")
        last_brace = cleaned.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            cleaned = cleaned[first_brace : last_brace + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("LLM output root must be a JSON object")
    return parsed


def _estimate_llm_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    prices = MODEL_PRICE_ESTIMATE_CNY["llm_per_1k_tokens"]
    unit = prices.get(model, prices["default"])
    return round(((prompt_tokens + completion_tokens) / 1000.0) * unit, 5)


def _estimate_image_cost(model: str) -> float:
    prices = MODEL_PRICE_ESTIMATE_CNY["image_per_item"]
    return round(prices.get(model, prices["default"]), 5)


def _estimate_video_cost(model: str, duration_sec: float) -> float:
    prices = MODEL_PRICE_ESTIMATE_CNY["video_per_sec"]
    return round(prices.get(model, prices["default"]) * duration_sec, 5)


def build_offline_script(topic: TopicInput) -> CourseScript:
    """Build a realistic multi-scene Chinese course script for zero-key offline demo mode."""
    points = topic.selling_points or [
        "告别手动重复操作，把流程拆成可复用的标准化步骤",
        "使用参数化提示词模板，换选题也能稳定保持统一风格",
        "自动串联配音、字幕与质检，单条耗时与成本完全透明",
    ]
    per_scene = round(max(4.0, topic.duration_seconds / topic.scene_count), 1)
    scenes: list[SceneItem] = []

    hook_text = f"别再一条条手动剪视频了！今天带你用清晰工作流搞定《{topic.title}》。"
    scenes.append(
        SceneItem(
            scene_index=1,
            narration=hook_text,
            visual_prompt=f"极简科技工作室特写，大屏展示《{topic.title}》创意灵感卡片，光影层次丰富",
            estimated_duration_sec=per_scene,
        )
    )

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
    palettes = [
        ((16, 24, 52), (56, 40, 128), (56, 189, 248)),
        ((15, 36, 54), (16, 98, 118), (45, 212, 191)),
        ((38, 20, 62), (112, 36, 110), (244, 114, 182)),
        ((24, 30, 56), (52, 72, 146), (129, 140, 248)),
        ((22, 38, 42), (38, 96, 86), (74, 222, 128)),
    ]
    c_top, c_bot, accent = palettes[(scene_index - 1) % len(palettes)]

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

    badge_font = _find_cjk_font(38)
    title_font = _find_cjk_font(62)
    body_font = _find_cjk_font(42)
    hint_font = _find_cjk_font(30)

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
    for line in _wrap_chars(title, 13)[:3]:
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
    for line in _wrap_chars(visual_prompt, 18)[:6]:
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


def _wrap_chars(text: str, width: int) -> list[str]:
    clean = " ".join(text.split())
    return [clean[i : i + width] for i in range(0, len(clean), width)] or [""]


class UnifiedAIClient:
    """Unified client supporting Volcengine Ark, SiliconFlow, and OpenAI-compatible APIs."""

    def __init__(
        self,
        config: RuntimeAPIConfig,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_sec: float = 90.0,
        poll_interval_sec: float = 3.0,
        max_poll_attempts: int = 80,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config
        self._secrets = [config.api_key] if config.api_key else []
        self._poll_interval_sec = poll_interval_sec
        self._max_poll_attempts = max_poll_attempts
        self._sleep = sleep_fn or time.sleep
        headers = {"Content-Type": "application/json"}
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"
        self._http = httpx.Client(
            base_url=config.base_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_sec, connect=15.0),
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> UnifiedAIClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _safe_error(self, message: str) -> AIClientError:
        return AIClientError(redact_secrets(message, self._secrets))

    def _require_key(self) -> None:
        if not self.config.api_key.strip():
            preset = PROVIDER_PRESETS[self.config.provider]
            raise self._safe_error(
                f"未填写 {preset['label']} 的 API Key。"
                "请在左侧填入 API Key，或勾选「离线体验模式」直接试跑。"
            )

    def _format_http_error(self, response: httpx.Response, action: str) -> AIClientError:
        status = response.status_code
        snippet = redact_secrets(response.text[:320], self._secrets)
        hint = ""
        if status == 401:
            hint = "（API Key 无效或未填对，请检查是否有多余空格）"
        elif status == 404:
            if self.config.provider == "ark":
                hint = (
                    "（模型 ID 未找到或未开通：请确认在火山方舟「开通管理」已开通该模型，"
                    "或在模型输入框填入你的推理接入点 ep-xxxx）"
                )
            else:
                hint = "（模型 ID 或 Base URL 不存在，请检查配置）"
        elif status == 429:
            hint = "（触发限流或免费额度不足，请稍后重试或检查账户余额）"
        elif status == 403:
            hint = "（权限不足，请检查该 API Key 权限或账户实名状态）"
        return self._safe_error(f"{action}失败 [HTTP {status}]{hint}：{snippet}")

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        action: str,
        max_retries: int = 2,
    ) -> tuple[dict[str, Any], int]:
        started = time.monotonic()
        last_error: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                resp = self._http.request(method, path, json=json_body)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < max_retries:
                    self._sleep(1.0 * (attempt + 1))
                    continue
                raise self._safe_error(
                    f"{action}网络请求失败（请检查网络连接或代理设置）：{exc}"
                ) from exc

            if resp.status_code in {429, 500, 502, 503, 504} and attempt < max_retries:
                self._sleep(1.5 * (attempt + 1))
                continue

            if resp.status_code >= 400:
                raise self._format_http_error(resp, action)

            try:
                data = resp.json()
            except ValueError as exc:
                raise self._safe_error(f"{action}返回了非 JSON 响应：{resp.text[:200]}") from exc

            if not isinstance(data, dict):
                raise self._safe_error(f"{action}返回格式异常（非 JSON 对象）")
            elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
            return data, elapsed_ms

        raise self._safe_error(f"{action}请求重试耗尽：{last_error}")

    def test_connection(self) -> dict[str, Any]:
        """Run a tiny chat completion ping to verify API key, base URL, and LLM model."""
        if self.config.offline_demo:
            return {
                "ok": True,
                "latency_ms": 1,
                "model": "offline-demo",
                "message": "已启用离线体验模式（免 API Key），可直接运行演示。",
            }
        self._require_key()
        payload, latency_ms = self._request_json(
            "POST",
            "/chat/completions",
            json_body={
                "model": self.config.llm_model,
                "messages": [{"role": "user", "content": "请回复 OK"}],
                "max_tokens": 8,
                "temperature": 0.0,
            },
            action="API 连通性测试",
            max_retries=1,
        )
        reply = ""
        choices = payload.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message", {})
            reply = str(msg.get("content", "")).strip()
        return {
            "ok": True,
            "latency_ms": latency_ms,
            "model": self.config.llm_model,
            "message": (
                f"连接成功！模型 {self.config.llm_model} 响应正常"
                f"（耗时 {latency_ms}ms，回复：{reply or 'OK'}）。"
            ),
        }

    def generate_script(
        self,
        topic: TopicInput,
        rendered_prompt: str,
    ) -> tuple[CourseScript, int, float]:
        """Generate structured multi-scene CourseScript via LLM (or offline demo)."""
        if self.config.offline_demo:
            return build_offline_script(topic), 25, 0.0

        self._require_key()
        body: dict[str, Any] = {
            "model": self.config.llm_model,
            "temperature": 0.4,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "你是严谨的AI课程短视频编导。"
                        "请严格仅输出合法 JSON 对象，不要包含额外解释。"
                    ),
                },
                {"role": "user", "content": rendered_prompt},
            ],
            "response_format": {"type": "json_object"},
        }
        if self.config.provider == "ark":
            body["seed"] = self.config.seed

        try:
            payload, elapsed_ms = self._request_json(
                "POST",
                "/chat/completions",
                json_body=body,
                action="脚本生成 LLM",
            )
        except AIClientError as exc:
            # Some OpenAI-compatible models reject response_format=json_object; retry without it.
            if "HTTP 400" in str(exc):
                body.pop("response_format", None)
                payload, elapsed_ms = self._request_json(
                    "POST",
                    "/chat/completions",
                    json_body=body,
                    action="脚本生成 LLM",
                )
            else:
                raise

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise self._safe_error("脚本生成 LLM 返回空 choices")
        raw_content = str(choices[0].get("message", {}).get("content", "")).strip()
        if not raw_content:
            raise self._safe_error("脚本生成 LLM 返回空内容")

        try:
            parsed = _extract_json_object(raw_content)
            scenes_raw = parsed.get("scenes")
            if not isinstance(scenes_raw, list) or not scenes_raw:
                raise ValueError("缺少 scenes 数组")
            normalized_scenes: list[SceneItem] = []
            for idx, item in enumerate(scenes_raw, start=1):
                if not isinstance(item, dict):
                    continue
                normalized_scenes.append(
                    SceneItem(
                        scene_index=idx,
                        narration=str(item.get("narration", "")).strip()
                        or f"第{idx}镜讲解内容。",
                        visual_prompt=str(item.get("visual_prompt", "")).strip()
                        or topic.visual_style,
                        estimated_duration_sec=float(
                            item.get("estimated_duration_sec", 6.0) or 6.0
                        ),
                    )
                )
            script = CourseScript(
                title=str(parsed.get("title") or topic.title).strip()[:120],
                hook=str(parsed.get("hook") or normalized_scenes[0].narration).strip()[:200],
                caption_summary=str(parsed.get("caption_summary") or topic.title).strip()[:500],
                scenes=normalized_scenes,
            )
        except Exception as exc:
            raise self._safe_error(f"解析 LLM 脚本 JSON 失败：{exc}") from exc

        raw_usage = payload.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
        completion_tokens = int(usage.get("completion_tokens", 0) or 0)
        cost_cny = _estimate_llm_cost(self.config.llm_model, prompt_tokens, completion_tokens)
        return script, elapsed_ms, cost_cny

    def _download_binary(self, url: str, action: str) -> bytes:
        """Download temporary presigned asset URL without forwarding provider API Key."""
        try:
            with httpx.Client(timeout=httpx.Timeout(90.0, connect=15.0)) as dl:
                resp = dl.get(url)
                resp.raise_for_status()
                if not resp.content:
                    raise self._safe_error(f"{action}下载到的媒体文件为空")
                return resp.content
        except httpx.HTTPError as exc:
            raise self._safe_error(f"{action}下载生成结果失败：{exc}") from exc

    def generate_image(
        self,
        *,
        prompt: str,
        scene_index: int,
        total_scenes: int,
        title: str,
        seed: int,
    ) -> tuple[bytes, int, float]:
        """Generate a 9:16 scene image using Seedream / SiliconFlow / OpenAI images API."""
        if self.config.offline_demo:
            img_bytes = render_offline_scene_image(scene_index, total_scenes, title, prompt)
            return img_bytes, 40, 0.0

        self._require_key()
        preset = PROVIDER_PRESETS[self.config.provider]
        default_size = str(preset.get("image_size", "1080x1920"))

        if self.config.provider == "siliconflow":
            body: dict[str, Any] = {
                "model": self.config.image_model,
                "prompt": prompt,
                "image_size": default_size,
                "seed": seed,
            }
            payload, elapsed_ms = self._request_json(
                "POST",
                "/images/generations",
                json_body=body,
                action=f"分镜 {scene_index} 生图",
            )
        else:
            body = {
                "model": self.config.image_model,
                "prompt": prompt,
                "size": default_size,
                "response_format": "url",
            }
            if self.config.provider == "ark":
                body["seed"] = seed
                body["watermark"] = False

            try:
                payload, elapsed_ms = self._request_json(
                    "POST",
                    "/images/generations",
                    json_body=body,
                    action=f"分镜 {scene_index} 生图",
                )
            except AIClientError as exc:
                # Seedream 4.x/5.x sometimes expects "2K" instead of "1080x1920".
                if self.config.provider == "ark" and "HTTP 400" in str(exc):
                    retry_body = {
                        "model": self.config.image_model,
                        "prompt": prompt,
                        "size": "2K",
                        "response_format": "url",
                        "watermark": False,
                    }
                    payload, elapsed_ms = self._request_json(
                        "POST",
                        "/images/generations",
                        json_body=retry_body,
                        action=f"分镜 {scene_index} 生图",
                    )
                else:
                    raise

        # Support both OpenAI/Ark {"data": [...]} and SiliconFlow {"images": [...]}
        items = payload.get("data") or payload.get("images")
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            raise self._safe_error(f"分镜 {scene_index} 生图返回缺少图像数据字段")

        first = items[0]
        if isinstance(first.get("b64_json"), str) and first["b64_json"].strip():
            img_bytes = base64.b64decode(first["b64_json"])
        elif isinstance(first.get("url"), str) and first["url"].strip():
            img_bytes = self._download_binary(first["url"].strip(), f"分镜 {scene_index} 图像")
        else:
            raise self._safe_error(f"分镜 {scene_index} 生图返回既无 url 也无 b64_json")

        cost_cny = _estimate_image_cost(self.config.image_model)
        return img_bytes, elapsed_ms, cost_cny

    def generate_video_seedance(
        self,
        *,
        prompt: str,
        reference_image_bytes: bytes,
        duration_sec: int = 5,
        seed: int = 42,
    ) -> tuple[bytes, int, float]:
        """Generate a dynamic 9:16 video clip via Volcengine Ark Seedance async task API."""
        self._require_key()
        if not self.config.video_model:
            raise self._safe_error("未配置视频生成模型 ID（如 doubao-seedance-1-0-pro-250528）")

        started = time.monotonic()
        mime = "image/jpeg" if reference_image_bytes.startswith(b"\xff\xd8\xff") else "image/png"
        b64_img = base64.b64encode(reference_image_bytes).decode("ascii")

        create_body: dict[str, Any] = {
            "model": self.config.video_model,
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "role": "first_frame",
                    "image_url": {"url": f"data:{mime};base64,{b64_img}"},
                },
            ],
            "ratio": "9:16",
            "duration": max(3, min(10, int(duration_sec))),
            "seed": seed,
        }
        payload, _ = self._request_json(
            "POST",
            "/contents/generations/tasks",
            json_body=create_body,
            action="Seedance 视频任务提交",
        )
        task_id = str(payload.get("id", "")).strip()
        status = str(payload.get("status", "")).lower()

        if status in {"", "queued", "running", "pending"}:
            if not task_id:
                raise self._safe_error("Seedance 异步响应缺少任务 id")
            for _ in range(self._max_poll_attempts):
                self._sleep(self._poll_interval_sec)
                payload, _ = self._request_json(
                    "GET",
                    f"/contents/generations/tasks/{task_id}",
                    action="Seedance 任务轮询",
                    max_retries=1,
                )
                status = str(payload.get("status", "")).lower()
                if status == "succeeded":
                    break
                if status in {"failed", "canceled", "cancelled"}:
                    raise self._safe_error(
                        f"Seedance 视频任务 {task_id} 执行失败（状态：{status}）"
                    )
            else:
                raise self._safe_error(f"Seedance 视频任务 {task_id} 轮询超时")

        raw_content = payload.get("content")
        content_obj: dict[str, Any] = raw_content if isinstance(raw_content, dict) else {}
        video_url = str(content_obj.get("video_url", "")).strip()
        if not video_url:
            raise self._safe_error("Seedance 任务已完成但未返回 content.video_url")

        video_bytes = self._download_binary(video_url, "Seedance 视频")
        elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
        cost_cny = _estimate_video_cost(self.config.video_model, float(duration_sec))
        return video_bytes, elapsed_ms, cost_cny
