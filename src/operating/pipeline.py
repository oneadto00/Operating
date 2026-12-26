"""Pure-Python end-to-end course short-video workflow engine and standalone batch CLI."""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from operating.ai_client import UnifiedAIClient
from operating.config import AppSettings, load_settings
from operating.media import (
    assemble_final_video,
    build_ass_text,
    build_srt_text,
    normalize_scene_video_clip,
    prepare_cover_fit_image,
    render_scene_clip_from_image,
    run_video_qc,
)
from operating.prompts import PromptLibrary
from operating.schemas import (
    CourseScript,
    RuntimeAPIConfig,
    StepMetric,
    SubtitleCue,
    TopicInput,
    VideoResult,
)
from operating.tts import build_cues_for_scene, synthesize_scene_audio

ProgressCallback = Callable[[dict[str, Any]], None]

AI_DISCLOSURE_TEXT = "本视频由AI辅助生成，内容仅供参考"


class WorkflowPipeline:
    """Runs Topic -> Script -> Multi-Scene Visuals -> TTS -> Subtitles -> FFmpeg MP4 -> QC."""

    def __init__(
        self,
        *,
        output_root: Path | None = None,
        prompts: PromptLibrary | None = None,
        settings: AppSettings | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.output_root = output_root or self.settings.output_root()
        self.prompts = prompts or PromptLibrary()

    def resolve_config(self, api_cfg: RuntimeAPIConfig) -> RuntimeAPIConfig:
        """Resolve defaults and optional .env API key for the selected provider."""
        env_key = self.settings.resolve_env_api_key(api_cfg.provider)
        return api_cfg.resolved(env_api_key=env_key)

    def test_connection(self, api_cfg: RuntimeAPIConfig) -> dict[str, Any]:
        """Verify API key and LLM connectivity immediately."""
        resolved = self.resolve_config(api_cfg)
        with UnifiedAIClient(resolved) as client:
            return client.test_connection()

    def generate_script(
        self,
        topic: TopicInput,
        api_cfg: RuntimeAPIConfig,
    ) -> tuple[CourseScript, StepMetric]:
        """Step 1: Render parameterized prompt, call LLM, and scan for forbidden ad-law words."""
        resolved = self.resolve_config(api_cfg)
        rendered_prompt = self.prompts.render_script_prompt(topic)
        with UnifiedAIClient(resolved) as client:
            script, elapsed_ms, cost_cny = client.generate_script(topic, rendered_prompt)

        hits = self.prompts.scan_forbidden_words(script)
        checked_script = script.model_copy(update={"forbidden_hits": hits})
        metric = StepMetric(
            step="脚本生成",
            model="offline-demo" if resolved.offline_demo else resolved.llm_model,
            duration_ms=elapsed_ms,
            cost_cny=cost_cny,
            detail=f"{len(checked_script.scenes)} 个分镜"
            + (f" · 检测到 {len(hits)} 个敏感词" if hits else " · 合规通过"),
        )
        return checked_script, metric

    def produce_video(
        self,
        topic: TopicInput,
        script: CourseScript,
        api_cfg: RuntimeAPIConfig,
        *,
        script_metric: StepMetric | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> VideoResult:
        """Step 2: Generate per-scene visuals & voiceovers, burn captions, assemble MP4, run QC."""
        started = time.monotonic()
        resolved = self.resolve_config(api_cfg)

        def emit(
            stage: str,
            percent: int,
            message: str,
            extra: dict[str, Any] | None = None,
        ) -> None:
            if on_progress:
                payload: dict[str, Any] = {
                    "type": "progress",
                    "stage": stage,
                    "percent": percent,
                    "message": message,
                }
                if extra:
                    payload.update(extra)
                on_progress(payload)

        run_id = datetime.now(tz=UTC).strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        run_dir = self.output_root / run_id
        scenes_dir = run_dir / "scenes"
        work_dir = run_dir / "_work"
        scenes_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        # Re-scan compliance in case user edited the script in UI
        script = script.model_copy(
            update={"forbidden_hits": self.prompts.scan_forbidden_words(script)}
        )

        steps: list[StepMetric] = []
        if script_metric is not None:
            steps.append(script_metric)

        total_scenes = len(script.scenes)
        scene_clips: list[Path] = []
        scene_audios: list[Path] = []
        scene_image_urls: list[str] = []
        all_cues: list[SubtitleCue] = []
        timeline_cursor = 0.0
        cue_index = 1

        emit("init", 5, f"创建任务 {run_id}，准备生成 {total_scenes} 个分镜...")

        try:
            with UnifiedAIClient(resolved) as client:
                for idx, scene in enumerate(script.scenes, start=1):
                    base_pct = 8 + int(((idx - 1) / max(1, total_scenes)) * 68)

                    # 2a. Scene voiceover (zero-API-key Edge-TTS or local fallback)
                    emit("tts", base_pct, f"正在为第 {idx}/{total_scenes} 镜配音...")
                    tts_started = time.monotonic()
                    audio_wav = work_dir / f"scene_{idx:02d}.wav"
                    tts_engine = "offline" if resolved.offline_demo else resolved.tts_engine
                    spoken_dur, total_wav_dur, used_tts = synthesize_scene_audio(
                        scene.narration,
                        audio_wav,
                        engine=tts_engine,
                        voice=resolved.tts_voice,
                        estimated_duration_sec=scene.estimated_duration_sec,
                        pause_after_sec=0.25,
                    )
                    tts_ms = max(1, int((time.monotonic() - tts_started) * 1000))
                    scene_audios.append(audio_wav)

                    cues = build_cues_for_scene(
                        scene.narration,
                        start_offset_sec=timeline_cursor,
                        spoken_duration_sec=spoken_dur,
                        start_index=cue_index,
                    )
                    all_cues.extend(cues)
                    cue_index += len(cues)
                    timeline_cursor += total_wav_dur

                    steps.append(
                        StepMetric(
                            step=f"分镜 {idx} 配音",
                            model=used_tts,
                            duration_ms=tts_ms,
                            cost_cny=0.0,
                            detail=f"语音 {spoken_dur:.1f}s",
                        )
                    )

                    # 2b. Scene visual image
                    emit(
                        "image",
                        base_pct + int(32 / max(1, total_scenes)),
                        f"正在生成第 {idx}/{total_scenes} 镜画面...",
                    )
                    visual_prompt = self.prompts.render_visual_prompt(
                        scene.visual_prompt,
                        topic.visual_style,
                    )
                    img_bytes, img_ms, img_cost = client.generate_image(
                        prompt=visual_prompt,
                        scene_index=idx,
                        total_scenes=total_scenes,
                        title=script.title,
                        seed=resolved.seed + idx,
                    )
                    scene_img_path = scenes_dir / f"scene_{idx:02d}.png"
                    prepare_cover_fit_image(img_bytes, scene_img_path)
                    rel_img_url = f"/outputs/{run_id}/scenes/scene_{idx:02d}.png"
                    scene_image_urls.append(rel_img_url)

                    steps.append(
                        StepMetric(
                            step=f"分镜 {idx} 生图",
                            model="offline-card" if resolved.offline_demo else resolved.image_model,
                            duration_ms=img_ms,
                            cost_cny=img_cost,
                            detail="9:16 竖屏关键帧",
                        )
                    )
                    emit(
                        "scene_image_ready",
                        base_pct + int(50 / max(1, total_scenes)),
                        f"第 {idx}/{total_scenes} 镜画面已生成",
                        {"scene_index": idx, "image_url": rel_img_url},
                    )

                    # 2c. Optional Seedance image-to-video OR smooth Ken Burns clip
                    clip_path = work_dir / f"clip_{idx:02d}.mp4"
                    if (
                        resolved.visual_mode == "seedance"
                        and not resolved.offline_demo
                        and resolved.provider == "ark"
                        and resolved.video_model
                    ):
                        emit(
                            "video_gen",
                            base_pct + int(60 / max(1, total_scenes)),
                            f"正在调用 Seedance 生成第 {idx}/{total_scenes} 镜动态视频...",
                        )
                        raw_vid_bytes, vid_ms, vid_cost = client.generate_video_seedance(
                            prompt=visual_prompt,
                            reference_image_bytes=scene_img_path.read_bytes(),
                            duration_sec=5,
                            seed=resolved.seed + idx,
                        )
                        raw_vid_path = work_dir / f"seedance_{idx:02d}.mp4"
                        raw_vid_path.write_bytes(raw_vid_bytes)
                        normalize_scene_video_clip(
                            raw_vid_path,
                            clip_path,
                            duration_sec=total_wav_dur,
                            scene_index=idx,
                        )
                        steps.append(
                            StepMetric(
                                step=f"分镜 {idx} 图生视频",
                                model=resolved.video_model,
                                duration_ms=vid_ms,
                                cost_cny=vid_cost,
                                detail="Seedance 9:16 动效",
                            )
                        )
                    else:
                        render_scene_clip_from_image(
                            scene_img_path,
                            clip_path,
                            duration_sec=total_wav_dur,
                            scene_index=idx,
                        )
                    scene_clips.append(clip_path)

            # 3. Export ASS + SRT + publish copy
            emit("subtitles", 80, "正在导出 ASS/SRT 字幕与发布文案...")
            ass_path = run_dir / "subtitles.ass"
            srt_path = run_dir / "subtitles.srt"
            copy_path = run_dir / "copy.txt"
            ass_path.write_text(build_ass_text(all_cues, AI_DISCLOSURE_TEXT), encoding="utf-8")
            srt_path.write_text(build_srt_text(all_cues), encoding="utf-8")
            copy_path.write_text(
                f"标题：{script.title}\n\n"
                f"开场钩子：{script.hook}\n\n"
                f"发布配文：{script.caption_summary}\n\n"
                f"合规声明：{AI_DISCLOSURE_TEXT}\n",
                encoding="utf-8",
            )

            # 4. Assemble multi-scene MP4 with burned captions + loudness normalization
            emit("assemble", 86, "正在通过 FFmpeg 合成多镜成片与烧录中文字幕...")
            asm_started = time.monotonic()
            video_path = run_dir / "video.mp4"
            cover_path = run_dir / "cover.png"
            assemble_final_video(
                scene_clips=scene_clips,
                scene_audios=scene_audios,
                cues=all_cues,
                ai_disclosure=AI_DISCLOSURE_TEXT,
                work_dir=work_dir,
                out_video=video_path,
                out_cover=cover_path,
            )
            asm_ms = max(1, int((time.monotonic() - asm_started) * 1000))
            steps.append(
                StepMetric(
                    step="FFmpeg 合成与字幕烧录",
                    model="local-ffmpeg",
                    duration_ms=asm_ms,
                    cost_cny=0.0,
                    detail=f"{total_scenes} 镜无缝拼接 + EBU R128 响度归一化",
                )
            )

            # 5. Four-dimensional ffprobe QC
            emit("qc", 95, "正在执行 ffprobe 四维成片质检...")
            duration_sec, qc_report = run_video_qc(video_path)

            total_duration_ms = max(1, int((time.monotonic() - started) * 1000))
            total_cost_cny = round(sum(s.cost_cny for s in steps), 5)

            result = VideoResult(
                run_id=run_id,
                created_at=datetime.now(tz=UTC).isoformat(),
                topic=topic,
                script=script,
                config_summary=resolved.safe_summary(),
                video_url=f"/outputs/{run_id}/video.mp4",
                cover_url=f"/outputs/{run_id}/cover.png",
                ass_url=f"/outputs/{run_id}/subtitles.ass",
                srt_url=f"/outputs/{run_id}/subtitles.srt",
                copy_url=f"/outputs/{run_id}/copy.txt",
                meta_url=f"/outputs/{run_id}/meta.json",
                scene_images=scene_image_urls,
                duration_sec=duration_sec,
                total_cost_cny=total_cost_cny,
                total_duration_ms=total_duration_ms,
                steps=steps,
                qc=qc_report,
                ai_disclosure=AI_DISCLOSURE_TEXT,
            )

            meta_path = run_dir / "meta.json"
            meta_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

        emit("done", 100, "成片合成与质检完成！", {"result": result.model_dump()})
        return result

    def run_full(
        self,
        topic: TopicInput,
        api_cfg: RuntimeAPIConfig,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> VideoResult:
        """One-click full workflow from TopicInput to assembled MP4 VideoResult."""
        if on_progress:
            on_progress(
                {
                    "type": "progress",
                    "stage": "script",
                    "percent": 3,
                    "message": "正在生成结构化脚本...",
                }
            )
        script, script_metric = self.generate_script(topic, api_cfg)
        return self.produce_video(
            topic,
            script,
            api_cfg,
            script_metric=script_metric,
            on_progress=on_progress,
        )

    def list_history(self, limit: int = 20) -> list[VideoResult]:
        """List recent completed video runs from output_root sorted newest first."""
        if not self.output_root.is_dir():
            return []
        results: list[VideoResult] = []
        for meta_file in sorted(self.output_root.glob("*/meta.json"), reverse=True):
            try:
                results.append(
                    VideoResult.model_validate_json(meta_file.read_text(encoding="utf-8"))
                )
            except Exception:
                continue
            if len(results) >= limit:
                break
        return results


def load_topics_file(path: Path) -> list[TopicInput]:
    """Load batch topics from either a JSON array file or a UTF-8 CSV file."""
    if path.suffix.lower() == ".csv":
        topics: list[TopicInput] = []
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                if not (row.get("title") or "").strip():
                    continue
                raw_pts = (row.get("selling_points") or "").split("|")
                points = [p.strip() for p in raw_pts if p.strip()]
                style_val = (row.get("visual_style") or "现代科技感扁平插画，干净高级").strip()
                topics.append(
                    TopicInput(
                        title=row["title"].strip(),
                        audience=(row.get("audience") or "零基础职场人与大学生").strip(),
                        visual_style=style_val,
                        duration_seconds=int(row.get("duration_seconds") or 25),
                        scene_count=int(row.get("scene_count") or 4),
                        selling_points=points,
                    )
                )
        return topics

    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("JSON 批量选题文件必须是数组")
    return [TopicInput.model_validate(item) for item in raw]


def cli_main(argv: list[str] | None = None) -> int:
    """Standalone CLI entrypoint for batch video production."""
    parser = argparse.ArgumentParser(
        description="Operating 批量 AI 课程短视频生产脚本（纯 Python，支持离线演示与真实 API）"
    )
    parser.add_argument(
        "--topics",
        type=Path,
        default=Path("samples/batch_topics.json"),
        help="选题列表 JSON 或 CSV 文件路径（默认 samples/batch_topics.json）",
    )
    parser.add_argument(
        "--provider",
        choices=["ark", "siliconflow", "custom"],
        default=None,
        help="API 供应商预设（默认读取 .env 中的 AI_PROVIDER）",
    )
    parser.add_argument(
        "--visual-mode",
        choices=["ken_burns", "seedance"],
        default="ken_burns",
        help="画面模式：ken_burns（多镜图+运镜，快且省）或 seedance（方舟图生视频）",
    )
    parser.add_argument(
        "--offline-demo",
        action="store_true",
        help="离线免 API Key 演示模式（直接生成真实可播放的本地演示 MP4）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="仅执行前 N 条选题（0 表示全部）",
    )
    args = parser.parse_args(argv)

    settings = load_settings()
    topics = load_topics_file(args.topics)
    if args.limit > 0:
        topics = topics[: args.limit]

    provider = args.provider or settings.ai_provider
    api_cfg = RuntimeAPIConfig(
        provider=provider,
        base_url=settings.ai_base_url,
        llm_model=settings.llm_model,
        image_model=settings.image_model,
        video_model=settings.video_model,
        visual_mode=args.visual_mode,
        tts_voice=settings.tts_voice,
        offline_demo=args.offline_demo,
    )

    pipeline = WorkflowPipeline(settings=settings)
    succeeded = 0
    total_cost = 0.0
    for idx, topic in enumerate(topics, start=1):
        sys.stdout.write(f"[{idx}/{len(topics)}] 开始生产：{topic.title}\n")
        sys.stdout.flush()
        try:
            result = pipeline.run_full(topic, api_cfg)
            succeeded += 1
            total_cost += result.total_cost_cny
            sys.stdout.write(
                f"  ✅ 完成：{pipeline.output_root / result.run_id / 'video.mp4'} "
                f"({result.duration_sec:.1f}s | 成本 ¥{result.total_cost_cny:.4f} | "
                f"质检 {'PASS' if result.qc.passed else 'WARN'})\n"
            )
        except Exception as exc:
            sys.stdout.write(f"  ❌ 失败：{exc}\n")
        sys.stdout.flush()

    sys.stdout.write(
        f"\n批量完成：{succeeded}/{len(topics)} 成功，累计估算成本 ¥{total_cost:.4f}\n"
    )
    return 0 if succeeded == len(topics) else 1
