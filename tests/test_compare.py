"""测试多模型并行对比、多行 SSE 解析、截断检测、重定向阻断、XSS 与 Markdown 围栏隔离。"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_client_switch.compare import (
    CompareResult,
    compare_models,
    render_html_report,
    render_markdown_report,
)


class _MockChatHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        model = payload.get("model", "unknown")
        stream = bool(payload.get("stream", False))

        if model == "redirect-model":
            self.send_response(302)
            self.send_header("Location", "https://evil.example.com/steal")
            self.end_headers()
            return

        if model == "truncated-model":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
            return

        if model == "http200-error-model":
            body = json.dumps({"error": {"message": "upstream quota exceeded"}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            # 构造合法多行 data: 拼接的 SSE 事件（测试 WHATWG SSE 多行规范）
            multiline_event = (
                'data: {"choices": [\n'
                f'data:   {{"delta": {{"content": "Hello from {model} <script>alert(1)</script>"}}}}\n'
                'data: ]}\r\n\r\n'
            )
            self.wfile.write(multiline_event.encode("utf-8"))
            if model != "no-usage-model":
                usage_ev = {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
                self.wfile.write(f"data: {json.dumps(usage_ev)}\n\n".encode("utf-8"))
            self.wfile.write(b"data: [DONE]\n\n")
            return

        body = json.dumps(
            {
                "choices": [{"message": {"content": f"Non-stream reply from {model}"}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 40},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class CompareTestCase(unittest.TestCase):
    def test_multiline_sse_redirect_block_truncation_and_missing_usage(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _MockChatHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            base_url = f"http://127.0.0.1:{port}/v1"

            results = compare_models(
                base_url=base_url,
                api_key="sk-mock",
                models=[
                    "deepseek-v4-flash",
                    "no-usage-model",
                    "redirect-model",
                    "truncated-model",
                    "http200-error-model",
                ],
                prompt="Test ```\n<img src=x onerror=alert(1)>",
                stream=True,
            )
            by_name = {r.model: r for r in results}

            # 多行 SSE 正确解析
            ok = by_name["deepseek-v4-flash"]
            self.assertIsNone(ok.error)
            self.assertIn("Hello from deepseek-v4-flash", ok.content)
            self.assertIsNotNone(ok.ttft_s)
            self.assertEqual(ok.input_tokens, 100)
            self.assertEqual(ok.output_tokens, 50)

            # 缺失 usage 必须为 None，不误报 0 成本
            no_usage = by_name["no-usage-model"]
            self.assertIsNone(no_usage.error)
            self.assertIsNone(no_usage.input_tokens)
            self.assertIsNone(no_usage.estimated_cost)

            # 302 重定向必须被拦截
            self.assertIsNotNone(by_name["redirect-model"].error)
            self.assertIn("重定向", by_name["redirect-model"].error or "")

            # 提前 EOF 截断必须报错
            self.assertIsNotNone(by_name["truncated-model"].error)

            # HTTP 200 error 对象必须报错
            self.assertIsNotNone(by_name["http200-error-model"].error)
            self.assertIn("quota exceeded", by_name["http200-error-model"].error or "")

            # HTML 报告防 XSS
            html_doc = render_html_report(results, "Test <img src=x onerror=alert(1)>")
            self.assertNotIn("<script>alert(1)</script>", html_doc)
            self.assertNotIn("<img src=x onerror=alert(1)>", html_doc)
            self.assertIn("Content-Security-Policy", html_doc)

            # Markdown 报告使用动态长度围栏封装反引号内容
            md_doc = render_markdown_report(results, "Prompt with ``` fence")
            self.assertIn("````text", md_doc)
        finally:
            server.shutdown()
            server.server_close()

    def test_compare_validation_bounds(self) -> None:
        with self.assertRaises(ValueError):
            compare_models("https://api.example.com/v1", "sk-1", ["m1", "m1"], "hi")
        with self.assertRaises(ValueError):
            compare_models("https://api.example.com/v1", "sk-1", [f"m{i}" for i in range(7)], "hi")
        with self.assertRaises(ValueError):
            compare_models("https://api.example.com/v1", "sk-1", ["m1", "m2"], "hi", max_tokens=0)
        with self.assertRaises(ValueError):
            compare_models("https://api.example.com/v1", "sk-1", ["m1", "m2"], "hi", timeout=float("nan"))

    def test_html_escape_on_error_field(self) -> None:
        res = [
            CompareResult(
                model="m<1>",
                content="",
                ttft_s=None,
                first_event_s=None,
                elapsed_s=0.1,
                input_tokens=None,
                output_tokens=None,
                estimated_cost=None,
                currency="CNY",
                error="<svg onload=alert(1)>",
            )
        ]
        html_doc = render_html_report(res, "p")
        self.assertNotIn("<svg onload=alert(1)>", html_doc)
        self.assertIn("&lt;svg onload=alert(1)&gt;", html_doc)


if __name__ == "__main__":
    unittest.main()
