"""多客户端配置读写、规范化、安全合并、自动备份与一键回滚。

支持的客户端：
- workbuddy: 写入 `$HOME/.workbuddy/models.json`（顶层数组，默认合并保留已有模型）
- claude-code: 写入 `$CLAUDE_CONFIG_DIR/settings.json` 或 `$HOME/.claude/settings.json`
- codex: 默认写入独立 Provider 配置片段（绝不直接覆盖已有 `config.toml`）
- env: 生成标准 `.env.ai-client-switch` 文件（严格转义，拒绝换行/控制字符）
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlparse, urlunparse

from .presets import get_model_spec

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_SECRET_KEY_PATTERN = re.compile(r"(key|token|secret|password|credential|auth)", re.IGNORECASE)
_ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def mask_secret(secret: str) -> str:
    """将 API Key 脱敏展示，避免在终端或日志中泄漏明文。"""
    if not secret:
        return "<empty>"
    if len(secret) <= 8:
        return "***"
    return f"{secret[:4]}***{secret[-4:]}"


def redact_url_for_display(url: str) -> str:
    """对用于终端/报告展示的 URL 进行脱敏（移除 userinfo、query 和 fragment）。"""
    try:
        parsed = urlparse(url.strip())
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
        return urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))
    except Exception:
        return "<invalid-url>"


def validate_http_url(url: str, *, allow_insecure_http: bool = False) -> str:
    """按解析组件严格校验并规范化 API URL。

    安全约束：
    - 拒绝空白字符与控制字符；
    - 拒绝 URL userinfo（username/password）、query 和 fragment；
    - 默认仅允许 https://（仅本机回环 127.0.0.1/localhost/::1 默认放行 http://，其他明文 http 需显式允许）。
    """
    cleaned = (url or "").strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError("非法 API 地址：不能为空或包含空白/控制字符")

    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise ValueError(f"非法 API 地址格式：{exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"非法 API 地址协议 '{parsed.scheme}'：仅允许 https://（或受控 http://）")

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("非法 API 地址：禁止在 URL 中嵌入 username/password")

    if parsed.query or parsed.fragment or parsed.params:
        raise ValueError("非法 API 地址：Base URL 不得包含 query、params 或 fragment")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("非法 API 地址：缺少合法主机名")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"非法 API 端口：{exc}") from exc

    if scheme == "http" and not allow_insecure_http and hostname not in _LOCAL_HOSTS:
        raise ValueError(
            "安全拒绝非本机的明文 http:// 端点（防止 API Key 明文传输）；"
            "若确为受控内网，请显式传入 --allow-insecure-http"
        )

    host_part = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{host_part}:{port}" if port is not None else host_part
    path = parsed.path.rstrip("/")
    return urlunparse((scheme, netloc, path, "", "", ""))


def normalize_chat_completions_url(base_url: str, *, allow_insecure_http: bool = False) -> str:
    """将 Base URL 规范化为完整的 OpenAI Chat Completions 路径。"""
    cleaned = validate_http_url(base_url, allow_insecure_http=allow_insecure_http)
    parsed = urlparse(cleaned)
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        new_path = path
    elif path.endswith("/v1"):
        new_path = f"{path}/chat/completions"
    else:
        new_path = f"{path}/v1/chat/completions"
    return urlunparse((parsed.scheme, parsed.netloc, new_path, "", "", ""))


def normalize_openai_base_url(base_url: str, *, allow_insecure_http: bool = False) -> str:
    """规范化 OpenAI SDK Base URL（以 `/v1` 结尾，保留已有路径前缀）。"""
    cleaned = validate_http_url(base_url, allow_insecure_http=allow_insecure_http)
    parsed = urlparse(cleaned)
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        new_path = path[: -len("/chat/completions")]
    elif path.endswith("/v1"):
        new_path = path
    else:
        new_path = f"{path}/v1"
    return urlunparse((parsed.scheme, parsed.netloc, new_path, "", "", ""))


def normalize_anthropic_base_url(base_url: str, *, allow_insecure_http: bool = False) -> str:
    """规范化 Claude Code 的 ANTHROPIC_BASE_URL（不能以 `/v1` 或 `/v1/messages` 结尾）。"""
    cleaned = validate_http_url(base_url, allow_insecure_http=allow_insecure_http)
    parsed = urlparse(cleaned)
    path = parsed.path.rstrip("/")
    for suffix in ("/v1/messages", "/v1/chat/completions", "/v1"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    return urlunparse((parsed.scheme, parsed.netloc, path.rstrip("/"), "", "", ""))


def default_config_path(client: str, home_dir: Optional[Path] = None) -> Path:
    """返回各客户端的默认配置文件路径（尊重 CLAUDE_CONFIG_DIR / CODEX_HOME）。"""
    home = home_dir or Path.home()
    key = client.strip().lower()
    if key == "workbuddy":
        return home / ".workbuddy" / "models.json"
    if key == "claude-code":
        custom_dir = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        base = Path(custom_dir) if (custom_dir and home_dir is None) else (home / ".claude")
        return base / "settings.json"
    if key == "codex":
        # P0 安全边界：默认写入独立片段文件，绝不直接覆写用户现有的 config.toml
        custom_codex = os.environ.get("CODEX_HOME", "").strip()
        base = Path(custom_codex) if (custom_codex and home_dir is None) else (home / ".codex")
        return base / "ai-client-switch.provider.toml"
    if key == "env":
        return Path.cwd() / ".env.ai-client-switch"
    raise ValueError(f"不支持的客户端 '{client}'，可选：workbuddy, claude-code, codex, env")


def _restrict_file_permissions(path: Path) -> None:
    """在 POSIX 系统上将含 API Key 的配置文件权限收紧为 0600。"""
    if os.name != "nt":
        os.chmod(path, 0o600)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """先在同目录以受限权限创建临时文件，刷盘后原子替换目标文件。"""
    if path.exists() and path.is_symlink():
        raise ValueError(f"拒绝写入符号链接目标：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        _restrict_file_permissions(path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _exclusive_create_text(path: Path, text: str) -> None:
    """使用内核级 O_CREAT | O_EXCL 独占创建文件，彻底消除检查与写入之间的 TOCTOU 覆盖竞态。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(path), flags, 0o600)
    except FileExistsError as exc:
        raise ValueError(
            f"安全拦截：目标文件 {path} 已存在，拒绝在未传 --replace 时覆盖既有配置。"
        ) from exc
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def create_timestamp_backup(path: Path) -> Optional[Path]:
    """若目标文件存在，先以受限权限原子创建带时间戳的备份副本。"""
    if not path.exists():
        return None
    if path.is_symlink():
        raise ValueError(f"拒绝备份符号链接目标：{path}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = path.with_name(f"{path.name}.bak.{stamp}")
    data = path.read_bytes()
    _atomic_write_bytes(backup, data)
    return backup


def list_backups(path: Path) -> List[Path]:
    """按从新到旧列出某配置文件的历史非符号链接备份。"""
    if not path.parent.exists():
        return []
    prefix = f"{path.name}.bak."
    backups = [
        p for p in path.parent.iterdir()
        if not p.is_symlink() and p.is_file() and p.name.startswith(prefix)
    ]
    backups.sort(key=lambda p: p.name, reverse=True)
    return backups


def restore_latest_backup(path: Path) -> Path:
    """回滚目标文件到最新一份非符号链接时间戳备份。"""
    if path.exists() and path.is_symlink():
        raise ValueError(f"拒绝向符号链接回滚配置：{path}")
    backups = list_backups(path)
    if not backups:
        raise FileNotFoundError(f"未找到 {path} 的任何历史备份文件")
    latest = backups[0]
    if latest.is_symlink():
        raise ValueError(f"拒绝读取符号链接备份：{latest}")
    content = latest.read_bytes()
    _atomic_write_bytes(path, content)
    return latest


def _redact_mapping_secrets(mapping: Dict[str, Any]) -> Dict[str, Any]:
    """递归脱敏预览字典中所有疑似密钥字段，避免 --dry-run 泄漏用户既有其他凭证。"""
    result: Dict[str, Any] = {}
    for k, v in mapping.items():
        if isinstance(v, dict):
            result[k] = _redact_mapping_secrets(v)
        elif isinstance(v, list):
            result[k] = [
                _redact_mapping_secrets(item) if isinstance(item, dict) else item
                for item in v
            ]
        elif isinstance(v, str) and _SECRET_KEY_PATTERN.search(str(k)):
            result[k] = mask_secret(v)
        else:
            result[k] = v
    return result


@dataclass
class ApplyResult:
    """配置应用结果摘要。"""

    client: str
    config_path: Path
    backup_path: Optional[Path]
    models_written: List[str]
    dry_run: bool
    preview: str
    warnings: List[str]


def build_workbuddy_entries(
    model_ids: Sequence[str],
    base_url: str,
    api_key: str,
    max_output_tokens: Optional[int] = None,
    allow_insecure_http: bool = False,
) -> List[Dict[str, Any]]:
    """构建符合 WorkBuddy 5.7+ 顶层数组规范的模型条目列表。"""
    if max_output_tokens is not None and max_output_tokens <= 0:
        raise ValueError("max_output_tokens 必须为正整数")
    chat_url = normalize_chat_completions_url(base_url, allow_insecure_http=allow_insecure_http)
    entries: List[Dict[str, Any]] = []
    seen = set()
    for raw_id in model_ids:
        model_id = raw_id.strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        spec = get_model_spec(model_id)
        entries.append(
            {
                "id": spec.id,
                "name": spec.name,
                "vendor": "Custom",
                "url": chat_url,
                "apiKey": api_key,
                "maxOutputTokens": max_output_tokens or spec.default_max_output_tokens,
                "supportsToolCall": spec.supports_tool_call,
                "supportsImages": spec.supports_images,
                "supportsReasoning": spec.supports_reasoning,
                "useCustomProtocol": False,
            }
        )
    if not entries:
        raise ValueError("至少需要提供一个有效的模型 ID")
    return entries


def load_workbuddy_models(path: Path) -> List[Dict[str, Any]]:
    """读取已有 WorkBuddy models.json，严格校验条目结构。"""
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict) and isinstance(raw.get("models"), list):
        items = raw["models"]
    else:
        raise ValueError(f"{path} 格式非法：期望 JSON 数组或包含 'models' 数组的对象")

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"{path} 第 {idx + 1} 项不是 JSON 对象，拒绝静默丢弃")
    return items


