---
name: model-compare
description: 使用 ai-client-switch 并行对比 2-6 个 OpenAI 兼容模型，输出 TTFT、总耗时、Token 与参考成本报告
version: 1.0.0
tags: [llm, benchmark, compare, ttft]
---

# Model Compare Skill

使用 `ai-client-switch compare` 并行对比多个兼容模型在相同提示词下的输出质量、首 Token 延迟（TTFT）、总耗时与参考费用。

## 使用方式

```bash
ai-client-switch compare \
  --base-url https://api.example.com/v1 \
  --api-key-env MY_API_KEY \
  --models model-a,model-b \
  --prompt "请写一个 Python 幂等重试装饰器" \
  --html compare-report.html \
  --markdown compare-report.md
```

也支持直接使用内置预设（如 `--provider deepseek`、`--provider openrouter`、`--provider relayai`）。

## 说明

- 单次限制 2–6 个不同模型，强制禁止 HTTP 自动重定向。
- 导出的 HTML 报告采用 `html.escape` + CSP 头防 XSS；Markdown 报告采用动态长度代码围栏封装不可信内容。
