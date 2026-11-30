"""安全 HTTP 客户端工具：禁止带凭证请求自动重定向、限制读取上限与请求截止时间。"""

from __future__ import annotations

import re
import urllib.error
import urllib.request

_BEARER_RE = re.compile(r"(?i)(Bearer\s+)\S+")
_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")


class RedirectBlockedError(RuntimeError):
    """上游返回 3xx 重定向时抛出，阻止凭证被转发到其他源或降级协议。"""

    def __init__(self, status_code: int, location: str) -> None:
        self.status_code = status_code
        self.location = location
        super().__init__(
            f"出于安全策略已拒绝自动跟随 HTTP {status_code} 重定向（防止 API Key 泄露到第三方或降级端点）"
        )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """覆盖 urllib 默认重定向处理器，彻底禁止任何 3xx 自动跟随。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise RedirectBlockedError(code, str(newurl or ""))


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def open_no_redirect(
    req: urllib.request.Request,
    timeout: float,
):
    """使用禁止重定向的 Opener 发起 HTTP/HTTPS 请求。"""
    return _NO_REDIRECT_OPENER.open(req, timeout=timeout)


def safe_read_http_error_body(exc: urllib.error.HTTPError, limit: int = 512) -> str:
    """安全读取并截断 HTTP 错误响应体，避免读取异常击穿调用方。"""
    try:
        raw = exc.read(limit)
        if not raw:
            return ""
        text = raw.decode("utf-8", errors="replace").strip()
        # 真正脱敏错误体中可能回显的 Bearer token 或 sk- 密钥值
        text = _BEARER_RE.sub(r"\1[REDACTED]", text)
        text = _KEY_RE.sub("sk-[REDACTED]", text)
        return text[:240]
    except Exception:
        return ""