def apply_workbuddy(
    model_ids: Sequence[str],
    base_url: str,
    api_key: str,
    config_path: Optional[Path] = None,
    replace: bool = False,
    max_output_tokens: Optional[int] = None,
    allow_insecure_http: bool = False,
    dry_run: bool = False,
) -> ApplyResult:
    """将模型写入 WorkBuddy 的 models.json（默认合并保留已有自定义模型）。"""
    path = config_path or default_config_path("workbuddy")
    new_entries = build_workbuddy_entries(
        model_ids=model_ids,
        base_url=base_url,
        api_key=api_key,
        max_output_tokens=max_output_tokens,
        allow_insecure_http=allow_insecure_http,
    )
    existing = [] if replace else load_workbuddy_models(path)

    new_keys = {(item["id"], item["url"]) for item in new_entries}
    preserved = [
        item for item in existing
        if (item.get("id"), item.get("url")) not in new_keys
    ]
    merged = new_entries + preserved

    warnings: List[str] = []
    if path.exists():
        raw_loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw_loaded, dict) and set(raw_loaded.keys()) - {"models"}:
            extra_keys = sorted(set(raw_loaded.keys()) - {"models"})
            warnings.append(
                f"原文件为旧版包装格式，转换顶层数组时未保留额外顶层字段：{', '.join(extra_keys)}（原文件已完整备份）。"
            )

    for item in new_entries:
        if item["id"].startswith("claude-"):
            warnings.append(
                f"模型 {item['id']} 已写入 OpenAI Chat Completions 渠道；请确认你的网关与 Key 支持通过 /v1/chat/completions 调用该模型。"
            )

    redacted = [_redact_mapping_secrets(item) for item in new_entries]
    preview = json.dumps(
        {
            "action": "replace" if replace else "merge",
            "preserved_existing_count": len(preserved),
            "written_entries_redacted": redacted,
        },
        ensure_ascii=False,
        indent=2,
    )

    backup_path: Optional[Path] = None
    if not dry_run:
        backup_path = create_timestamp_backup(path)
        _atomic_write_text(path, json.dumps(merged, ensure_ascii=False, indent=2) + "\n")

    return ApplyResult(
        client="workbuddy",
        config_path=path,
        backup_path=backup_path,
        models_written=[e["id"] for e in new_entries],
        dry_run=dry_run,
        preview=preview,
        warnings=warnings,
    )


