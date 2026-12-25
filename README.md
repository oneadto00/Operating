# Operating — AI 课程短视频 ComfyUI 批量生产线

Operating 是一套基于 **ComfyUI** 的「AI 课程短视频」可复现批量生产线，面向稳定日产 20 条（可扩展至 50 条）的课程教学短视频生产场景：

- **ComfyUI 唯一生产链路**：从人工已批准选题到最终发布包（`video.mp4`、`cover.png`、`subtitles.ass`、`copy.txt`、`meta.json`）的全部 11 个渲染与质检步骤均在版本受控工作流 `workflows/course_short_v1_api.json` 中完成。
- **脱离 AI 代理的独立批产入口**：根目录 `run_batch.py`（及 `operating-batch`）无需任何 AI 代理或 MCP 服务即可通过 ComfyUI HTTP API 独立完成 20–50 条/天调度、预算熔断、故障隔离、断点续跑与失败重跑。
- **Antigravity MCP 协同与人在回路（HITL）**：`operating-mcp` 通过 stdio 暴露严格受控的 7 工具白名单，负责预检、官方限频飞书同步、经 ComfyUI HTTP API 调度、批次评测与模板 diff 提案；**选题批准、成片终审、平台发布**三大关卡与模板合入全部由代码级状态机锁死为人工决策。

---

## 1. 系统架构

```mermaid
flowchart TD
    Human["人工编辑 (三大不可绕过关卡: 选题批准 / 成片终审 / 人工发布)"]
    Feishu["飞书多维表格 (官方限频 API)"]
    MCP["Antigravity MCP 服务 (operating-mcp, 7 工具白名单)"]
    Batch["独立批量入口 (run_batch.py / operating-batch, 零 AI 依赖)"]
    ComfyAPI["ComfyUI HTTP API (/system_stats, /prompt, /history)"]
    Workflow["唯一生产工作流 (workflows/course_short_v1_api.json, 11 个 CS* 节点)"]
    Core["纯 Python 核心引擎 (operating.core: 合规 / 提示词 / 字幕 / FFmpeg / 4D 质检 / HITL)"]
    Clients["弹性外部客户端 (operating.clients: Ark / 豆包 TTS / 视觉智能 / 飞书 / ComfyUI)"]
    Pkg["待人工终审发布包 (outputs/<batch_id>/<task_id>/publish_package/)"]

    Human --> Feishu
    Human --> MCP
    Human --> Batch
    MCP --> Feishu
    MCP --> Batch
    Batch --> ComfyAPI
    ComfyAPI --> Workflow
    Workflow --> Core
    Workflow --> Clients
    Workflow --> Pkg
    Pkg --> Human
```

### 核心工程约束

| 维度 | 强制机制 |
|---|---|
| 唯一渲染链路 | `operating.batch` 与 `operating.mcp` 仅允许通过 ComfyUI HTTP API 传参驱动工作流，AST 导入边界测试（`tests/architecture/test_import_boundaries.py`）机械禁止绕过工作流直接拼装成片 |
| 全栈可复现 | `uv.lock` 锁定 Python 依赖；`docker/comfyui.lock.json` 锁定基础镜像与 ComfyUI / `ComfyUI-VideoHelperSuite` 40 位精确 Git commit SHA；`docker/models.lock.json` 锁定全部模型 ID（禁止 `latest`/`default`/`auto`） |
| 离线默认测试 | `uv run pytest` 默认跳过 `@pytest.mark.live`，全离线、零真实 API Key 可在数秒内全量通过 |
| 密钥安全 | 凭据仅从环境变量 / `.env` 读取，绝不作为 ComfyUI 节点输入或 CLI 参数，日志、`meta.json` 与异常均强制脱敏 |
| 合规与人工闭环 | 强制执行广告法极限词/平台违禁词/课程事实核对与《人工智能生成合成内容标识办法》显式+元数据声明；严禁任何平台自动发布、自动登录或绕过风控 |

---

## 2. 环境要求与快速开始

### 前置工具
- **Python**：`>= 3.11, < 3.13`（当前锁文件基于 `3.11.15`）
- **uv**：`>= 0.5`（当前容器锁定 `0.13.9`）
- **FFmpeg / ffprobe**：本地真实视频合成与探测需要；纯离线单测与 Demo 验收无需安装
- **Docker / Docker Compose**：可选，用于构建并启动锁定版 ComfyUI 容器

