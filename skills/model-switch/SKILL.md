---
name: model-switch
description: 使用 ai-client-switch 安全配置、合并、备份或回滚 Claude Code / WorkBuddy / Codex / .env 模型配置
version: 1.0.0
tags: [llm, config, switch, workbuddy, claude-code, codex]
---

# Model Switch Skill

借助 `ai-client-switch` CLI 安全管理本地 AI 客户端模型配置，避免手动编辑破坏原有配置或踩到协议路径坑。

## 常用指令

1. 查看内置服务商预设（`openai`、`anthropic`、`deepseek`、`openrouter`、`relayai`）：
   ```bash
   ai-client-switch presets
   ```
2. 先预览（脱敏且不写盘）再合并写入 WorkBuddy：
   ```bash
   ai-client-switch apply --client workbuddy --base-url https://api.example.com/v1 --api-key-env MY_API_KEY --models model-a,model-b --dry-run
   ai-client-switch apply --client workbuddy --base-url https://api.example.com/v1 --api-key-env MY_API_KEY --models model-a,model-b
   ```
3. 应用到 Claude Code（自动移除 `ANTHROPIC_BASE_URL` 尾部 `/v1`）：
   ```bash
   ai-client-switch apply --client claude-code --provider anthropic --models claude-sonnet-4-6,claude-haiku-4-5
   ```
4. 生成 Codex 独立片段（不覆盖已有 `config.toml`）、体检与回滚：
   ```bash
   ai-client-switch apply --client codex --provider openrouter --models openai/gpt-4.1-mini --wire-api chat
   ai-client-switch doctor --client workbuddy --online
   ai-client-switch restore --client workbuddy
   ```
