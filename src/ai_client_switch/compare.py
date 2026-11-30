"""多模型并行对比引擎：支持合规多行 SSE 解析、TTFT 测速、严格限额、防 XSS HTML 与安全 Markdown 报告。"""

from __future__ import annotations

import html
import json
import math
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .clients import normalize_chat_completions_url
from .http_client import open_no_redirect, safe_read_http_error_body
from .presets import get_model_spec

MAX_RESPONSE_BYTES = 4 * 1024 * 1024  # 4MB 单次响应体保护上限
MAX_SSE_LINE_BYTES = 256 * 1024       # 单行最大 256KB，防止无换行超长流耗尽内存


@dataclass
class CompareResult:
    """单个模型的对比执行结果。"""

    model: str
    content: str
    ttft_s: Optional[float]          # 首个可见正文片段到达耗时（秒）
    first_event_s: Optional[float]   # 首个正文或推理事件到达耗时（秒）
    elapsed_s: float
    input_tokens: Optional[int]      # 上游未返回 usage 时保持 None，不误报 0
    output_tokens: Optional[int]
    estimated_cost: Optional[float]
    currency: str
    error: Optional[str] = None


def estimate_single_cost(
    model_id: str,
    input_tokens: Optional[int],
    output_tokens: Optional[int],
    custom_pricing: Optional[Dict[str, Tuple[float, float, str]]] = None,
) -> Tuple[Optional[float], str]:
    """根据自定义定价或内置参考价计算单次调用成本；缺少用量或价格时返回 None。"""
    spec = get_model_spec(model_id)
    if input_tokens is None or output_tokens is None:
        return None, spec.currency

    if custom_pricing and model_id in custom_pricing:
        in_price, out_price, currency = custom_pricing[model_id]
        cost = (input_tokens / 1_000_000 * in_price) + (output_tokens / 1_000_000 * out_price)
        return round(cost, 6), currency

    if spec.input_price_per_m is None or spec.output_price_per_m is None:
        return None, spec.currency
    cost = (
        input_tokens / 1_000_000 * spec.input_price_per_m
        + output_tokens / 1_000_000 * spec.output_price_per_m
    )
    return round(cost, 6), spec.currency


def _extract_error_message(obj: Any) -> Optional[str]:
    if isinstance(obj, dict) and obj.get("error"):
        err = obj["error"]
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or err)[:240]
        return str(err)[:240]
    return None


def _parse_sse_stream(
    resp: Any,
    start_ts: float,
    deadline: float,
) -> Tuple[str, Optional[float], Optional[float], Optional[int], Optional[int]]:
    """按 WHATWG SSE 规范解析流式响应：支持多行 data 拼接、行长/总字节硬限、总超时与提前截断检测。"""
    chunks: List[str] = []
    ttft_s: Optional[float] = None
    first_event_s: Optional[float] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_bytes = 0
    saw_done = False
    saw_finish_reason = False
    data_lines: List[str] = []

    def dispatch_event() -> bool:
        nonlocal ttft_s, first_event_s, input_tokens, output_tokens, saw_done, saw_finish_reason
        if not data_lines:
            return False
        payload_str = "\n".join(data_lines).strip()
        data_lines.clear()
        if not payload_str:
            return False
        if payload_str == "[DONE]":
            saw_done = True
            return True

        try:
            event = json.loads(payload_str)
        except json.JSONDecodeError as exc:
            raise ValueError(f"SSE 事件 JSON 非法：{exc}") from exc

        err_msg = _extract_error_message(event)
        if err_msg:
            raise ValueError(f"上游流式错误：{err_msg}")

        usage = event.get("usage")
        if isinstance(usage, dict):
            if usage.get("prompt_tokens") is not None:
                input_tokens = int(usage["prompt_tokens"])
            if usage.get("completion_tokens") is not None:
                output_tokens = int(usage["completion_tokens"])

        choices = event.get("choices")
        if isinstance(choices, list) and choices:
            c0 = choices[0] if isinstance(choices[0], dict) else {}
            if c0.get("finish_reason") is not None:
                saw_finish_reason = True
            delta = c0.get("delta") if isinstance(c0.get("delta"), dict) else {}
            content_piece = delta.get("content")
            reasoning_piece = delta.get("reasoning_content")
            now_elapsed = round(time.perf_counter() - start_ts, 3)
            if (content_piece or reasoning_piece) and first_event_s is None:
                first_event_s = now_elapsed
            if content_piece:
                if ttft_s is None:
                    ttft_s = now_elapsed
                chunks.append(str(content_piece))
        return False

    while True:
        if time.perf_counter() > deadline:
            raise TimeoutError("流式读取超过整次请求截止时间")

        raw_line = resp.readline(MAX_SSE_LINE_BYTES + 1)
        if not raw_line:
            # 处理流尾未带空行的最后事件
            if data_lines:
                dispatch_event()
            break

        if len(raw_line) > MAX_SSE_LINE_BYTES and not raw_line.endswith(b"\n"):
            raise ValueError("单行 SSE 数据超过 256KB 安全上限")

        total_bytes += len(raw_line)
        if total_bytes > MAX_RESPONSE_BYTES:
            raise ValueError("流式响应超过 4MB 安全上限")

        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if line == "":
            if dispatch_event():
                break
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            val = line[5:]
            if val.startswith(" "):
                val = val[1:]
            data_lines.append(val)

    if not saw_done and not saw_finish_reason:
        raise ValueError("流式响应在未收到 [DONE] 或 finish_reason 前提前中断（疑似截断）")

    return "".join(chunks), ttft_s, first_event_s, input_tokens, output_tokens


