# Reproducible Operating ComfyUI production container image.
# All base tags, Python dependencies (uv.lock), ComfyUI commit, and custom node commits are pinned.
FROM python:3.11.15-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_VERSION=0.13.9 \
    TORCH_VERSION=2.7.1 \
    TORCHVISION_VERSION=0.22.1 \
    TORCHAUDIO_VERSION=2.7.1 \
    COMFYUI_DIR=/opt/comfyui \
    COMFYUI_EXTRA_ARGS="--cpu" \
    PATH="/app/.venv/bin:${PATH}" \
    PYTHONPATH="/app/src"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        ffmpeg \
        fonts-noto-cjk \
        git \
        libgl1 \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "uv==${UV_VERSION}"

WORKDIR /app

# Copy lockfiles and project source only (never copy runtime .env credentials).
COPY pyproject.toml uv.lock run_batch.py ./
COPY src ./src
COPY prompts ./prompts
COPY workflows ./workflows
COPY docker/comfyui.lock.json docker/models.lock.json ./docker/

RUN uv sync --frozen --no-dev \
    && uv export --frozen --no-dev --no-hashes --no-emit-project -o /tmp/uv-constraints.txt

# Clone and checkout exact 40-char pinned commits for ComfyUI and declared custom nodes,
# then install pinned PyTorch CPU wheels and constrained ComfyUI/custom-node deps into venv.
RUN python3 -c "\
import json, pathlib, subprocess; \
lock = json.loads(pathlib.Path('/app/docker/comfyui.lock.json').read_text(encoding='utf-8')); \
comfy = pathlib.Path('/opt/comfyui'); \
subprocess.run(['git', 'clone', lock['comfyui_repo'], str(comfy)], check=True); \
subprocess.run(['git', '-C', str(comfy), 'checkout', '--detach', lock['comfyui_commit']], check=True); \
nodes_dir = comfy / 'custom_nodes'; \
nodes_dir.mkdir(parents=True, exist_ok=True); \
[ \
    ( \
        subprocess.run(['git', 'clone', n['repo'], str(nodes_dir / n['name'])], check=True), \
        subprocess.run(['git', '-C', str(nodes_dir / n['name']), 'checkout', '--detach', n['commit']], check=True) \
    ) \
    for n in lock['custom_nodes'] \
]" \
    && uv pip install --python /app/.venv/bin/python --no-cache \
        --index-url https://download.pytorch.org/whl/cpu \
        "torch==${TORCH_VERSION}" \
        "torchvision==${TORCHVISION_VERSION}" \
        "torchaudio==${TORCHAUDIO_VERSION}" \
    && uv pip install --python /app/.venv/bin/python --no-cache \
        --extra-index-url https://download.pytorch.org/whl/cpu \
        --index-strategy unsafe-best-match \
        -c /tmp/uv-constraints.txt \
        -r "${COMFYUI_DIR}/requirements.txt" \
    && for req in "${COMFYUI_DIR}"/custom_nodes/*/requirements.txt; do \
        if [ -f "$req" ]; then \
            uv pip install --python /app/.venv/bin/python --no-cache \
                -c /tmp/uv-constraints.txt -r "$req"; \
        fi; \
    done \
    && rm -f /tmp/uv-constraints.txt \
    && ln -s /app/src/comfyui_course_shorts "${COMFYUI_DIR}/custom_nodes/comfyui_course_shorts" \
    && mkdir -p /app/outputs \
    && ln -s /app/outputs "${COMFYUI_DIR}/outputs"

EXPOSE 8188

HEALTHCHECK --interval=30s --timeout=10s --start-period=45s --retries=3 \
    CMD curl -sf http://127.0.0.1:8188/system_stats || exit 1

WORKDIR /opt/comfyui
CMD ["sh", "-c", "exec python3 main.py --listen 0.0.0.0 --port 8188 ${COMFYUI_EXTRA_ARGS}"]
