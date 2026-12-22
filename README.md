# infer-release-watcher

准实时监控开源推理框架 GitHub 仓库的 Release 版本发布，并通过**飞书群自定义机器人**发送**原文精选卡片 + AI 架构级深度解读卡片**。

默认监控仓库：
- [`vllm-project/vllm`](https://github.com/vllm-project/vllm)（默认推送全部非 Draft Release）
- [`sgl-project/sglang`](https://github.com/sgl-project/sglang)（默认推送全部非 Draft Release）
- [`ai-dynamo/dynamo`](https://github.com/ai-dynamo/dynamo)（默认过滤 GitHub 官方 `prerelease: true` 版本）

---

## 核心特性

- **准实时 & 不消耗配额**：使用 GitHub Releases API + `ETag` (`If-None-Match`) 条件请求，`304 Not Modified` 不扣减 API 限额，支持 30~60 秒高频轮询。
- **双卡片推送机制**：
  1. **第一条卡片（秒达）**：保留原始 Release Notes 精选摘要卡片，含版本元信息与 Diff 按钮，零延迟触达群成员。
  2. **第二条卡片（AI 深度解读，可选开关）**：调用 **`gemini-helium`**（默认 `thinkingLevel: high`，支持 Gemini 原生协议及任意 OpenAI 兼容端点）对**完整未截断的 Release Notes**（正文过短时自动补拉 GitHub Compare Commit 摘要）进行架构级分析，输出结构化中文解读（核心速览、升级建议、性能/算子/并行优化、新模型与特性、红色破坏性变更预警、关键修复）。
- **Fail-Open 高可靠**：AI 开关关闭、未填密钥或接口超时异常时，不影响第一条原文卡片正常发送，绝不漏推。
- **官方字段精准过滤**：始终跳过 `draft`，仅依据 GitHub 官方 `prerelease` 字段过滤，不做 Tag 正则硬过滤，不会误伤类似 `v0.33.0rc3` 的正式发版；支持在 `config.yaml` 中按仓库自由覆盖。
- **首次启动防刷屏**：初次运行自动记录基线状态，不刷屏历史版本；支持本地 CLI 或 GitHub Actions 网页一键 `test_repo` 测试。
- **双部署模式**：支持本地/服务器 Docker 常驻守护进程（准实时），也内置 GitHub Actions 定时任务（零服务器成本）。

---

## 第一步：在飞书群创建自定义机器人

1. 打开目标飞书群 → 点击右上角 **设置** → **群机器人** → **添加机器人** → 选择 **自定义机器人**。
2. 填写机器人名称（例如「推理框架发版助手」），复制生成的 **Webhook 地址**（`FEISHU_WEBHOOK_URL`）。
3. （推荐）在安全设置中勾选 **签名校验**，复制生成的密钥作为 `FEISHU_WEBHOOK_SECRET`。
   - 如果你选择使用「自定义关键词」而非签名校验，可在 `config.yaml` 中设置 `card.keyword_prefix` 为你的关键词。

---

## 部署方式 A：GitHub Actions 定时运行（零服务器成本，推荐）

将本项目推送到你自己的 GitHub 仓库（公开仓库享有无限免费 Actions 时长），进入 **Settings → Secrets and variables → Actions** 配置：

### 1. Secrets（加密凭据）
| Name | 必填 | 说明 |
| --- | --- | --- |
| `FEISHU_WEBHOOK_URL` | 是 | 飞书群自定义机器人 Webhook 地址 |
| `FEISHU_WEBHOOK_SECRET` | 可选 | 开启飞书签名校验时必填 |
| `LLM_API_KEY` | 可选 | 开启 AI 总结时的 Gemini（或其他兼容接口）API Key |

> `GITHUB_TOKEN` 由 GitHub Actions 内置自动提供，无需手动创建。

### 2. Variables（明文配置，随时一键开关/换模型，下一次运行立即生效）
| Name | 默认预配置值 | 说明 |
| --- | --- | --- |
| `LLM_SUMMARY_ENABLED` | `true` | AI 总结总开关：`true` 开启第二条 AI 深度解读卡片，`false` 关闭 |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta` | Gemini API 地址（未来换代理或 OpenAI 兼容站直接改此项） |
| `LLM_MODEL` | `gemini-helium` | 模型名称 |
| `LLM_THINKING_LEVEL` | `high` | Gemini 思考深度（`minimal` / `low` / `medium` / `high` / `xhigh`） |
| `LLM_API_FORMAT` *(可选)* | `auto` | 自动识别协议（含 `generativelanguage.googleapis.com` 且不含 `/openai` 走 Gemini 原生，否则走 OpenAI 兼容） |

### 3. 网页一键测试与日常运行
- 工作流默认每 5 分钟运行一次（`*/5 * * * *`），状态保存在独立孤儿分支 `watcher-state` 的 `state.json` 中，不污染 `main` 分支。
- 填好 `LLM_API_KEY` 后，可进入 **Actions → Watch GitHub Releases → Run workflow**：
  - 在 `test_repo` 填入 `vllm-project/vllm`（或 `sgl-project/sglang` / `ai-dynamo/dynamo`），点击运行即可向飞书群发送该仓库最新版本的「原文卡片 + AI 深度解读卡片」双卡片测试（不改写 `state.json`）；
  - 若同时勾选 `dry_run`，则仅在 Actions 日志中打印卡片 JSON，不实际发消息。

---

## 部署方式 B：本地运行与 Docker Compose 常驻（准实时）

确保已安装 [`uv`](https://docs.astral.sh/uv/)（Python >= 3.9）。

```bash
# 1. 安装依赖
uv sync

# 2. 创建环境变量文件并填入飞书 Webhook、GITHUB_TOKEN 与可选 LLM_API_KEY
cp .env.example .env

# 3. 本地预览卡片 JSON（不发飞书、不改状态）
uv run infer-watcher test-notify --repo vllm-project/vllm --dry-run

# 4. 真实发送最新版本测试卡片（原文 + AI 解读）到飞书群
uv run infer-watcher test-notify --repo vllm-project/vllm

# 5. 初始化所有仓库基线并启动常驻监控
uv run infer-watcher init
uv run infer-watcher run
```

Docker Compose 常驻部署：
```bash
docker compose up -d --build
docker compose logs -f
```

---

## 常用命令速查

| 命令 | 说明 |
| --- | --- |
| `uv run infer-watcher run` | 常驻守护进程模式（支持 `Ctrl+C` / `SIGTERM` 优雅退出） |
| `uv run infer-watcher run --once` | 执行单次检查后退出（适用于 cron / GitHub Actions） |
| `uv run infer-watcher run --once --no-llm` | 临时关闭 AI 总结执行单次检查 |
| `uv run infer-watcher init` | 为未初始化的仓库建立基线状态（`--force` 可强制重建） |
| `uv run infer-watcher test-notify --repo vllm-project/vllm` | 发送指定仓库最新版本的测试卡片（原文 + AI 总结） |
| `uv run infer-watcher test-notify --all --dry-run` | 预览全部仓库最新版本的飞书卡片 JSON |

---

## 开发与测试

```bash
uv run pytest -v
uv run ruff check src tests
```
