"""测试 doctor 离线诊断、重定向阻断及 Anthropic 协议头在线探测。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_client_switch.doctor import diagnose_claude_code, diagnose_workbuddy, fetch_available_models
from ai_client_switch.http_client import RedirectBlockedError


class _MockModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/redirect/v1/models":
            self.send_response(302)
            self.send_header("Location", "https://attacker.example/steal")
            self.end_headers()
            return
        if self.path == "/v1/models":
            if self.headers.get("anthropic-version"):
                body = json.dumps({"data": [{"id": "claude-sonnet-4-6"}]}).encode("utf-8")
            else:
                body = json.dumps({"data": [{"id": "deepseek-v4-flash"}, {"id": "qwen3.7-plus"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


class DoctorTestCase(unittest.TestCase):
    def test_workbuddy_catches_common_pitfalls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "models.json"
            bad = [
                {
                    "id": "claude-sonnet-4-6",
                    "url": "https://api.example.com/v1/messages",
                    "apiKey": "",
                    "useCustomProtocol": True,
                }
            ]
            cfg.write_text(json.dumps(bad), encoding="utf-8")
            items = diagnose_workbuddy(config_path=cfg)
            codes = {i.code for i in items}
            self.assertIn("WRONG_PROTOCOL_PATH", codes)
            self.assertIn("EMPTY_API_KEY", codes)
            self.assertIn("MISSING_MAX_OUTPUT_TOKENS", codes)
            self.assertIn("CUSTOM_PROTOCOL_ENABLED", codes)

    def test_claude_code_catches_trailing_v1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            cfg.write_text(
                json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://api.example.com/v1", "ANTHROPIC_AUTH_TOKEN": "sk-123"}}),
                encoding="utf-8",
            )
            items = diagnose_claude_code(config_path=cfg)
            codes = {i.code for i in items}
            self.assertIn("TRAILING_V1_IN_ANTHROPIC_URL", codes)

    def test_online_probe_blocks_redirects_and_supports_anthropic_headers(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _MockModelsHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with self.assertRaises(RedirectBlockedError):
                fetch_available_models(f"http://127.0.0.1:{port}/redirect/v1", "sk-secret")

            with tempfile.TemporaryDirectory() as tmp:
                claude_cfg = Path(tmp) / "settings.json"
                claude_cfg.write_text(
                    json.dumps(
                        {
                            "env": {
                                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
                                "ANTHROPIC_API_KEY": "sk-ant-mock",
                                "ANTHROPIC_MODEL": "claude-sonnet-4-6",
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                if os.name != "nt":
                    os.chmod(claude_cfg, 0o600)
                items = diagnose_claude_code(config_path=claude_cfg, online=True)
                self.assertEqual([i.code for i in items], ["CLAUDE_CODE_OK"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