### 安装依赖与环境变量准备

```bash
# 1. 按 uv.lock 精确同步开发环境（零漂移）
uv sync --frozen

# 2. 仅本地真实联调或启动容器时，复制环境变量模板并填入真实凭据（切勿提交 .env）
cp .env.example .env
```

---

## 3. 一键离线复现与验收

以下全部命令均可在**无 `.env`、无真实密钥、断网离线**的干净环境中直接运行：

```bash
# 1. 运行全量离线测试集并验证核心逻辑覆盖率 >= 90%
uv run pytest -m "not live" --cov=src/operating/core --cov-fail-under=90

# 2. 校验架构导入边界、节点契约快照、工作流静态校验、锁文件与 MCP 工具白名单
uv run pytest tests/architecture/ tests/contract/ -v

# 3. 校验 ComfyUI / VideoHelperSuite / 模型锁文件与 Dockerfile 安全性
uv run python scripts/verify_repro_locks.py

# 4. 运行端到端项目 Demo 离线验收（含单条完整发布包冒烟 + 20 条批产模拟 + HITL 安全自检 + 密钥扫描）
uv run python scripts/run_demo_acceptance.py --output-dir tmp/demo_accept

# 5. 代码规范与静态类型检查（零告警）
uv run ruff check src tests scripts run_batch.py
uv run ruff format --check src tests scripts run_batch.py
uv run pyright src tests scripts run_batch.py
```

验收完成后可在 `tmp/demo_accept/demo_acceptance_report.json` 查看全部 6 项验收结果（`repro_locks_check`、`workflow_validation`、`single_package_smoke`、`batch_20_simulation`、`hitl_security_gates`、`secret_scan`）。

---

## 4. Docker 启动锁定版 ComfyUI 与独立批量生产

### 4.1 锁定清单说明
- `docker/comfyui.lock.json`：锁定基础镜像 `python:3.11.15-slim-bookworm`、`uv 0.13.9`、ComfyUI `v0.50.0`（`908b255d84823bcd8449ce149bdd1ef3706a6490`）与 `ComfyUI-VideoHelperSuite`（`079c7abc852394afeec2f516696b13372e23fb35`）；`docker/Dockerfile` 额外锁定 PyTorch CPU 精确版本（`torch==2.7.1`、`torchvision==0.22.1`、`torchaudio==2.7.1`）并通过 `uv export --frozen` 约束文件保护 `uv.lock` 依赖不被覆盖，容器内固定安装 `ffmpeg` 与 `fonts-noto-cjk` 保障中文字幕渲染一致。
- `docker/models.lock.json`：锁定 `workflows/course_short_v1_api.json` 引用的全部模型 ID 与单价，启动与校验前自动交叉比对。

### 4.2 构建并启动 ComfyUI 容器

```bash
# 确保已在项目根目录备好本地 .env（仅运行时通过 env_file 挂载，绝不打入镜像）
docker compose -f docker/docker-compose.yml build
docker compose -f docker/docker-compose.yml up -d

# 检查 ComfyUI HTTP API 健康状态
curl -sf http://127.0.0.1:8188/system_stats
```

### 4.3 独立批量生产（脱离 AI 代理）

`run_batch.py` 与 `uv run operating-batch` 完全等价，支持单批 1–50 条已批准选题，不接收任何密钥类 CLI 参数：

```bash
# 查看完整参数帮助
uv run python run_batch.py --help

# 1. Dry-Run 预检：校验清单审批状态、工作流静态图与日预算，不发 /prompt 请求
uv run python run_batch.py --manifest path/to/approved_batch.json --dry-run

# 2. 正常提交批次生产（仅经 ComfyUI HTTP API）
uv run python run_batch.py --manifest path/to/approved_batch.json --max-concurrency 2

# 3. 幂等断点续跑（自动跳过已通过 publish_package 校验的任务）
uv run python run_batch.py --manifest path/to/approved_batch.json --resume

# 4. 仅重跑失败任务（按 batch_state.json 精准定位失败阶段）
uv run python run_batch.py --manifest path/to/approved_batch.json --rerun-failed

# 5. 定向重跑单条任务
uv run python run_batch.py --manifest path/to/approved_batch.json --task-id task-001-topic-001
```

