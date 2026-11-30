"""中立厂商预设、模型能力目录与参考定价表。

所有预设均支持通过命令行或自定义配置文件覆盖；参考定价仅用于本地成本估算，
实际结算费用请以对应服务商或官方控制台账单为准。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ModelSpec:
    """单个模型的推荐默认配置与参考定价。"""

    id: str
    name: str
    provider: str
    supports_tool_call: bool = True
    supports_images: bool = False
    supports_reasoning: bool = False
    default_max_output_tokens: int = 8192
    # 参考价格：每百万 tokens 价格（按 currency 计价），None 表示未内置参考价
    input_price_per_m: Optional[float] = None
    output_price_per_m: Optional[float] = None
    currency: str = "CNY"
    notes: str = ""


@dataclass(frozen=True)
class ProviderPreset:
    """API 服务商连接预设。"""

    key: str
    display_name: str
    openai_base_url: str
    anthropic_base_url: Optional[str]
    api_key_env: str
    currency: str
    homepage: str
    default_models: Tuple[str, ...]
    description: str


# 内置服务商预设：按主流官方与聚合服务中立排列，所有端点均支持通过 --base-url 自定义覆盖
PROVIDER_PRESETS: Dict[str, ProviderPreset] = {
    "openai": ProviderPreset(
        key="openai",
        display_name="OpenAI Official",
        openai_base_url="https://api.openai.com/v1",
        anthropic_base_url=None,
        api_key_env="OPENAI_API_KEY",
        currency="USD",
        homepage="https://platform.openai.com",
        default_models=("gpt-4.1", "gpt-4.1-mini"),
        description="OpenAI 官方接口。",
    ),
    "anthropic": ProviderPreset(
        key="anthropic",
        display_name="Anthropic Official",
        openai_base_url="https://api.anthropic.com/v1",
        anthropic_base_url="https://api.anthropic.com",
        api_key_env="ANTHROPIC_API_KEY",
        currency="USD",
        homepage="https://console.anthropic.com",
        default_models=("claude-sonnet-4-6", "claude-haiku-4-5"),
        description="Anthropic 官方 Messages API（适用于 Claude Code）。",
    ),
    "deepseek": ProviderPreset(
        key="deepseek",
        display_name="DeepSeek Official",
        openai_base_url="https://api.deepseek.com/v1",
        anthropic_base_url=None,
        api_key_env="DEEPSEEK_API_KEY",
        currency="CNY",
        homepage="https://platform.deepseek.com",
        default_models=("deepseek-chat", "deepseek-reasoner"),
        description="DeepSeek 官方 OpenAI 兼容接口。",
    ),
    "openrouter": ProviderPreset(
        key="openrouter",
        display_name="OpenRouter",
        openai_base_url="https://openrouter.ai/api/v1",
        anthropic_base_url=None,
        api_key_env="OPENROUTER_API_KEY",
        currency="USD",
        homepage="https://openrouter.ai",
        default_models=("openai/gpt-4.1-mini", "anthropic/claude-3.7-sonnet"),
        description="多模型聚合路由服务。",
    ),
    "relayai": ProviderPreset(
        key="relayai",
        display_name="RelayAI",
        openai_base_url="https://api.relayai.com.cn/v1",
        anthropic_base_url="https://api.relayai.com.cn",
        api_key_env="RELAYAI_API_KEY",
        currency="CNY",
        homepage="https://www.relayai.com.cn",
        default_models=(
            "deepseek-v4-flash",
            "deepseek-v4-pro",
            "qwen3.7-plus",
            "glm-5.2",
        ),
        description="OpenAI / Anthropic 兼容的多模型统一网关预设。",
    ),
}


# 常见模型参考元数据（未在列表中的模型也完全可以直接通过模型 ID 使用）
MODEL_CATALOG: Dict[str, ModelSpec] = {
    "deepseek-v4-flash": ModelSpec(
        id="deepseek-v4-flash",
        name="DeepSeek V4 Flash",
        provider="deepseek",
        supports_reasoning=False,
        input_price_per_m=2.12,
        output_price_per_m=4.24,
        currency="CNY",
        notes="高频日常问答与轻量编码，性价比高",
    ),
    "deepseek-v4-pro": ModelSpec(
        id="deepseek-v4-pro",
        name="DeepSeek V4 Pro",
        provider="deepseek",
        supports_reasoning=True,
        input_price_per_m=6.36,
        output_price_per_m=12.72,
        currency="CNY",
        notes="复杂推理与代码分析",
    ),
    "qwen3.7-flash": ModelSpec(
        id="qwen3.7-flash",
        name="Qwen 3.7 Flash",
        provider="qwen",
        supports_reasoning=False,
        input_price_per_m=0.21,
        output_price_per_m=0.85,
        currency="CNY",
        notes="极低成本批量分类与总结",
    ),
    "qwen3.7-plus": ModelSpec(
        id="qwen3.7-plus",
        name="Qwen 3.7 Plus",
        provider="qwen",
        supports_reasoning=True,
        input_price_per_m=2.12,
        output_price_per_m=8.48,
        currency="CNY",
        notes="均衡型通用与中文任务模型",
    ),
    "qwen3.8-max": ModelSpec(
        id="qwen3.8-max",
        name="Qwen 3.8 Max",
        provider="qwen",
        supports_reasoning=True,
        input_price_per_m=12.72,
        output_price_per_m=38.16,
        currency="CNY",
        notes="旗舰级复杂推理与长文本处理",
    ),
    "glm-5.2": ModelSpec(
        id="glm-5.2",
        name="GLM 5.2",
        provider="zhipu",
        supports_reasoning=False,
        input_price_per_m=2.12,
        output_price_per_m=8.48,
        currency="CNY",
        notes="中文创作与企业 Agent 场景",
    ),
    "k3": ModelSpec(
        id="k3",
        name="Kimi K3",
        provider="moonshot",
        supports_reasoning=False,
        input_price_per_m=21.20,
        output_price_per_m=106.00,
        currency="CNY",
        notes="长文档理解与总结",
    ),
    "kimi-k2.7-code": ModelSpec(
        id="kimi-k2.7-code",
        name="Kimi K2.7 Code",
        provider="moonshot",
        supports_reasoning=True,
        input_price_per_m=21.20,
        output_price_per_m=106.00,
        currency="CNY",
        notes="代码生成与调试",
    ),
    "doubao-seed-2-1-turbo-260628": ModelSpec(
        id="doubao-seed-2-1-turbo-260628",
        name="Doubao Seed 2.1 Turbo",
        provider="bytedance",
        supports_reasoning=False,
        input_price_per_m=3.18,
        output_price_per_m=15.90,
        currency="CNY",
        notes="高速响应办公与对话",
    ),
    "doubao-seed-2-1-pro-260628": ModelSpec(
        id="doubao-seed-2-1-pro-260628",
        name="Doubao Seed 2.1 Pro",
        provider="bytedance",
        supports_reasoning=True,
        input_price_per_m=6.36,
        output_price_per_m=31.80,
        currency="CNY",
        notes="综合推理与工具调用",
    ),
    "claude-sonnet-4-6": ModelSpec(
        id="claude-sonnet-4-6",
        name="Claude Sonnet 4.6",
        provider="anthropic",
        supports_reasoning=True,
        supports_images=True,
        input_price_per_m=3.00,
        output_price_per_m=15.00,
        currency="USD",
        notes="主力编码与 Agent 模型（请确认当前 Key 与协议支持）",
    ),
    "claude-opus-5": ModelSpec(
        id="claude-opus-5",
        name="Claude Opus 5",
        provider="anthropic",
        supports_reasoning=True,
        supports_images=True,
        input_price_per_m=15.00,
        output_price_per_m=75.00,
        currency="USD",
        notes="高复杂度架构设计与推理",
    ),
    "claude-haiku-4-5": ModelSpec(
        id="claude-haiku-4-5",
        name="Claude Haiku 4.5",
        provider="anthropic",
        supports_reasoning=False,
        supports_images=True,
        input_price_per_m=0.80,
        output_price_per_m=4.00,
        currency="USD",
        notes="超低延迟轻量任务",
    ),
    "gpt-5.6-luna": ModelSpec(
        id="gpt-5.6-luna",
        name="GPT 5.6 Luna",
        provider="openai",
        supports_reasoning=True,
        supports_images=False,
        default_max_output_tokens=8192,
        notes="托管路由建议显式配置 maxOutputTokens（如 8192）",
    ),
    "gpt-4.1": ModelSpec(
        id="gpt-4.1",
        name="GPT-4.1",
        provider="openai",
        supports_reasoning=False,
        supports_images=True,
        input_price_per_m=2.00,
        output_price_per_m=8.00,
        currency="USD",
        notes="通用编码与指令遵循",
    ),
    "gpt-4.1-mini": ModelSpec(
        id="gpt-4.1-mini",
        name="GPT-4.1 Mini",
        provider="openai",
        supports_reasoning=False,
        supports_images=True,
        input_price_per_m=0.40,
        output_price_per_m=1.60,
        currency="USD",
        notes="高性价比通用模型",
    ),
    "deepseek-chat": ModelSpec(
        id="deepseek-chat",
        name="DeepSeek Chat",
        provider="deepseek",
        supports_reasoning=False,
        input_price_per_m=2.00,
        output_price_per_m=8.00,
        currency="CNY",
    ),
    "deepseek-reasoner": ModelSpec(
        id="deepseek-reasoner",
        name="DeepSeek Reasoner",
        provider="deepseek",
        supports_reasoning=True,
        input_price_per_m=4.00,
        output_price_per_m=16.00,
        currency="CNY",
    ),
}


def get_preset(name: str) -> ProviderPreset:
    """按名称获取服务商预设。"""
    key = name.strip().lower()
    if key not in PROVIDER_PRESETS:
        supported = ", ".join(sorted(PROVIDER_PRESETS.keys()))
        raise ValueError(f"未知服务商预设 '{name}'，可选值：{supported}")
    return PROVIDER_PRESETS[key]


def get_model_spec(model_id: str) -> ModelSpec:
    """获取模型目录定义；若未内置则回退为安全默认配置。"""
    cleaned = model_id.strip()
    if cleaned in MODEL_CATALOG:
        return MODEL_CATALOG[cleaned]
    return ModelSpec(
        id=cleaned,
        name=cleaned,
        provider="custom",
        supports_tool_call=True,
        supports_images=False,
        supports_reasoning=False,
        default_max_output_tokens=8192,
    )


def list_presets() -> List[ProviderPreset]:
    """返回全部内置预设列表。"""
    return list(PROVIDER_PRESETS.values())
