# infer-release-watcher

准实时监控开源推理框架 GitHub 仓库的 Release 版本发布，并通过**飞书群自定义机器人**发送排版精美的**飞书交互卡片**提醒。

默认监控仓库：
- [`vllm-project/vllm`](https://github.com/vllm-project/vllm)（默认推送全部非 Draft Release）
- [`sgl-project/sglang`](https://github.com/sgl-project/sglang)（默认推送全部非 Draft Release）
- [`ai-dynamo/dynamo`](https://github.com/ai-dynamo/dynamo)（默认过滤 GitHub 官方 `prerelease: true` 版本）

---

## 核心特性

- **准实时 & 不消耗配额**：使用 GitHub Releases API + `ETag` (`If-None-Match`) 条件请求，`304 Not Modified` 不扣减 API 限额，支持 30~60 秒高频轮询。
- **官方字段精准过滤**：始终跳过 `draft`，仅依据 GitHub 官方 `prerelease` 字段过滤，不做 Tag 正则硬过滤，不会误伤类似 `v0.33.0rc3` 的正式发版；支持在 `config.yaml` 中按仓库自由覆盖。
- **首次启动防刷屏**：初次运行自动记录基线状态，不刷屏历史版本；提供 `test-notify` 命令随时手动测试卡片效果。
- **可靠送达与不漏推**：飞书发送成功并确认返回 `code == 0` 后才落盘状态与推进 `ETag`；网络或服务异常时自动在下一轮重试，同时通过临时文件 + `os.replace` 保证 `state.json` 原子写入。
- **飞书交互卡片**：支持自定义机器人 HMAC-SHA256 签名校验、自动清洗截断超长 Markdown、中文时区时间、**查看 Release 详情**及**查看代码对比 (Diff)** 快捷按钮。
- **双部署模式**：支持本地/服务器 Docker 常驻守护进程（准实时），也内置 GitHub Actions 定时任务（零服务器成本）。

---

## 第一步：在飞书群创建自定义机器人

1. 打开目标飞书群 → 点击右上角 **设置** → **群机器人** → **添加机器人** → 选择 **自定义机器人**。
2. 填写机器人名称（例如「推理框架发版助手」），复制生成的 **Webhook 地址**（`FEISHU_WEBHOOK_URL`）。
3. （推荐）在安全设置中勾选 **签名校验**，复制生成的密钥作为 `FEISHU_WEBHOOK_SECRET`。
   - 如果你选择使用「自定义关键词」而非签名校验，可在 `config.yaml` 中设置 `card.keyword_prefix` 为你的关键词。

---

## 第二步：本地快速运行与验证

确保已安装 [`uv`](https://docs.astral.sh/uv/)（Python >= 3.9）。

```bash
# 1. 安装依赖
uv sync

# 2. 创建环境变量文件并填入飞书 Webhook（以及推荐填写 GITHUB_TOKEN）
cp .env.example .env
# 编辑 .env 填入 FEISHU_WEBHOOK_URL / FEISHU_WEBHOOK_SECRET / GITHUB_TOKEN

# 3. 本地预览卡片 JSON（不发飞书、不改状态）
uv run infer-watcher test-notify --repo vllm-project/vllm --dry-run

# 4. 真实发送一条最新版本测试卡片到飞书群，检查排版与签名校验
uv run infer-watcher test-notify --repo vllm-project/vllm

# 5. 初始化所有仓库基线（静默记录当前版本，不刷屏历史版本）
uv run infer-watcher init

# 6. 启动常驻监控（默认每 60 秒轮询一次）
uv run infer-watcher run
```

> **提示**：配置一个无需勾选任何额外权限的 GitHub Public Personal Access Token 到 `GITHUB_TOKEN`，可将 GitHub API 有效限额从 60 次/小时提升至 5,000 次/小时。

---

## 部署方式 A：Docker Compose 常驻运行（推荐，准实时）

适合部署在 Linux VPS、公司内网机器或本地开发机：

```bash
cp .env.example .env
# 编辑 .env 填入 FEISHU_WEBHOOK_URL、FEISHU_WEBHOOK_SECRET、GITHUB_TOKEN

# 后台构建并启动
docker compose up -d --build

# 查看实时日志
docker compose logs -f
```

`docker-compose.yml` 会将本地 `./config.yaml` 只读挂载进容器，并将运行状态持久化到 `./data/state.json`。修改 `config.yaml` 后执行 `docker compose restart` 即可生效。

---

## 部署方式 B：GitHub Actions 定时运行（零服务器成本）

将本项目推送到你自己的 GitHub 仓库（公开或私有均可），然后：

1. 进入仓库 **Settings → Secrets and variables → Actions → New repository secret**，添加：
   - `FEISHU_WEBHOOK_URL`（必填）
   - `FEISHU_WEBHOOK_SECRET`（如果开启了飞书签名校验，必填）
   - `GITHUB_TOKEN` 无需手动配置，Workflow 会自动使用内置 Token。
2. 进入仓库 **Actions** 页面，启用 **Watch GitHub Releases** 工作流。
   - 默认每 5 分钟运行一次（`*/5 * * * *`）。
   - 状态文件自动保存在独立的孤儿分支 `watcher-state` 的 `state.json` 中，不会污染 `main` 分支历史；无版本变更时不会产生多余提交。
   - 可随时点击 **Run workflow** 手动触发一次（支持勾选 `dry_run` 进行演练）。

---

## 配置说明 (`config.yaml`)

```yaml
poll_interval_seconds: 60        # 常驻模式轮询间隔（秒），建议 30~60
request_timeout_seconds: 15      # 单次 HTTP 超时（秒）
timezone: "Asia/Shanghai"        # 卡片展示时区
state_file: "data/state.json"    # 状态文件路径

card:
  max_body_chars: 1500           # Release Notes 最大字符数
  max_body_lines: 25             # Release Notes 最大行数
  keyword_prefix: ""             # 飞书自定义关键词前缀（可选）

defaults:
  include_prerelease: true       # 默认是否包含 GitHub prerelease 版本

repos:
  - repo: "vllm-project/vllm"
    display_name: "vLLM"
    header_color: "blue"
    include_prerelease: true
  - repo: "sgl-project/sglang"
    display_name: "SGLang"
    header_color: "purple"
    include_prerelease: true
  - repo: "ai-dynamo/dynamo"
    display_name: "NVIDIA Dynamo"
    header_color: "green"
    include_prerelease: false
```

如需新增监控仓库，只需在 `repos` 列表下追加一项即可；首次检测到该新仓库时同样会自动建立基线，不会刷屏旧版本。

---

## 常用命令速查

| 命令 | 说明 |
| --- | --- |
| `uv run infer-watcher run` | 常驻守护进程模式（支持 `Ctrl+C` / `SIGTERM` 优雅退出） |
| `uv run infer-watcher run --once` | 执行单次检查后退出（适用于 cron / GitHub Actions） |
| `uv run infer-watcher run --interval 30` | 以自定义轮询间隔（30 秒）运行 |
| `uv run infer-watcher init` | 为未初始化的仓库建立基线状态（`--force` 可强制重建） |
| `uv run infer-watcher test-notify --repo vllm-project/vllm` | 发送指定仓库最新版本测试卡片到飞书群 |
| `uv run infer-watcher test-notify --all --dry-run` | 预览全部仓库最新版本的飞书卡片 JSON |

---

## 开发与测试

```bash
uv run pytest -v
uv run ruff check src tests
```
