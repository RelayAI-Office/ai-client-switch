"""ai-client-switch 命令行入口。"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Optional, Sequence
from urllib.parse import urlparse

from . import __version__
from .clients import (
    apply_claude_code,
    apply_codex,
    apply_env,
    apply_workbuddy,
    default_config_path,
    redact_url_for_display,
    restore_latest_backup,
    validate_http_url,
)
from .compare import (
    compare_models,
    render_html_report,
    render_markdown_report,
    results_to_dicts,
)
from .cost import analyze_usage_csv, estimate_for_models, list_priced_models
from .doctor import (
    diagnose_claude_code,
    diagnose_workbuddy,
    diagnostics_to_dicts,
    fetch_available_models,
)
from .presets import get_preset, list_presets


def _validate_positive_timeout(timeout: float) -> float:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("--timeout 必须为正有限数值")
    return timeout


def _resolve_base_url_and_key(
    provider: Optional[str],
    base_url: Optional[str],
    api_key: Optional[str],
    api_key_env: Optional[str],
    protocol: str = "openai",
    require_key: bool = True,
    allow_insecure_http: bool = False,
) -> tuple[str, str, str, str]:
    """解析最终 (provider_name, base_url, api_key, key_env_name)，防止预设凭证误发到异源自定义 URL。"""
    preset = get_preset(provider) if provider else None

    if preset and protocol == "openai" and preset.key == "anthropic" and not base_url:
        raise ValueError(
            "Anthropic 官方预设使用原生 Messages API，不支持直接作为 OpenAI Chat Completions 端点；"
            "请使用 --client claude-code，或通过 --base-url 指定兼容网关。"
        )

    preset_url = None
    if preset:
        preset_url = (
            preset.anthropic_base_url
            if (protocol == "anthropic" and preset.anthropic_base_url)
            else preset.openai_base_url
        )

    resolved_url = base_url or preset_url
    if not resolved_url:
        raise ValueError("必须指定 --provider 预设或自定义 --base-url")

    resolved_url = validate_http_url(resolved_url, allow_insecure_http=allow_insecure_http)

    # 防呆保护：当同时传了 --provider 和不同源（scheme/host/port）的 --base-url 时，不允许隐式沿用原预设的 API Key 环境变量
    if preset and base_url and not api_key and not api_key_env:
        p1 = urlparse(preset_url or "")
        p2 = urlparse(resolved_url)
        origin1 = (
            p1.scheme.lower(),
            (p1.hostname or "").lower(),
            p1.port if p1.port is not None else (443 if p1.scheme.lower() == "https" else 80),
        )
        origin2 = (
            p2.scheme.lower(),
            (p2.hostname or "").lower(),
            p2.port if p2.port is not None else (443 if p2.scheme.lower() == "https" else 80),
        )
        if origin1 != origin2:
            raise ValueError(
                f"安全拦截：自定义 --base-url 来源 ({origin2[0]}://{origin2[1]}:{origin2[2]}) 与预设 {preset.key} 不一致；"
                f"为避免误将 {preset.api_key_env} 发往其他协议/主机/端口，请显式指定 --api-key-env 或 --api-key。"
            )

    env_name = api_key_env or (preset.api_key_env if preset else "OPENAI_API_KEY")
    resolved_key = api_key or os.environ.get(env_name, "").strip()
    if require_key and not resolved_key:
        raise ValueError(f"未检测到 API Key：请设置环境变量 {env_name} 或传入 --api-key")

    provider_label = preset.key if preset else "custom"
    return provider_label, resolved_url, resolved_key, env_name


def _cmd_presets(args: argparse.Namespace) -> int:
    presets = list_presets()
    if args.json:
        print(json.dumps([asdict(p) for p in presets], ensure_ascii=False, indent=2))
        return 0
    for p in presets:
        print(f"- {p.key:<12} | {p.display_name}")
        print(f"    OpenAI URL   : {p.openai_base_url}")
        if p.anthropic_base_url:
            print(f"    Anthropic URL: {p.anthropic_base_url}")
        print(f"    Env Var      : {p.api_key_env}")
        print(f"    Defaults     : {', '.join(p.default_models)}")
        print(f"    Desc         : {p.description}")
    return 0


def _cmd_apply(args: argparse.Namespace) -> int:
    client = args.client.lower()
    protocol = "anthropic" if client == "claude-code" else "openai"
    require_key = client != "codex"

    if args.max_output_tokens is not None and args.max_output_tokens <= 0:
        raise ValueError("--max-output-tokens 必须为正整数")

    provider_name, resolved_url, resolved_key, env_name = _resolve_base_url_and_key(
        provider=args.provider,
        base_url=args.base_url,
        api_key=args.api_key,
        api_key_env=args.api_key_env,
        protocol=protocol,
        require_key=require_key,
        allow_insecure_http=args.allow_insecure_http,
    )

    if args.models:
        models = [m.strip() for m in args.models.split(",") if m.strip()]
    elif args.provider:
        models = list(get_preset(args.provider).default_models)
    else:
        raise ValueError("使用自定义 --base-url 时必须通过 --models 指定至少一个模型 ID")

    config_path = Path(args.config) if args.config else None

    if client == "workbuddy":
        res = apply_workbuddy(
            model_ids=models,
            base_url=resolved_url,
            api_key=resolved_key,
            config_path=config_path,
            replace=args.replace,
            max_output_tokens=args.max_output_tokens,
            allow_insecure_http=args.allow_insecure_http,
            dry_run=args.dry_run,
        )
    elif client == "claude-code":
        res = apply_claude_code(
            model_ids=models,
            base_url=resolved_url,
            api_key=resolved_key,
            config_path=config_path,
            allow_insecure_http=args.allow_insecure_http,
            dry_run=args.dry_run,
        )
    elif client == "codex":
        res = apply_codex(
            model_ids=models,
            base_url=resolved_url,
            provider_name=provider_name,
            api_key_env=env_name,
            config_path=config_path,
            wire_api=args.wire_api,
            replace=args.replace,
            allow_insecure_http=args.allow_insecure_http,
            dry_run=args.dry_run,
        )
    elif client == "env":
        res = apply_env(
            model_ids=models,
            base_url=resolved_url,
            api_key=resolved_key,
            config_path=config_path,
            allow_insecure_http=args.allow_insecure_http,
            dry_run=args.dry_run,
        )
    else:
        raise ValueError(f"不支持的客户端：{client}")

    if args.json:
        print(
            json.dumps(
                {
                    "client": res.client,
                    "config_path": str(res.config_path),
                    "backup_path": str(res.backup_path) if res.backup_path else None,
                    "models_written": res.models_written,
                    "dry_run": res.dry_run,
                    "warnings": res.warnings,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    mode = "[DRY-RUN] " if res.dry_run else ""
    print(f"{mode}客户端 {res.client} 配置已处理：{res.config_path}")
    if res.backup_path:
        print(f"原配置已备份至：{res.backup_path}")
    print(f"写入模型：{', '.join(res.models_written)}")
    for w in res.warnings:
        print(f"[提示] {w}")
    if res.dry_run:
        print("\n--- 受控变更预览（密钥已脱敏）---")
        print(res.preview)
    elif res.client == "workbuddy":
        print("请从系统托盘完全退出并重新打开 WorkBuddy 以生效。")
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    path = Path(args.config) if args.config else default_config_path(args.client)
    restored_from = restore_latest_backup(path)
    if args.json:
        print(json.dumps({"config_path": str(path), "restored_from": str(restored_from)}, ensure_ascii=False))
    else:
        print(f"已将 {path} 回滚至备份：{restored_from}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    _validate_positive_timeout(args.timeout)
    client = args.client.lower()
    path = Path(args.config) if args.config else None
    if client == "workbuddy":
        items = diagnose_workbuddy(
            config_path=path,
            online=args.online,
            timeout=args.timeout,
            allow_insecure_http=args.allow_insecure_http,
        )
    elif client == "claude-code":
        items = diagnose_claude_code(
            config_path=path,
            online=args.online,
            timeout=args.timeout,
            allow_insecure_http=args.allow_insecure_http,
        )
    else:
        raise ValueError("doctor 当前支持客户端：workbuddy, claude-code")

    has_error = any(i.level == "error" for i in items)
    if args.json:
        print(
            json.dumps(
                {"client": client, "ok": not has_error, "items": diagnostics_to_dicts(items)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if has_error else 0

    for item in items:
        prefix = {"ok": "[OK]", "warn": "[WARN]", "error": "[ERROR]"}.get(item.level, "[INFO]")
        print(f"{prefix} {item.code}: {item.message}")
        if item.hint:
            print(f"       -> {item.hint}")
    return 1 if has_error else 0


def _cmd_models(args: argparse.Namespace) -> int:
    _validate_positive_timeout(args.timeout)
    _, resolved_url, resolved_key, _ = _resolve_base_url_and_key(
        provider=args.provider,
        base_url=args.base_url,
        api_key=args.api_key,
        api_key_env=args.api_key_env,
        protocol="openai",
        require_key=True,
        allow_insecure_http=args.allow_insecure_http,
    )
    remote = fetch_available_models(
        resolved_url,
        resolved_key,
        timeout=args.timeout,
        allow_insecure_http=args.allow_insecure_http,
    )
    if args.filter:
        needle = args.filter.lower()
        remote = [m for m in remote if needle in m.lower()]
    safe_url = redact_url_for_display(resolved_url)
    if args.json:
        print(json.dumps({"base_url": safe_url, "count": len(remote), "models": remote}, ensure_ascii=False, indent=2))
        return 0
    print(f"共找到 {len(remote)} 个可用模型（{safe_url}）：")
    for m in remote:
        print(f"  - {m}")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    _validate_positive_timeout(args.timeout)
    if args.max_tokens <= 0:
        raise ValueError("--max-tokens 必须为正整数")

    _, resolved_url, resolved_key, _ = _resolve_base_url_and_key(
        provider=args.provider,
        base_url=args.base_url,
        api_key=args.api_key,
        api_key_env=args.api_key_env,
        protocol="openai",
        require_key=True,
        allow_insecure_http=args.allow_insecure_http,
    )
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    results = compare_models(
        base_url=resolved_url,
        api_key=resolved_key,
        models=models,
        prompt=args.prompt,
        max_tokens=args.max_tokens,
        stream=not args.no_stream,
        timeout=args.timeout,
        allow_insecure_http=args.allow_insecure_http,
    )

    if args.html:
        Path(args.html).write_text(render_html_report(results, args.prompt), encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(render_markdown_report(results, args.prompt), encoding="utf-8")

    succeeded = sum(1 for r in results if not r.error)
    failed = len(results) - succeeded
    exit_code = 1 if (succeeded == 0 or (args.strict and failed > 0)) else 0

    if args.json:
        print(
            json.dumps(
                {
                    "ok": exit_code == 0,
                    "succeeded": succeeded,
                    "failed": failed,
                    "prompt": args.prompt,
                    "results": results_to_dicts(results),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return exit_code

    print(render_markdown_report(results, args.prompt))
    if args.html:
        print(f"HTML 报告已保存至：{args.html}")
    if args.markdown:
        print(f"Markdown 报告已保存至：{args.markdown}")
    return exit_code


def _cmd_cost(args: argparse.Namespace) -> int:
    if args.csv:
        sim = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else None
        summary = analyze_usage_csv(Path(args.csv), simulate_models=sim)
        if args.json:
            print(json.dumps(asdict(summary), ensure_ascii=False, indent=2))
            return 0
        print(
            f"已分析 {summary.total_rows} 条记录 | 总输入 {summary.total_input_tokens:,} tokens | 总输出 {summary.total_output_tokens:,} tokens"
        )
        print("\n按模型统计（内置参考价估算，不同平台和币种不可直接混比）：")
        for m, st in summary.by_model.items():
            print(
                f"  - {m}: {st['requests']} 次 | in={st['input_tokens']:,} | out={st['output_tokens']:,} | est={st['estimated_cost']} {st['currency']}"
            )
        print("\n同流量切换到候选模型参考成本：")
        for alt in summary.simulated_alternatives:
            print(f"  - {alt['model']}: {alt['estimated_cost']} {alt['currency']}")
        return 0

    models = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else list_priced_models()
    estimates = estimate_for_models(models, args.input_tokens, args.output_tokens)
    if args.json:
        print(json.dumps([asdict(e) for e in estimates], ensure_ascii=False, indent=2))
        return 0
    print(f"输入 {args.input_tokens:,} tokens + 输出 {args.output_tokens:,} tokens 参考成本（按模型 ID 内置参考价）：")
    for e in estimates:
        cost_str = f"{e.estimated_cost:.6f} {e.currency}" if e.estimated_cost is not None else "N/A"
        print(f"  - {e.model:<32} {cost_str}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """构建主命令行解析器。"""
    parser = argparse.ArgumentParser(
        prog="ai-client-switch",
        description="零依赖多客户端 AI 模型配置切换、诊断、并行对比与成本测算 CLI。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_presets = sub.add_parser("presets", help="列出内置服务商预设（OpenAI / Anthropic / DeepSeek / OpenRouter / RelayAI）")
    p_presets.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_presets.set_defaults(func=_cmd_presets)

    p_apply = sub.add_parser("apply", help="向指定客户端写入/合并模型配置（自动备份）")
    p_apply.add_argument("--client", required=True, choices=["workbuddy", "claude-code", "codex", "env"], help="目标客户端")
    p_apply.add_argument("--provider", help="内置服务商预设名（openai, anthropic, deepseek, openrouter, relayai）")
    p_apply.add_argument("--base-url", help="自定义 API Base URL")
    p_apply.add_argument("--api-key", help="API Key（推荐优先通过环境变量传入，避免留在命令历史中）")
    p_apply.add_argument("--api-key-env", help="读取 API Key 的环境变量名")
    p_apply.add_argument("--models", help="逗号分隔的模型 ID 列表，省略则使用 preset 默认推荐列表")
    p_apply.add_argument("--config", help="自定义目标配置文件路径（覆盖默认路径）")
    p_apply.add_argument("--max-output-tokens", type=int, help="覆盖 WorkBuddy 的 maxOutputTokens（默认 8192）")
    p_apply.add_argument("--wire-api", choices=["responses", "chat"], default="responses", help="Codex Provider wire_api（默认 responses）")
    p_apply.add_argument("--replace", action="store_true", help="显式允许替换既有 WorkBuddy 列表或 Codex config.toml")
    p_apply.add_argument("--allow-insecure-http", action="store_true", help="允许非本机明文 http:// 端点（仅限受控内网）")
    p_apply.add_argument("--dry-run", action="store_true", help="仅预览本次受控变更（密钥已脱敏），不写入磁盘")
    p_apply.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_apply.set_defaults(func=_cmd_apply)

    p_restore = sub.add_parser("restore", help="回滚某客户端配置文件到最新时间戳备份")
    p_restore.add_argument("--client", required=True, choices=["workbuddy", "claude-code", "codex", "env"])
    p_restore.add_argument("--config", help="自定义目标配置文件路径")
    p_restore.add_argument("--json", action="store_true")
    p_restore.set_defaults(func=_cmd_restore)

    p_doc = sub.add_parser("doctor", help="检查客户端配置常见坑（URL 尾缀、maxOutputTokens、权限等）")
    p_doc.add_argument("--client", required=True, choices=["workbuddy", "claude-code"])
    p_doc.add_argument("--config", help="自定义配置文件路径")
    p_doc.add_argument("--online", action="store_true", help="联网探测 /v1/models 核对模型权限（禁止重定向）")
    p_doc.add_argument("--timeout", type=float, default=15.0)
    p_doc.add_argument("--allow-insecure-http", action="store_true")
    p_doc.add_argument("--json", action="store_true")
    p_doc.set_defaults(func=_cmd_doctor)

    p_models = sub.add_parser("models", help="在线拉取当前 API Key 实际可用的模型列表")
    p_models.add_argument("--provider", help="内置预设名")
    p_models.add_argument("--base-url", help="自定义 Base URL")
    p_models.add_argument("--api-key", help="API Key")
    p_models.add_argument("--api-key-env", help="环境变量名")
    p_models.add_argument("--filter", help="按关键字过滤模型 ID")
    p_models.add_argument("--timeout", type=float, default=15.0)
    p_models.add_argument("--allow-insecure-http", action="store_true")
    p_models.add_argument("--json", action="store_true")
    p_models.set_defaults(func=_cmd_models)

    p_cmp = sub.add_parser("compare", help="同一 Prompt 并行对比 2-6 个模型的效果、TTFT 与参考成本")
    p_cmp.add_argument("--provider", help="内置预设名")
    p_cmp.add_argument("--base-url", help="自定义 Base URL")
    p_cmp.add_argument("--api-key", help="API Key")
    p_cmp.add_argument("--api-key-env", help="环境变量名")
    p_cmp.add_argument("--models", required=True, help="逗号分隔的 2-6 个不同模型 ID")
    p_cmp.add_argument("--prompt", required=True, help="待对比的测试提示词")
    p_cmp.add_argument("--max-tokens", type=int, default=1024)
    p_cmp.add_argument("--no-stream", action="store_true", help="禁用流式请求（无法测 TTFT）")
    p_cmp.add_argument("--strict", action="store_true", help="任意单个模型失败时返回非 0 退出码（默认全部失败返回 1）")
    p_cmp.add_argument("--timeout", type=float, default=90.0)
    p_cmp.add_argument("--allow-insecure-http", action="store_true")
    p_cmp.add_argument("--html", help="导出独立防 XSS HTML 报告路径")
    p_cmp.add_argument("--markdown", help="导出安全围栏 Markdown 报告路径")
    p_cmp.add_argument("--json", action="store_true")
    p_cmp.set_defaults(func=_cmd_compare)

    p_cost = sub.add_parser("cost", help="离线估算 Token 参考成本或分析用量 CSV")
    p_cost.add_argument("--models", help="逗号分隔的模型 ID，省略则列出全部内置参考定价模型")
    p_cost.add_argument("--input-tokens", type=int, default=1_000_000, help="输入 Token 数（默认 100 万）")
    p_cost.add_argument("--output-tokens", type=int, default=200_000, help="输出 Token 数（默认 20 万）")
    p_cost.add_argument("--csv", help="本地用量导出 CSV 文件路径")
    p_cost.add_argument("--json", action="store_true")
    p_cost.set_defaults(func=_cmd_cost)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI 主入口，捕获参数与运行错误并返回标准退出码。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, FileNotFoundError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"执行失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