def call_model_once(
    base_url: str,
    api_key: str,
    model_id: str,
    prompt: str,
    max_tokens: int = 1024,
    stream: bool = True,
    timeout: float = 90.0,
    allow_insecure_http: bool = False,
    custom_pricing: Optional[Dict[str, Tuple[float, float, str]]] = None,
) -> CompareResult:
    """调用单个 OpenAI Chat Completions 兼容模型（禁止自动重定向、支持流式 TTFT 与总超时）。"""
    if max_tokens <= 0:
        raise ValueError("max_tokens 必须为正整数")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout 必须为正有限数值")

    endpoint = normalize_chat_completions_url(base_url, allow_insecure_http=allow_insecure_http)
    body: Dict[str, object] = {
        "model": model_id,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if stream:
        body["stream_options"] = {"include_usage": True}

    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
            "User-Agent": "ai-client-switch/0.1.0",
        },
        method="POST",
    )

    start = time.perf_counter()
    deadline = start + timeout
    try:
        with open_no_redirect(req, timeout=timeout) as resp:
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if stream and "text/event-stream" in content_type:
                content, ttft_s, first_event_s, in_tok, out_tok = _parse_sse_stream(resp, start, deadline)
            else:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ValueError("响应体超过 4MB 安全上限")
                data = json.loads(raw.decode("utf-8"))
                err_msg = _extract_error_message(data)
                if err_msg:
                    raise ValueError(f"上游返回错误对象：{err_msg}")
                choices = data.get("choices")
                if not isinstance(choices, list) or not choices:
                    raise ValueError("上游响应缺少有效 choices 字段")
                choice = choices[0] if isinstance(choices[0], dict) else {}
                content = str((choice.get("message") or {}).get("content") or "")
                usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                in_tok = int(usage["prompt_tokens"]) if usage.get("prompt_tokens") is not None else None
                out_tok = int(usage["completion_tokens"]) if usage.get("completion_tokens") is not None else None
                ttft_s = None
                first_event_s = None

            elapsed = round(time.perf_counter() - start, 3)
            cost, currency = estimate_single_cost(model_id, in_tok, out_tok, custom_pricing)
            return CompareResult(
                model=model_id,
                content=content,
                ttft_s=ttft_s,
                first_event_s=first_event_s,
                elapsed_s=elapsed,
                input_tokens=in_tok,
                output_tokens=out_tok,
                estimated_cost=cost,
                currency=currency,
                error=None,
            )
    except urllib.error.HTTPError as exc:
        err_body = safe_read_http_error_body(exc)
        return CompareResult(
            model=model_id,
            content="",
            ttft_s=None,
            first_event_s=None,
            elapsed_s=round(time.perf_counter() - start, 3),
            input_tokens=None,
            output_tokens=None,
            estimated_cost=None,
            currency=get_model_spec(model_id).currency,
            error=f"HTTP {exc.code}: {err_body}" if err_body else f"HTTP {exc.code}",
        )
    except Exception as exc:
        return CompareResult(
            model=model_id,
            content="",
            ttft_s=None,
            first_event_s=None,
            elapsed_s=round(time.perf_counter() - start, 3),
            input_tokens=None,
            output_tokens=None,
            estimated_cost=None,
            currency=get_model_spec(model_id).currency,
            error=str(exc),
        )


