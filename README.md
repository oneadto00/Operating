# Operating Studio — AI 短视频工作流 Demo

轻量、可直接演示的 **Python + Web 前端** AI 短视频自动化工作流：只需申请并填入 **1 个 API Key**（配音内置免费免 Key 的 Edge-TTS），即可在浏览器中完成「**选题 → 参数化脚本（支持人工审改）→ 多镜 AI 生图 / 可选 Seedance 图生视频 → 自动配音与中文字幕烧录 → FFmpeg 合成成片 → 四维质检与成本报表**」完整闭环，同时附带命令行批量生产脚本。

---

## 核心特性

- **极简架构、开箱即用**：纯 Python + FastAPI + 零构建单页 Web 工作台，一条命令启动，无需 Docker 或 ComfyUI 重型环境。
- **仅需 1 个 API Key**：
  - **推荐预设 · 火山方舟（Volcengine Ark）**：1 个 `ARK_API_KEY` 同时覆盖 Doubao 脚本生成 + **Seedream** 竖屏分镜生图 + 可选 **Seedance** 图生视频。
  - **免费极速备选 · 硅基流动（SiliconFlow）**：1 个 `SILICONFLOW_API_KEY` 注册即赠免费额度，无需开通单个模型（Qwen + Kolors/FLUX）。
  - **免费免 Key 配音**：内置 `edge-tts`（晓晓/云希/云健/晓伊神经语音），离线环境自动回退至本机语音。
  - **离线免 Key 体验模式**：勾选页面右上角开关，无需任何 API Key 即可跑通完整链路并输出真实可播放的多镜头中文 MP4。
- **人在回路审改**：脚本生成后自动扫描广告法敏感词，支持在网页中直接修改任意分镜口播词与画面 Prompt，再一键合成成片。
- **可复现与成本透明**：参数化 Jinja2 提示词模板（`prompts/`）、显式 `seed`、逐步骤耗时与估算费用账单（`meta.json`）、以及基于 `ffprobe` 的 4 维成片质检。
- **支持批量日产**：Web「批量流水线」Tab 与独立命令行 `run_batch.py` 均可读取 JSON/CSV 选题清单连续自动出片。

---

## 1. 申请 API Key（二选一，只需申请 1 个）

### 方案 A：火山方舟 Volcengine Ark（推荐 · 支持 Seedream & Seedance）
1. 打开控制台并完成注册与实名认证：<https://console.volcengine.com/ark>
2. 进入 **开通管理**，开通文本模型（如 `doubao-1-5-pro-32k` / `doubao-seed-1-6`）与图像模型（如 `doubao-seedream-3-0-t2i`；如需动态视频再开通 `doubao-seedance-1-0-pro`）：<https://console.volcengine.com/ark/region:ark+cn-beijing/openManagement>
3. 进入 **API Key 管理** 创建并复制你的 API Key：<https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey>
4. 打开本项目的 Web 页面，左侧选择「火山方舟」，粘贴 API Key 后点击 **「测试连通性」** 即可开始演示。

### 方案 B：硅基流动 SiliconFlow（免实名 / 免费额度极速体验）
1. 注册并进入 **API 密钥** 页面新建 Key：<https://cloud.siliconflow.cn/account/ak>
2. 在 Web 页面左侧供应商下拉框切换为「硅基流动 SiliconFlow」，粘贴 `sk-...` Key 并点击 **「测试连通性」** 即可使用免费 `Qwen/Qwen2.5-7B-Instruct` + `Kwai-Kolors/Kolors` 直接出片。

> 提示：你既可以直接在 Web 页面左侧输入 API Key（仅存在浏览器当前会话，不会落盘），也可以执行 `cp .env.example .env` 将 Key 写入本地 `.env` 自动加载。

---

## 2. 安装与启动

### 环境要求
- Python `3.11+`、`uv`、`ffmpeg` / `ffprobe`

### 启动 Web 工作台

```bash
# 1. 同步 Python 依赖
uv sync

# 2. 启动 Web 工作台（默认监听 http://127.0.0.1:8000）
uv run python app.py
```

启动后浏览器访问 **http://127.0.0.1:8000** 即可使用。

### 独立命令行批量生产（CLI）

```bash
# 离线免 Key 试跑 1 条（直接产出真实可播放 MP4 到 outputs/）
uv run python run_batch.py --offline-demo --limit 1

# 配置好 .env 后，批量跑完 samples/batch_topics.json 全部选题
uv run python run_batch.py --topics samples/batch_topics.json --provider ark
```

---

## 3. 目录结构

```text
├── app.py                     # 一键启动 Web 工作台
├── run_batch.py               # 独立 CLI 批量生产脚本
├── prompts/                   # 参数化 Jinja2 提示词模板与广告法违禁词清单
├── samples/batch_topics.json  # 示例批量选题
├── outputs/                   # 每次生成的完整发布包（video.mp4 / cover.png / subtitles.ass & .srt / copy.txt / meta.json / scenes/）
├── src/operating/
│   ├── config.py              # 供应商预设与单价表、.env 加载与密钥脱敏
│   ├── schemas.py             # Pydantic v2 数据模型
│   ├── prompts.py             # Jinja2 模板渲染与合规词检查
│   ├── ai_client.py           # 统一 LLM / 生图(Seedream, Kolors) / Seedance 客户端
│   ├── offline_demo.py        # 离线免 Key 演示脚本与本地 9:16 分镜卡片生成
│   ├── tts.py                 # 免费免 Key Edge-TTS + 本地离线语音兜底
│   ├── media.py               # ASS/SRT 导出、Pillow 中文字幕渲染、FFmpeg 多镜合成与 ffprobe 4D 质检
│   ├── pipeline.py            # 纯 Python 端到端工作流引擎与批量 CLI
│   └── web/                   # FastAPI 后端（SSE 实时流）与单页 Studio 前端
└── tests/                     # 离线单测、API Mock 与真实 FFmpeg 端到端测试
```

---

## 4. 运行离线测试与代码检查

```bash
uv run pytest -v
uv run ruff check src tests app.py run_batch.py
uv run pyright src tests app.py run_batch.py
```
