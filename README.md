# infer-release-watcher

准实时监控开源推理框架 GitHub 仓库的 Release 版本发布，采用**「飞书双卡片（原文速报 + 3 秒 AI 精华卡）+ GitHub 精排 Markdown 报告归档 + 零构建 GitHub Pages 文档站」**一体化方案。

默认监控仓库：
- [`vllm-project/vllm`](https://github.com/vllm-project/vllm)（默认推送全部非 Draft Release）
- [`sgl-project/sglang`](https://github.com/sgl-project/sglang)（默认推送全部非 Draft Release）
- [`ai-dynamo/dynamo`](https://github.com/ai-dynamo/dynamo)（默认过滤 GitHub 官方 `prerelease: true` 版本）

---

## 核心特性

- **双卡片防刷屏 & 3 秒可读**：
  1. **第一张卡片（原文精选卡片，零延迟秒达）**：保留原始 Release Notes 精选摘要、元信息与 Diff 按钮。
  2. **第二张卡片（AI 精华卡片）**：由 **`gemini-helium`**（默认 `thinkingLevel: high`）分析完整 Release Notes（正文过短时自动补拉 GitHub Compare Commit 摘要），提炼一句话 TL;DR、升级建议、红色破坏性变更预警与 3~5 条 ≤ 40 字短句看点，主按钮 **「📖 查看完整深度解读报告」**直达文档站。
- **精排 Markdown 归档 + 零构建 GitHub Pages 文档站**：
  - 按 `docs/reports/{slug}/{tag}.md` 归档完整深度报告（含元信息表、`[!IMPORTANT]`/`[!WARNING]` 预警框、硬件/算子性能优化表、新模型特性表、引擎/分布式细节、升级检查清单与折叠原文）。
  - 自动维护 `docs/README.md`（全框架发版总览表）和 `docs/_sidebar.md`（按 vLLM / SGLang / NVIDIA Dynamo 分组的侧边栏目录树）。
  - `docs/index.html` 采用零构建 Docsify，支持全文检索、右侧文章大纲与 GFM 预警块渲染。
- **防 404 两阶段发布顺序**：GitHub Actions 先发第一张原文卡片 → 生成并提交推送 `docs/` 到 `main`（`[skip ci]`）→ 轮询探测 GitHub Pages `.md` 文件返回 `HTTP 200`（上限 60 秒）→ 再发带直达按钮的第二张 AI 精华卡片。
- **Fail-Open 高可靠**：关闭 AI 开关、未填密钥或接口异常时，第一张原文卡片照常发送，绝不漏推。

---

## GitHub Actions 配置清单（Settings → Secrets and variables → Actions）

### 1. Secrets（加密凭据）
| Name | 必填 | 说明 |
| --- | --- | --- |
| `FEISHU_WEBHOOK_URL` | 是 | 飞书群自定义机器人 Webhook 地址 |
| `FEISHU_WEBHOOK_SECRET` | 可选 | 开启飞书签名校验时必填 |
| `LLM_API_KEY` | 可选 | Gemini（或其他兼容接口）API Key |

### 2. Variables（明文配置，随时修改，下一次运行立即生效）
| Name | 推荐值 | 说明 |
| --- | --- | --- |
| `LLM_SUMMARY_ENABLED` | `true` | AI 总结总开关（`true` / `false`） |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta` | Gemini API 地址（支持自动切换 OpenAI 兼容站） |
| `LLM_MODEL` | `gemini-helium` | 模型名称 |
| `LLM_THINKING_LEVEL` | `high` | Gemini 思考深度（`minimal` / `low` / `medium` / `high` / `xhigh`） |
| `REPORT_ENABLED` | `true` | 是否生成并归档 `docs/reports/` Markdown 报告 |
| `REPORT_BASE_URL` | `https://<owner>.github.io/<repo>/#/reports` | 文档站地址；留空时自动回退为仓库 GitHub `blob/main/docs/reports/...` 链接 |

### 3. 开启 GitHub Pages
进入仓库 **Settings → Pages**：
- **Source** 选择 **Deploy from a branch**
- **Branch** 选择 **`main`** + 目录 **`/docs`** → 点击 **Save**

---

## 常用命令速查

| 命令 | 说明 |
| --- | --- |
| `uv run infer-watcher run` | 本地常驻守护进程模式（默认 60 秒轮询） |
| `uv run infer-watcher run --once` | 执行单次检查后退出 |
| `uv run infer-watcher init` | 初始化所有仓库基线状态（防首次刷屏） |
| `uv run infer-watcher test-notify --repo vllm-project/vllm` | 发送指定仓库最新版本的双卡片并生成本地报告 |
| `uv run infer-watcher test-notify --all --dry-run` | 预览卡片 JSON（不发消息、不写文件） |
| `uv run infer-watcher send-deferred --file data/pending_summaries.json` | 探测 Pages 就绪后发送暂存的第二张 AI 精华卡片 |

---

## 开发与测试

```bash
uv run pytest -v
uv run ruff check src tests
```