def apply_claude_code(
    model_ids: Sequence[str],
    base_url: str,
    api_key: str,
    config_path: Optional[Path] = None,
    allow_insecure_http: bool = False,
    dry_run: bool = False,
) -> ApplyResult:
    """将 ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_MODEL 合并到 Claude Code settings.json。"""
    path = config_path or default_config_path("claude-code")
    anthropic_url = normalize_anthropic_base_url(base_url, allow_insecure_http=allow_insecure_http)
    cleaned_models = [m.strip() for m in model_ids if m.strip()]
    primary_model = cleaned_models[0] if cleaned_models else "claude-sonnet-4-6"

    existing: Dict[str, Any] = {}
    if path.exists():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"{path} 格式非法：期望顶层 JSON 对象")
        existing = loaded

    raw_env = existing.get("env")
    if raw_env is not None and not isinstance(raw_env, dict):
        raise ValueError(f"{path} 中的 'env' 字段不是 JSON 对象")
    env_block = dict(raw_env or {})

    managed_updates: Dict[str, str] = {
        "ANTHROPIC_BASE_URL": anthropic_url,
        "ANTHROPIC_AUTH_TOKEN": api_key,
        "ANTHROPIC_MODEL": primary_model,
    }
    if len(cleaned_models) >= 2:
        managed_updates["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = cleaned_models[1]

    env_block.update(managed_updates)
    updated = {**existing, "env": env_block}

    warnings: List[str] = []
    if base_url.rstrip("/").endswith(("/v1", "/v1/messages")):
        warnings.append(
            f"已自动规范化 ANTHROPIC_BASE_URL -> {anthropic_url}（Claude Code 会自动拼接 /v1/messages）。"
        )
    if "ANTHROPIC_API_KEY" in env_block:
        warnings.append("检测到已有 ANTHROPIC_API_KEY，与新写入的 ANTHROPIC_AUTH_TOKEN 并存时请留意客户端鉴权优先级。")

    # 预览仅输出受控变更并脱敏所有密钥，不打印用户原有其他环境变量或插件配置
    preview = json.dumps(
        {"managed_env_updates_redacted": _redact_mapping_secrets(managed_updates)},
        ensure_ascii=False,
        indent=2,
    )

    backup_path: Optional[Path] = None
    if not dry_run:
        backup_path = create_timestamp_backup(path)
        _atomic_write_text(path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n")

    return ApplyResult(
        client="claude-code",
        config_path=path,
        backup_path=backup_path,
        models_written=cleaned_models or [primary_model],
        dry_run=dry_run,
        preview=preview,
        warnings=warnings,
    )


def _toml_quote(value: str) -> str:
    """将字符串安全转义为合法 TOML 基本字符串（拒绝控制字符与 DEL 0x7F）。"""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("TOML 配置值不得包含换行符或控制字符")
    return json.dumps(value, ensure_ascii=False)


def build_codex_toml_snippet(
    provider_name: str,
    model_id: str,
    base_url: str,
    api_key_env: str,
    wire_api: str = "responses",
    allow_insecure_http: bool = False,
) -> str:
    """生成 Codex CLI 兼容的自定义 Provider TOML 配置片段（不落盘明文 Key）。"""
    if wire_api not in ("responses", "chat"):
        raise ValueError("Codex wire_api 仅支持 'responses' 或 'chat'")
    if not _ENV_NAME_PATTERN.match(api_key_env):
        raise ValueError(f"非法环境变量名：{api_key_env!r}")

    safe_provider = re.sub(r"[^a-z0-9_-]", "_", provider_name.strip().lower()).strip("_-")
    if not safe_provider:
        safe_provider = "custom_provider"
    # Codex 保留了内置 provider ID 'openai'，避免覆盖内建定义
    if safe_provider == "openai":
        safe_provider = "openai_custom"

    openai_url = normalize_openai_base_url(base_url, allow_insecure_http=allow_insecure_http)
    return (
        f"# Generated snippet by ai-client-switch (merge into ~/.codex/config.toml manually)\n"
        f"model = {_toml_quote(model_id)}\n"
        f"model_provider = {_toml_quote(safe_provider)}\n\n"
        f"[model_providers.{safe_provider}]\n"
        f"name = {_toml_quote(provider_name)}\n"
        f"base_url = {_toml_quote(openai_url)}\n"
        f"env_key = {_toml_quote(api_key_env)}\n"
        f"wire_api = {_toml_quote(wire_api)}\n"
    )


def apply_codex(
    model_ids: Sequence[str],
    base_url: str,
    provider_name: str,
    api_key_env: str,
    config_path: Optional[Path] = None,
    wire_api: str = "responses",
    replace: bool = False,
    allow_insecure_http: bool = False,
    dry_run: bool = False,
) -> ApplyResult:
    """生成 Codex CLI 自定义 Provider TOML 片段。

    P0 安全保护：
    - 默认写入独立片段文件 `ai-client-switch.provider.toml`，不触碰用户原有 `config.toml`；
    - 若用户显式指向已存在的 `config.toml` 且未传 `--replace`，直接拒绝覆盖以防丢失既有 MCP/插件/项目配置。
    """
    cleaned_models = [m.strip() for m in model_ids if m.strip()]
    if not cleaned_models:
        raise ValueError("至少需要提供一个模型 ID")
    model_id = cleaned_models[0]

    path = config_path or default_config_path("codex")
    canonical_default_snippet = default_config_path("codex")
    normalized_name = path.name.rstrip(". ").lower()

    is_same_as_snippet = False
    try:
        is_same_as_snippet = path.exists() and canonical_default_snippet.exists() and os.path.samefile(
            path, canonical_default_snippet
        )
    except OSError:
        is_same_as_snippet = False

    if not replace and not dry_run:
        sibling_config = path.with_name("config.toml")
        if normalized_name == "config.toml" and (path.exists() or sibling_config.exists()):
            raise ValueError(
                f"安全拦截：检测到目标或同目录已存在 config.toml ({path})。为防止丢失既有 Codex MCP、插件与项目配置，"
                f"默认仅允许写入专属片段 ai-client-switch.provider.toml；若确认替换请显式传入 --replace。"
            )
        if path.exists() and not is_same_as_snippet:
            raise ValueError(
                f"安全拦截：目标文件 {path} 已存在。为防止丢失既有 Codex MCP、插件与项目配置，"
                f"默认仅允许覆写专属片段 ai-client-switch.provider.toml；若确认替换现有文件请显式传入 --replace。"
            )

    snippet = build_codex_toml_snippet(
        provider_name=provider_name,
        model_id=model_id,
        base_url=base_url,
        api_key_env=api_key_env,
        wire_api=wire_api,
        allow_insecure_http=allow_insecure_http,
    )
    warnings = [
        f"Codex 片段通过环境变量 {api_key_env} 引用密钥，未向磁盘写入明文 API Key。",
        "请将生成的片段按需合并到你的 ~/.codex/config.toml 中，避免破坏已有 MCP/插件配置。",
    ]
    if provider_name.strip().lower() == "openai":
        warnings.append("Codex 保留了内置 provider 'openai'，已自动改用自定义段名 [model_providers.openai_custom]。")

    backup_path: Optional[Path] = None
    if not dry_run:
        if replace or is_same_as_snippet:
            backup_path = create_timestamp_backup(path)
            _atomic_write_text(path, snippet)
        else:
            # 非专属片段且未显式 --replace：强制使用 O_CREAT | O_EXCL 独占新建，根除 TOCTOU 覆盖风险
            _exclusive_create_text(path, snippet)

    return ApplyResult(
        client="codex",
        config_path=path,
        backup_path=backup_path,
        models_written=[model_id],
        dry_run=dry_run,
        preview=snippet,
        warnings=warnings,
    )


def _dotenv_quote(value: str) -> str:
    """使用兼容 python-dotenv 的标准双引号转义，转义 $ 防止变量展开，拒绝换行与控制字符（含 DEL）。"""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(".env 配置值不得包含换行符或控制字符")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


def apply_env(
    model_ids: Sequence[str],
    base_url: str,
    api_key: str,
    config_path: Optional[Path] = None,
    allow_insecure_http: bool = False,
    dry_run: bool = False,
) -> ApplyResult:
    """生成标准 OpenAI / Anthropic 兼容 `.env` 文件，适用于 Python / Node SDK 与各类 Agent 框架。"""
    path = config_path or default_config_path("env")
    openai_url = normalize_openai_base_url(base_url, allow_insecure_http=allow_insecure_http)
    anthropic_url = normalize_anthropic_base_url(base_url, allow_insecure_http=allow_insecure_http)
    cleaned_models = [m.strip() for m in model_ids if m.strip()]
    primary_model = cleaned_models[0] if cleaned_models else "deepseek-v4-flash"

    lines = [
        "# Generated by ai-client-switch (do NOT commit this file to git)",
        f"OPENAI_BASE_URL={_dotenv_quote(openai_url)}",
        f"OPENAI_API_KEY={_dotenv_quote(api_key)}",
        f"ANTHROPIC_BASE_URL={_dotenv_quote(anthropic_url)}",
        f"ANTHROPIC_API_KEY={_dotenv_quote(api_key)}",
        f"AI_DEFAULT_MODEL={_dotenv_quote(primary_model)}",
    ]
    redacted_lines = [
        "# Generated by ai-client-switch (preview - secrets redacted)",
        f"OPENAI_BASE_URL={_dotenv_quote(openai_url)}",
        f"OPENAI_API_KEY={_dotenv_quote(mask_secret(api_key))}",
        f"ANTHROPIC_BASE_URL={_dotenv_quote(anthropic_url)}",
        f"ANTHROPIC_API_KEY={_dotenv_quote(mask_secret(api_key))}",
        f"AI_DEFAULT_MODEL={_dotenv_quote(primary_model)}",
    ]
    content = "\n".join(lines) + "\n"
    preview = "\n".join(redacted_lines) + "\n"

    backup_path: Optional[Path] = None
    if not dry_run:
        backup_path = create_timestamp_backup(path)
        _atomic_write_text(path, content)

    return ApplyResult(
        client="env",
        config_path=path,
        backup_path=backup_path,
        models_written=[primary_model],
        dry_run=dry_run,
        preview=preview,
        warnings=["请确保 `.gitignore` 已忽略 `.env.*` 和 `*.bak.*`，切勿将含真实 API Key 的文件提交到 Git。"],
    )