- **退出码契约**：`0` 全部成功（或 `--dry-run` 通过）；`1` 参数错误 / 清单非法 / 未批准选题 / 预算超限 / ComfyUI 不可达；`2` 批次执行完毕但存在部分失败任务（详见 `outputs/<batch_id>/batch_summary.json` 与 `outputs/<batch_id>/batch.jsonl`）。

---

## 5. Antigravity MCP 服务与人在回路治理

### 启动本地 MCP 服务（stdio 模式）

```bash
uv run operating-mcp
```

MCP 服务通过 `stderr` 输出脱敏 JSON Lines 日志，`stdout` 仅承载 MCP 协议帧，暴露且仅暴露以下 7 个白名单工具（见 `tests/contracts/mcp_tools.schema.json`）：

| 工具名 | 职责 | 安全约束 |
|---|---|---|
| `operating_preflight_check` | 检查环境变量配置布尔值、工作流静态/在线校验、ComfyUI 健康与选题预检 | 仅返回 `bool`，零明文密钥；ComfyUI 在线时严格仅以 `/object_info` 校验 |
| `operating_sync_approved_topics` | 通过官方限频飞书 API 拉取已批准选题生成 `BatchManifest` | 自动跳过未批准草稿；限制写入 `outputs/` 或 `tmp/` |
| `operating_dispatch_batch` | 仅经 ComfyUI HTTP API 调度批产 | 默认 `dry_run=true` 防误扣费 |
| `operating_evaluate_batch` | 汇总 `batch_summary.json`、`meta.json`、质检通过率、成本与驳回标签 | 只读聚合 |
| `operating_record_human_review` | 记录人工终审结果（通过 / 驳回）及可选飞书回写 | 强制 `actor_role="human"`、禁止跳过 Gate 1；驳回必选标准标签 |
| `operating_propose_template_diff` | 针对 `prompts/` 生成 unified diff 提案 | 绝对只读 `prompts/`，拒绝路径穿越 |
| `operating_apply_approved_diff` | 合入待审批模板 diff | 强制校验人工通过本地 CLI `operating-hitl approve-diff` 签发的带外回执与基线 `sha256` |

### 人在回路三关卡与模板迭代
1. **选题批准**：仅 `approval_status="approved"` 且含人工审批人的选题可进入工作流（或由人工执行 `uv run operating-hitl approve-topic` 登记）。
2. **成片终审**：每条发布包输出至 `outputs/<batch_id>/<task_id>/publish_package/`，由人工核验成片、封面、字幕、文案与 `meta.json`；驳回时必须附加标准 `RejectionReasonTag`（如 `SUBTITLE_SYNC`、`PACING_BORING` 等）写入反馈日志。
3. **人工发布**：系统永久阻断自动发布（`E8002_AUTO_PUBLISH_FORBIDDEN`），终审通过后由人工上传至目标平台并通过 `uv run operating-hitl record-publish` 登记。
4. **模板/提示词优化**：代理根据驳回标签统计调用 `operating_propose_template_diff` 生成提案，人工审查后在本地终端执行 `uv run operating-hitl approve-diff --proposal-id <id> --reviewer <name>` 签发带外审批回执，方可由 `operating_apply_approved_diff` 合入。

---

## 6. 合规声明与排障

### 内容合规声明
- 每条发布包均按《人工智能生成合成内容标识办法》在 `subtitles.ass`（`Style: AIDisclosure` 显式角标）、`copy.txt`（文案声明）与 `meta.json`（`ai_disclosure` 结构化元数据）三处同时写入标识，缺失任一处均无法通过 `validate_publish_package`。
- 本项目严禁任何平台自动发布、自动登录、Cookie 注入或绕过平台风控行为；飞书数据交互仅使用官方 Open API 并受限于请求频率上限。

### 常见问题
- **触发 `E7003_BUDGET_EXCEEDED`**：预估批次成本超过 `OPERATING_DAILY_BUDGET_CNY`，请缩减批次条目、调高环境变量预算，或人工确认后显式传入 `--allow-over-budget`。
- **触发 `E6005_COMFYUI_UNREACHABLE`**：请确认 ComfyUI 服务已启动并可访问 `COMFYUI_BASE_URL/system_stats`；批量中断后可使用 `--resume` 无损续跑。
- **需要跑真实外部 API 联调**：仅在本地 `.env` 填好真实凭据后显式执行 `uv run pytest -m live`（默认离线测试集永不触发真实计费请求）。
