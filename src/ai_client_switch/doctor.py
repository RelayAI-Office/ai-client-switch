"""客户端配置体检与在线 `/v1/models` 可用性探测（禁止自动重定向以保护凭证）。"""

from __future__ import annotations

import json
import os
import stat
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse

from .clients import (
    default_config_path,
    load_workbuddy_models,
    normalize_anthropic_base_url,
    normalize_openai_base_url,
    redact_url_for_display,
)
from .http_client import open_no_redirect

MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2MB 响应体上限


@dataclass
class DiagnosticItem:
    """单条诊断结果。"""

    level: str  # "ok" | "warn" | "error"
    code: str
    message: str
    hint: str = ""


def fetch_available_models(
    base_url: str,
    api_key: str,
    timeout: float = 15.0,
    allow_insecure_http: bool = False,
) -> List[str]:
    """调用 OpenAI 兼容接口 GET /v1/models（强制禁止自动跟随重定向）。"""
    normalized = normalize_openai_base_url(base_url, allow_insecure_http=allow_insecure_http)
    url = f"{normalized}/models"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": "ai-client-switch/0.1.0",
        },
        method="GET",
    )
    with open_no_redirect(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("上游 /models 响应体超过 2MB 上限")
        payload = json.loads(raw.decode("utf-8"))

    data = payload.get("data", []) if isinstance(payload, dict) else []
    model_ids: List[str] = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            model_ids.append(item["id"])
    return sorted(set(model_ids))


def fetch_anthropic_models(
    base_url: str,
    api_key: str,
    *,
    use_bearer: bool = True,
    timeout: float = 15.0,
    allow_insecure_http: bool = False,
) -> List[str]:
    """按 Anthropic 协议头（anthropic-version + Bearer 或 x-api-key）查询 GET /v1/models。"""
    normalized = normalize_anthropic_base_url(base_url, allow_insecure_http=allow_insecure_http)
    url = f"{normalized}/v1/models"
    headers = {
        "anthropic-version": "2023-06-01",
        "Accept": "application/json",
        "User-Agent": "ai-client-switch/0.1.0",
    }
    if use_bearer:
        headers["Authorization"] = f"Bearer {api_key}"
    else:
        headers["x-api-key"] = api_key

    req = urllib.request.Request(url, headers=headers, method="GET")
    with open_no_redirect(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("上游 Anthropic /v1/models 响应体超过 2MB 上限")
        payload = json.loads(raw.decode("utf-8"))

    data = payload.get("data", []) if isinstance(payload, dict) else []
    return sorted(
        {item["id"] for item in data if isinstance(item, dict) and isinstance(item.get("id"), str)}
    )


def _check_posix_permissions(path: Path) -> Optional[DiagnosticItem]:
    if os.name == "nt" or not path.exists():
        return None
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return DiagnosticItem(
            level="warn",
            code="PERMISSIONS_TOO_OPEN",
            message=f"{path} 权限为 {oct(mode)}，同机其他用户可能可读其中的 API Key。",
            hint=f"建议执行: chmod 600 {path}",
        )
    return None


def diagnose_workbuddy(
    config_path: Optional[Path] = None,
    online: bool = False,
    timeout: float = 15.0,
    allow_insecure_http: bool = False,
) -> List[DiagnosticItem]:
    """诊断 WorkBuddy models.json 常见配置坑。"""
    path = config_path or default_config_path("workbuddy")
    items: List[DiagnosticItem] = []

    if not path.exists():
        return [
            DiagnosticItem(
                level="error",
                code="CONFIG_NOT_FOUND",
                message=f"未找到 WorkBuddy 配置文件：{path}",
                hint="请先运行 `ai-client-switch apply --client workbuddy ...` 生成配置。",
            )
        ]

    perm_warn = _check_posix_permissions(path)
    if perm_warn:
        items.append(perm_warn)

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [
            DiagnosticItem(
                level="error",
                code="INVALID_JSON",
                message=f"配置文件不是合法 JSON：{exc}",
                hint="可使用 `ai-client-switch restore --client workbuddy` 回滚至最近备份。",
            )
        ]

    if isinstance(raw, dict) and isinstance(raw.get("models"), list):
        items.append(
            DiagnosticItem(
                level="warn",
                code="LEGACY_WRAPPER_FORMAT",
                message="检测到旧版 `{ \"models\": [...] }` 结构，WorkBuddy 5.7+ 桌面端保存格式为顶层数组 `[...]`。",
                hint="建议重新执行 `ai-client-switch apply --client workbuddy` 规范化为顶层数组。",
            )
        )

    try:
        models = load_workbuddy_models(path)
    except ValueError as exc:
        return [DiagnosticItem(level="error", code="INVALID_SCHEMA", message=str(exc))]

    if not models:
        items.append(DiagnosticItem("warn", "EMPTY_MODELS", "models.json 中没有任何模型条目。"))
        return items

    seen_keys: Set[tuple[str, str]] = set()
    online_cache: Dict[tuple[str, str], Optional[Set[str]]] = {}

    for idx, entry in enumerate(models):
        model_id = str(entry.get("id", "")).strip()
        url = str(entry.get("url", "")).strip()
        api_key = str(entry.get("apiKey", "")).strip()
        label = model_id or f"index#{idx}"
        safe_url = redact_url_for_display(url)

        if not model_id:
            items.append(DiagnosticItem("error", "MISSING_MODEL_ID", f"第 {idx + 1} 项缺少 id 字段。"))

        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
            items.append(
                DiagnosticItem(
                    "error",
                    "INVALID_URL",
                    f"模型 {label} 的 url 非法或包含 userinfo：{safe_url}",
                    hint="应填写完整的 OpenAI Chat Completions 地址，如 https://api.example.com/v1/chat/completions",
                )
            )
        else:
            if parsed.path.rstrip("/").endswith("/v1/messages"):
                items.append(
                    DiagnosticItem(
                        "error",
                        "WRONG_PROTOCOL_PATH",
                        f"模型 {label} 配置了 /v1/messages，但 WorkBuddy 自定义模型标准路径要求 /v1/chat/completions。",
                        hint="请将 url 改为 .../v1/chat/completions 并保持 useCustomProtocol=false。",
                    )
                )
            elif not parsed.path.rstrip("/").endswith("/chat/completions"):
                items.append(
                    DiagnosticItem(
                        "warn",
                        "INCOMPLETE_CHAT_URL",
                        f"模型 {label} 的 url ({safe_url}) 未以 /chat/completions 结尾。",
                        hint="在 WorkBuddy 中建议显式填写完整地址 .../v1/chat/completions。",
                    )
                )

        if not api_key:
            items.append(DiagnosticItem("error", "EMPTY_API_KEY", f"模型 {label} 的 apiKey 为空。"))

        max_out = entry.get("maxOutputTokens")
        if type(max_out) is not int or max_out <= 0:
            items.append(
                DiagnosticItem(
                    "warn",
                    "MISSING_MAX_OUTPUT_TOKENS",
                    f"模型 {label} 未设置有效的正整数 maxOutputTokens。",
                    hint="部分托管路由在请求缺少 max_tokens 时会返回 HTTP 400，建议显式设置为 8192。",
                )
            )

        if entry.get("useCustomProtocol") is True:
            items.append(
                DiagnosticItem(
                    "warn",
                    "CUSTOM_PROTOCOL_ENABLED",
                    f"模型 {label} 开启了 useCustomProtocol=true（仅跳过 URL 补全，不会自动切换 Anthropic/Gemini 原生协议）。",
                    hint="若使用标准 OpenAI 兼容端点，建议关闭 useCustomProtocol 并填写完整 /v1/chat/completions。",
                )
            )

        pair = (model_id, url)
        if model_id and pair in seen_keys:
            items.append(DiagnosticItem("warn", "DUPLICATE_MODEL", f"存在重复配置：{model_id} @ {safe_url}"))
        seen_keys.add(pair)

        if online and api_key and parsed.scheme in ("http", "https") and parsed.netloc and not parsed.username:
            try:
                norm_base = normalize_openai_base_url(url, allow_insecure_http=allow_insecure_http)
            except ValueError as exc:
                items.append(DiagnosticItem("error", "UNSAFE_ONLINE_URL", f"跳过在线探测 {safe_url}：{exc}"))
                continue
            cache_key = (norm_base, api_key)
            if cache_key not in online_cache:
                try:
                    online_cache[cache_key] = set(
                        fetch_available_models(
                            norm_base,
                            api_key,
                            timeout=timeout,
                            allow_insecure_http=allow_insecure_http,
                        )
                    )
                except Exception as exc:
                    online_cache[cache_key] = None
                    items.append(
                        DiagnosticItem(
                            "error",
                            "ONLINE_PROBE_FAILED",
                            f"无法从 {redact_url_for_display(norm_base)}/models 拉取可用模型列表：{exc}",
                        )
                    )
            available = online_cache.get(cache_key)
            if available is not None and model_id and model_id not in available:
                items.append(
                    DiagnosticItem(
                        "warn",
                        "MODEL_NOT_IN_REMOTE_LIST",
                        f"模型 {model_id} 不在 {redact_url_for_display(norm_base)}/models 返回的可用列表中。",
                        hint="请检查该 API Key 是否已授权该模型，或模型 ID 拼写是否准确。",
                    )
                )

    if not items:
        items.append(
            DiagnosticItem(
                "ok",
                "WORKBUDDY_OK",
                f"WorkBuddy 配置检查通过，共 {len(models)} 个模型条目。",
            )
        )
    return items


def diagnose_claude_code(
    config_path: Optional[Path] = None,
    online: bool = False,
    timeout: float = 15.0,
    allow_insecure_http: bool = False,
) -> List[DiagnosticItem]:
    """诊断 Claude Code settings.json 常见配置坑（在线探测遵循 Anthropic 协议头）。"""
    path = config_path or default_config_path("claude-code")
    items: List[DiagnosticItem] = []

    if not path.exists():
        return [
            DiagnosticItem(
                "error",
                "CONFIG_NOT_FOUND",
                f"未找到 Claude Code 配置文件：{path}",
                hint="请先运行 `ai-client-switch apply --client claude-code ...` 生成配置。",
            )
        ]

    perm_warn = _check_posix_permissions(path)
    if perm_warn:
        items.append(perm_warn)

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [DiagnosticItem("error", "INVALID_JSON", f"配置文件不是合法 JSON：{exc}")]

    if not isinstance(data, dict):
        return [DiagnosticItem("error", "INVALID_SCHEMA", "settings.json 顶层必须是 JSON 对象。")]

    env = data.get("env")
    if not isinstance(env, dict):
        return [DiagnosticItem("warn", "NO_ENV_BLOCK", "settings.json 中未找到 env 配置段。")]

    base_url = str(env.get("ANTHROPIC_BASE_URL", "")).strip()
    auth_token = str(env.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
    api_key = str(env.get("ANTHROPIC_API_KEY") or "").strip()
    token = auth_token or api_key
    use_bearer = bool(auth_token)
    model = str(env.get("ANTHROPIC_MODEL", "")).strip()
    safe_url = redact_url_for_display(base_url) if base_url else "default"

    if base_url:
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
            items.append(DiagnosticItem("error", "INVALID_URL", f"ANTHROPIC_BASE_URL 非法或包含 userinfo：{safe_url}"))
        elif parsed.path.rstrip("/").endswith(("/v1", "/v1/messages")):
            items.append(
                DiagnosticItem(
                    "error",
                    "TRAILING_V1_IN_ANTHROPIC_URL",
                    f"ANTHROPIC_BASE_URL ({safe_url}) 不应以 /v1 或 /v1/messages 结尾，否则会导致双 /v1 404 错误。",
                    hint="请移除尾部 /v1（例如使用 https://api.example.com）。",
                )
            )
    else:
        items.append(DiagnosticItem("warn", "MISSING_BASE_URL", "未配置 ANTHROPIC_BASE_URL（将默认直连官方）。"))

    if not token:
        items.append(DiagnosticItem("error", "MISSING_AUTH_TOKEN", "未配置 ANTHROPIC_AUTH_TOKEN 或 ANTHROPIC_API_KEY。"))

    if online and base_url and token and not any(i.level == "error" for i in items):
        try:
            remote_models = fetch_anthropic_models(
                base_url,
                token,
                use_bearer=use_bearer,
                timeout=timeout,
                allow_insecure_http=allow_insecure_http,
            )
            if model and remote_models and model not in remote_models:
                items.append(
                    DiagnosticItem(
                        "warn",
                        "MODEL_NOT_IN_REMOTE_LIST",
                        f"ANTHROPIC_MODEL ({model}) 未出现在 {safe_url}/v1/models 列表中。",
                    )
                )
        except Exception as exc:
            items.append(
                DiagnosticItem(
                    "warn",
                    "ONLINE_PROBE_SKIPPED_OR_FAILED",
                    f"在线拉取 Anthropic /v1/models 失败（部分兼容网关可能未暴露该列表接口）：{exc}",
                )
            )

    if not items:
        items.append(
            DiagnosticItem(
                "ok",
                "CLAUDE_CODE_OK",
                f"Claude Code 配置检查通过（base_url={safe_url}, model={model or 'default'}）。",
            )
        )
    return items


def diagnostics_to_dicts(items: List[DiagnosticItem]) -> List[Dict[str, Any]]:
    """序列化诊断结果为可 JSON 输出的字典列表。"""
    return [asdict(i) for i in items]
