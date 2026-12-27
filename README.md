# infer-release-watcher

准实时监控开源推理框架 GitHub 仓库的 Release 版本发布，采用**「单张飞书精华卡片（元信息 + 3 秒 AI 速览）+ GitHub 精排 Markdown 报告归档 + 零构建 GitHub Pages 文档站」**一体化方案。

默认监控仓库：
- [`vllm-project/vllm`](https://github.com/vllm-project/vllm)（默认推送全部非 Draft Release）
- [`sgl-project/sglang`](https://github.com/sgl-project/sglang)（默认推送全部非 Draft Release）
- [`ai-dynamo/dynamo`](https://github.com/ai-dynamo/dynamo)（默认过滤 GitHub 官方 `prerelease: true` 版本）

---

## 核心特性

- **单张融合飞书卡片（3 秒可读，零刷屏）**：
  - 顶部保留完整版本元信息（项目仓库、版本号、中文时区发布时间、发布者与版本类型）；
  - 正文由 **`gemini-helium`**（默认 `thinkingLevel: high`）分析完整 Release Notes（正文过短时自动补拉 GitHub Compare Commit 摘要），直接渲染 **AI 精华速览**（核心速览、升级建议、红色破坏性变更预警、3~5 条 ≤ 40 字短句看点）；
  - 底部主按钮 **「📖 查看完整深度解读报告」**直达文档站，同时保留「查看 Release 详情」与「查看代码对比 (Diff)」；
  - **Fail-Open 降级**：关闭 AI 开关、未填密钥或接口异常时，自动回退展示清洗后的原文摘要，绝不漏推。
- **防 404 两阶段发布顺序**：GitHub Actions 先生成并提交推送 `docs/` 到 `main`（`[skip ci]`）→ 轮询探测 GitHub Pages `.md` 文件返回 `HTTP 200`（上限 60 秒）→ 再发送带直达按钮的飞书卡片并提交 `watcher-state`。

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
