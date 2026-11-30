---
name: cost-estimator
description: 使用 ai-client-switch 离线估算多模型 Token 成本，或分析本地用量 CSV 的跨模型省钱空间
version: 1.0.0
tags: [llm, cost, pricing, csv]
---

# Cost Estimator Skill

无需联网、无需 API Key，离线测算不同模型在相同 Token 用量下的参考成本，或导入历史用量 CSV 分析切模型后的预计支出。

## 使用方式

1. 对比固定 Token 量在各模型的参考成本：
   ```bash
   ai-client-switch cost --input-tokens 1000000 --output-tokens 200000
   ```
2. 导入本地用量 CSV 分析历史分布与替代方案参考费用：
   ```bash
   ai-client-switch cost --csv ./usage.csv --models qwen3.7-flash,deepseek-v4-flash,deepseek-v4-pro
   ```

## 注意

内置价格表为参考估算值，不替代任何厂商或网关控制台的正式结算账单。
