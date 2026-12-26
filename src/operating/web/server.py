"""FastAPI Web Studio backend with SSE live progress streaming and static asset serving."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from operating.config import (
    PROJECT_ROOT,
    PROVIDER_PRESETS,
    TTS_VOICES,
    AppSettings,
    get_logger,
    load_settings,
)
from operating.pipeline import WorkflowPipeline, load_topics_file
from operating.schemas import CourseScript, RuntimeAPIConfig, StepMetric, TopicInput

logger = get_logger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


class ConnectionTestRequest(BaseModel):
    config: RuntimeAPIConfig = Field(default_factory=RuntimeAPIConfig)


class ScriptGenerateRequest(BaseModel):
    topic: TopicInput
    config: RuntimeAPIConfig = Field(default_factory=RuntimeAPIConfig)


class ProduceVideoRequest(BaseModel):
    topic: TopicInput
    script: CourseScript | None = None
    script_metric: StepMetric | None = None
    config: RuntimeAPIConfig = Field(default_factory=RuntimeAPIConfig)


class BatchRunRequest(BaseModel):
    topics: list[TopicInput] = Field(min_length=1, max_length=50)
    config: RuntimeAPIConfig = Field(default_factory=RuntimeAPIConfig)


def _sse_pack(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def create_app(
    *,
    settings: AppSettings | None = None,
    pipeline: WorkflowPipeline | None = None,
) -> FastAPI:
    """Create configured FastAPI application for the Operating Web Studio."""
    active_settings = settings or load_settings()
    active_pipeline = pipeline or WorkflowPipeline(settings=active_settings)
    active_pipeline.output_root.mkdir(parents=True, exist_ok=True)

    app = FastAPI(title="Operating AI Course Video Studio", version="0.2.0")
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.mount(
        "/outputs",
        StaticFiles(directory=str(active_pipeline.output_root)),
        name="outputs",
    )

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/bootstrap")
    def bootstrap() -> dict[str, Any]:
        sample_file = PROJECT_ROOT / "samples" / "batch_topics.json"
        samples = (
            [t.model_dump() for t in load_topics_file(sample_file)]
            if sample_file.is_file()
            else []
        )
        env_keys_configured = {
            "ark": bool(active_settings.resolve_env_api_key("ark")),
            "siliconflow": bool(active_settings.resolve_env_api_key("siliconflow")),
            "custom": bool(active_settings.resolve_env_api_key("custom")),
        }
        return {
            "default_provider": active_settings.ai_provider,
            "default_tts_voice": active_settings.tts_voice,
            "presets": PROVIDER_PRESETS,
            "tts_voices": TTS_VOICES,
            "env_keys_configured": env_keys_configured,
            "sample_topics": samples,
            "history": [item.model_dump() for item in active_pipeline.list_history(limit=20)],
        }

    @app.get("/api/history")
    def history() -> dict[str, Any]:
        return {
            "items": [item.model_dump() for item in active_pipeline.list_history(limit=30)]
        }

    @app.post("/api/test-connection")
    def test_connection(req: ConnectionTestRequest) -> dict[str, Any]:
        try:
            return active_pipeline.test_connection(req.config)
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    @app.post("/api/script")
    def generate_script(req: ScriptGenerateRequest) -> dict[str, Any]:
        try:
            script, metric = active_pipeline.generate_script(req.topic, req.config)
            return {"script": script.model_dump(), "metric": metric.model_dump()}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/produce")
    async def produce_video(req: ProduceVideoRequest) -> StreamingResponse:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        def push(event: dict[str, Any]) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, event)

        def worker() -> None:
            try:
                if req.script is not None:
                    active_pipeline.produce_video(
                        req.topic,
                        req.script,
                        req.config,
                        script_metric=req.script_metric,
                        on_progress=push,
                    )
                else:
                    active_pipeline.run_full(
                        req.topic,
                        req.config,
                        on_progress=push,
                    )
            except Exception as exc:
                logger.exception("Video production failed")
                push({"type": "error", "message": str(exc)})
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=worker, daemon=True).start()

        async def event_stream() -> AsyncIterator[str]:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield _sse_pack(item)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/batch")
    async def run_batch(req: BatchRunRequest) -> StreamingResponse:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        def push(event: dict[str, Any]) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, event)

        def worker() -> None:
            results: list[dict[str, Any]] = []
            failed: list[dict[str, Any]] = []
            total = len(req.topics)
            for idx, topic in enumerate(req.topics, start=1):
                push(
                    {
                        "type": "batch_item_start",
                        "index": idx,
                        "total": total,
                        "title": topic.title,
                    }
                )
                try:
                    res = active_pipeline.run_full(
                        topic,
                        req.config,
                        on_progress=lambda ev, i=idx, t=total: push(
                            {
                                "type": "batch_item_progress",
                                "index": i,
                                "total": t,
                                "stage": ev.get("stage", ""),
                                "percent": ev.get("percent", 0),
                                "message": ev.get("message", ""),
                            }
                        ),
                    )
                    dumped = res.model_dump()
                    results.append(dumped)
                    push(
                        {
                            "type": "batch_item_done",
                            "index": idx,
                            "total": total,
                            "result": dumped,
                        }
                    )
                except Exception as exc:
                    err_info = {"index": idx, "title": topic.title, "error": str(exc)}
                    failed.append(err_info)
                    push({"type": "batch_item_error", **err_info})

            total_cost = round(sum(float(r.get("total_cost_cny", 0.0)) for r in results), 5)
            push(
                {
                    "type": "batch_done",
                    "total": total,
                    "succeeded": len(results),
                    "failed": len(failed),
                    "total_cost_cny": total_cost,
                    "results": results,
                    "errors": failed,
                }
            )
            loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=worker, daemon=True).start()

        async def event_stream() -> AsyncIterator[str]:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield _sse_pack(item)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


def main() -> None:
    """Launch the Operating Web Studio with uvicorn."""
    settings = load_settings()
    app = create_app(settings=settings)
    logger.info(
        "Starting Operating Web Studio at http://%s:%d",
        settings.web_host,
        settings.web_port,
    )
    uvicorn.run(app, host=settings.web_host, port=settings.web_port, log_level="info")
