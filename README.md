# ai-client-switch

**零第三方依赖**的多客户端 AI 模型配置切换、诊断、并行对比与离线成本测算 CLI。

支持任意 OpenAI / Anthropic 兼容端点（官方接口、自建网关或聚合服务），帮助开发者统一管理 **Claude Code / WorkBuddy / Codex CLI / `.env`** 的配置，自动规避常见路径与协议踩坑。

---

## 核心特性

- **安全配置写入、自动备份与一键回滚**：
  - `workbuddy`：按 `(id, url)` 合并写入 WorkBuddy 5.7+ 顶层数组 `models.json`，保留已有自定义模型，自动填充 `maxOutputTokens`；写前以受限权限创建时间戳备份，支持 `restore` 一键回滚。
  - `claude-code`：尊重 `CLAUDE_CONFIG_DIR`（默认 `~/.claude/settings.json`），合并写入 `env` 段并自动移除 `ANTHROPIC_BASE_URL` 多余的 `/v1` 尾缀。
  - `codex`：尊重 `CODEX_HOME`，默认写入独立片段 `ai-client-switch.provider.toml`（通过 `env_key` 引用环境变量，**不落盘明文密钥，绝不默认覆盖既有 `config.toml`**）。
  - `env`：生成标准双引号安全转义（禁止 `${VAR}` 隐式展开与控制字符注入）的 `.env.ai-client-switch`（`.gitignore` 默认忽略 `.env.*` 和 `*.bak.*`）。
  - `--dry-run` 仅输出本次受控变更并对所有疑似密钥字段脱敏，不会暴露配置文件中已有的其他凭证。
- **凭据安全联网（禁止自动重定向）**：
  - 所有携带 `Authorization` / `x-api-key` 的请求均强制禁止跟随 HTTP 3xx 重定向，默认拒绝非本机明文 `http://` 与 URL userinfo。
- **配置体检（`doctor`）**：
  - 离线检查 JSON 格式、URL 尾缀、缺失 `maxOutputTokens`、`useCustomProtocol` 误开启、重复条目与 POSIX `0600` 权限；可选 `--online` 探测 `/v1/models`（Claude Code 使用 Anthropic 协议头）。
- **多模型并行对比（`compare`）**：
  - 同一 Prompt 并行对比 2–6 个模型，按 WHATWG SSE 规范解析多行流式响应，区分首可见正文延迟（TTFT）与首推理/事件延迟，检测提前截断与缺失 Usage；
  - 导出独立 HTML 报告（`html.escape` + CSP 防 XSS）和安全动态围栏 Markdown 报告。
- **离线成本测算与用量 CSV 分析（`cost`）**：
  - 严格校验表头与非负十进制整数，输出各模型 Token 汇总与内置参考价估算（不同平台与币种分开列示，不替代官方账单）。

---

## 快速安装

要求 Python 3.10+，**无第三方依赖**：

```bash
git clone https://github.com/RelayAI-Office/ai-client-switch.git
cd ai-client-switch
pip install .
```

安装后可使用 `ai-client-switch`、`acs` 或 `python -m ai_client_switch`。

---

## 快速上手

### 1. 查看内置服务商预设

```bash
acs presets
```

支持 `openai`、`anthropic`、`deepseek`、`openrouter`、`relayai`，也随时可通过 `--base-url` 接入任何自定义 OpenAI / Anthropic 兼容网关。

### 2. 配置客户端（以通用兼容端点为例）

推荐通过交互式读取或受控环境加载 API Key，避免将明文密钥写入 Shell 历史：

```bash
# Bash / Zsh（静默读取，不回显）
read -rsp "API Key: " MY_API_KEY && echo && export MY_API_KEY

# PowerShell
# $env:MY_API_KEY = Read-Host -MaskInput "API Key"

# 1) 预览变更（仅展示脱敏后的受控变更，不写盘）
acs apply --client claude-code \
  --base-url https://api.example.com/v1 \
  --api-key-env MY_API_KEY \
  --models claude-sonnet-4-6,claude-haiku-4-5 \
  --dry-run

# 2) 正式合并写入（自动创建时间戳备份）
acs apply --client claude-code \
  --base-url https://api.example.com/v1 \
  --api-key-env MY_API_KEY \
  --models claude-sonnet-4-6,claude-haiku-4-5
```

使用官方或内置预设同样只需一行：

```bash
# DeepSeek 官方预设写入 WorkBuddy（合并保留已有模型）
acs apply --client workbuddy --provider deepseek --models deepseek-chat,deepseek-reasoner

# Codex CLI 生成独立 Provider 片段（不覆盖已有 ~/.codex/config.toml）
acs apply --client codex --provider openrouter --models openai/gpt-4.1-mini --wire-api chat

# 一键回滚到最近备份
acs restore --client workbuddy
```

### 3. 配置体检与模型权限核验

```bash
acs doctor --client workbuddy
acs doctor --client claude-code --online
```

### 4. 多模型并行对比（含 TTFT 测速与报告导出）

```bash
acs compare \
  --base-url https://api.example.com/v1 \
  --api-key-env MY_API_KEY \
  --models deepseek-v4-flash,qwen3.7-plus \
  --prompt "用 3 条要点说明零信任 API 网关原则" \
  --html compare-report.html \
  --markdown compare-report.md
```

> 退出码契约：全部模型失败返回 `1`；若希望任意单个模型失败即返回 `1`（适合 CI），请加 `--strict`。

### 5. 离线参考成本估算 & 用量 CSV 分析

```bash
acs cost --input-tokens 1000000 --output-tokens 200000
acs cost --csv ./usage-export.csv --models qwen3.7-flash,deepseek-v4-flash
```

---

## 实测客户端接入避坑清单

| 客户端 | 常见踩坑 | 本工具处理方式 |
|---|---|---|
| **Claude Code** | `ANTHROPIC_BASE_URL` 误带 `/v1` 导致 `/v1/v1/messages` 404 | 自动移除尾部 `/v1` / `/v1/messages`，`doctor` 显式报错 |
| **WorkBuddy 5.7+** | 直接覆盖 `models.json` 丢失原有模型；旧版包装对象不统一 | 默认按 `(id, url)` 合并写入顶层数组，写前自动时间戳备份 |
| **WorkBuddy 托管路由** | 省略 `maxOutputTokens` 触发部分上游 HTTP 400 | 自动填充正整数 `maxOutputTokens`（默认 `8192`） |
| **Codex CLI** | 直接重写 `config.toml` 导致已有 MCP/插件/项目配置丢失 | 默认写入独立片段 `ai-client-switch.provider.toml`；指向已有 `config.toml` 时默认拦截 |
| **在线诊断 / 对比** | 上游 3xx 重定向导致 `Authorization` 头泄露给异源目标 | 全链路禁用自动重定向，非本机明文 `http://` 默认拦截 |

---

## 配套 Agent Skills

仓库的 `skills/` 目录提供了 3 个可直接复用的 Skill 说明（`model-switch`、`model-compare`、`cost-estimator`），方便在支持 Skills 的 AI 编码客户端中直接调用本 CLI。

---

## 关于发起方

本项目由 [RelayAI](https://www.relayai.com.cn) 团队开源维护（内置 `relayai` 多模型聚合预设，与其他官方和自定义预设同等对待，按需显式选用）。

## 本地开发与测试

```bash
python -m unittest discover -s tests -v
```

## License

[MIT](./LICENSE)