def compare_models(
    base_url: str,
    api_key: str,
    models: Sequence[str],
    prompt: str,
    max_tokens: int = 1024,
    stream: bool = True,
    timeout: float = 90.0,
    allow_insecure_http: bool = False,
    custom_pricing: Optional[Dict[str, Tuple[float, float, str]]] = None,
) -> List[CompareResult]:
    """并行对比 2-6 个不重复模型，并按传入顺序返回结果。"""
    if max_tokens <= 0:
        raise ValueError("max_tokens 必须为正整数")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout 必须为正有限数值")

    cleaned: List[str] = []
    seen = set()
    for raw_m in models:
        m = raw_m.strip()
        if m and m not in seen:
            seen.add(m)
            cleaned.append(m)

    if len(cleaned) < 2:
        raise ValueError("至少需要提供 2 个不同的模型进行对比")
    if len(cleaned) > 6:
        raise ValueError("单次最多同时对比 6 个模型，避免触发上游并发限流")

    order = {m: idx for idx, m in enumerate(cleaned)}
    results: List[CompareResult] = []
    with ThreadPoolExecutor(max_workers=len(cleaned)) as pool:
        future_map = {
            pool.submit(
                call_model_once,
                base_url,
                api_key,
                model_id,
                prompt,
                max_tokens,
                stream,
                timeout,
                allow_insecure_http,
                custom_pricing,
            ): model_id
            for model_id in cleaned
        }
        for future in as_completed(future_map):
            model_id = future_map[future]
            try:
                results.append(future.result())
            except Exception as exc:
                results.append(
                    CompareResult(
                        model=model_id,
                        content="",
                        ttft_s=None,
                        first_event_s=None,
                        elapsed_s=0.0,
                        input_tokens=None,
                        output_tokens=None,
                        estimated_cost=None,
                        currency=get_model_spec(model_id).currency,
                        error=str(exc),
                    )
                )

    results.sort(key=lambda r: order.get(r.model, 999))
    return results


def _fmt_cost(cost: Optional[float], currency: str) -> str:
    if cost is None:
        return "N/A"
    symbol = "¥" if currency.upper() == "CNY" else "$"
    return f"{symbol}{cost:.5f}"


def _fmt_tokens(value: Optional[int]) -> str:
    return str(value) if value is not None else "N/A"


def _safe_markdown_fence(text: str, lang: str = "text") -> str:
    """使用长度大于正文最长连续反引号的动态代码围栏封装不可信文本，防止 Markdown/HTML 注入。"""
    runs = re.findall(r"`+", text or "")
    fence_len = max((len(r) for r in runs), default=2) + 1
    fence = "`" * max(3, fence_len)
    return f"{fence}{lang}\n{text}\n{fence}"


def _safe_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").replace("`", "'")


def render_markdown_report(results: Sequence[CompareResult], prompt: str) -> str:
    """生成安全 Markdown 对比报告（所有不可信输入/模型输出均用动态代码围栏隔离）。"""
    lines = [
        "# LLM Model Comparison Report",
        "",
        "## Prompt",
        "",
        _safe_markdown_fence(prompt, "text"),
        "",
        "| Model | Status | TTFT (s) | First Event (s) | Total (s) | Input Tokens | Output Tokens | Est. Cost |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        status = "OK" if not r.error else "ERROR"
        ttft = f"{r.ttft_s:.3f}" if r.ttft_s is not None else "N/A"
        first_ev = f"{r.first_event_s:.3f}" if r.first_event_s is not None else "N/A"
        lines.append(
            f"| `{_safe_md_cell(r.model)}` | {status} | {ttft} | {first_ev} | {r.elapsed_s:.3f} | "
            f"{_fmt_tokens(r.input_tokens)} | {_fmt_tokens(r.output_tokens)} | {_fmt_cost(r.estimated_cost, r.currency)} |"
        )
    lines.append("")
    for r in results:
        lines.append(f"## `{_safe_md_cell(r.model)}`")
        lines.append("")
        if r.error:
            lines.append(_safe_markdown_fence(f"ERROR: {r.error}", "text"))
        else:
            lines.append(_safe_markdown_fence(r.content, "text"))
        lines.append("")
    return "\n".join(lines)


def render_html_report(results: Sequence[CompareResult], prompt: str) -> str:
    """生成独立 HTML 对比报告；对所有动态内容严格执行 html.escape 防止 XSS。"""
    escaped_prompt = html.escape(prompt, quote=True)
    cards_parts: List[str] = []
    for r in results:
        status_icon = "✅" if not r.error else "❌"
        escaped_model = html.escape(r.model, quote=True)
        ttft_label = f"{r.ttft_s:.3f}s" if r.ttft_s is not None else "N/A"
        cost_label = html.escape(_fmt_cost(r.estimated_cost, r.currency), quote=True)
        body_text = r.content if not r.error else f"Error: {r.error}"
        escaped_body = html.escape(body_text, quote=True)

        cards_parts.append(
            f"""
        <article class="card">
          <div class="card-header">
            <h3>{status_icon} {escaped_model}</h3>
            <div class="meta">
              <span>TTFT: {ttft_label}</span>
              <span>Total: {r.elapsed_s:.3f}s</span>
              <span>In: {_fmt_tokens(r.input_tokens)}</span>
              <span>Out: {_fmt_tokens(r.output_tokens)}</span>
              <span>Est: {cost_label}</span>
            </div>
          </div>
          <pre class="card-body">{escaped_body}</pre>
        </article>"""
        )

    valid = sorted([r for r in results if not r.error], key=lambda item: item.elapsed_s)
    rank_rows = "".join(
        f"<tr><td>{i + 1}</td><td>{html.escape(r.model, quote=True)}</td>"
        f"<td>{f'{r.ttft_s:.3f}s' if r.ttft_s is not None else 'N/A'}</td>"
        f"<td>{r.elapsed_s:.3f}s</td>"
        f"<td>{html.escape(_fmt_cost(r.estimated_cost, r.currency), quote=True)}</td></tr>"
        for i, r in enumerate(valid)
    )
    generated_at = time.strftime("%Y-%m-%d %H:%M:%S")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';">
<title>LLM Model Comparison Report</title>
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: -apple-system, 'Segoe UI', system-ui, sans-serif; background: #f6f8fa; color: #1f2328; padding: 24px; }}
  .header {{ max-width: 1200px; margin: 0 auto 24px; }}
  .header h1 {{ font-size: 22px; margin-bottom: 12px; }}
  .prompt {{ background: #fff; border: 1px solid #d0d7de; border-radius: 8px; padding: 14px 16px; white-space: pre-wrap; word-break: break-word; font-size: 14px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 16px; max-width: 1200px; margin: 0 auto; }}
  .card {{ background: #fff; border: 1px solid #d0d7de; border-radius: 10px; overflow: hidden; display: flex; flex-direction: column; }}
  .card-header {{ padding: 14px 16px; border-bottom: 1px solid #eaeef2; background: #fcfcfd; }}
  .card-header h3 {{ font-size: 15px; }}
  .meta {{ display: flex; gap: 10px; flex-wrap: wrap; margin-top: 6px; font-size: 12px; color: #57606a; }}
  .card-body {{ padding: 14px 16px; font-family: inherit; font-size: 13px; line-height: 1.65; max-height: 440px; overflow: auto; white-space: pre-wrap; word-break: break-word; }}
  .rank {{ max-width: 760px; margin: 24px auto 0; background: #fff; border: 1px solid #d0d7de; border-radius: 10px; overflow: hidden; }}
  .rank h2 {{ padding: 14px 16px; font-size: 15px; border-bottom: 1px solid #eaeef2; }}
  .rank table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  .rank th, .rank td {{ padding: 10px 16px; text-align: left; border-bottom: 1px solid #eaeef2; }}
  .rank th {{ background: #f6f8fa; color: #57606a; }}
  .footer {{ text-align: center; margin-top: 24px; font-size: 12px; color: #6e7781; }}
</style>
</head>
<body>
  <header class="header">
    <h1>LLM Model Comparison Report</h1>
    <div class="prompt"><strong>Prompt:</strong> {escaped_prompt}</div>
  </header>
  <main class="grid">{''.join(cards_parts)}</main>
  <section class="rank">
    <h2>Latency &amp; Estimated Cost Ranking</h2>
    <table>
      <thead><tr><th>#</th><th>Model</th><th>TTFT</th><th>Total</th><th>Est. Cost</th></tr></thead>
      <tbody>{rank_rows}</tbody>
    </table>
  </section>
  <footer class="footer">Generated by ai-client-switch · {generated_at}</footer>
</body>
</html>
"""


def results_to_dicts(results: Sequence[CompareResult]) -> List[Dict[str, object]]:
    """序列化对比结果列表。"""
    return [asdict(r) for r in results]
