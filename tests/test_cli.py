"""测试 CLI 端到端命令退出码、异源预设凭证保护与 compare 失败退出契约。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_client_switch.cli import main


class _AlwaysFailHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        self.send_response(500)
        self.end_headers()
        self.wfile.write(b'{"error":"internal"}')

    def log_message(self, format: str, *args: object) -> None:
        return


class CliTestCase(unittest.TestCase):
    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_presets_and_cost_json(self) -> None:
        code, out, _ = self._run(["presets", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(any(item["key"] == "openai" for item in data))
        self.assertTrue(any(item["key"] == "relayai" for item in data))

        code, out, _ = self._run(["cost", "--models", "qwen3.7-flash,deepseek-v4-flash", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), 2)

    def test_blocks_cross_host_preset_credential_reuse(self) -> None:
        code, _, err = self._run(
            [
                "apply",
                "--client",
                "workbuddy",
                "--provider",
                "openai",
                "--base-url",
                "https://other.example.com/v1",
                "--models",
                "gpt-4.1",
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn("不一致", err)

    def test_compare_exits_nonzero_when_all_models_fail(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _AlwaysFailHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            code, out, _ = self._run(
                [
                    "compare",
                    "--base-url",
                    f"http://127.0.0.1:{port}/v1",
                    "--api-key",
                    "sk-mock",
                    "--models",
                    "m1,m2",
                    "--prompt",
                    "hi",
                    "--json",
                ]
            )
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["failed"], 2)
        finally:
            server.shutdown()
            server.server_close()

    def test_apply_doctor_restore_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "models.json"
            code, out, _ = self._run(
                [
                    "apply",
                    "--client",
                    "workbuddy",
                    "--base-url",
                    "https://api.example.com/v1",
                    "--api-key",
                    "sk-cli-test-123456",
                    "--models",
                    "deepseek-v4-flash",
                    "--config",
                    str(cfg),
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertEqual(payload["models_written"], ["deepseek-v4-flash"])

            code, out, _ = self._run(["doctor", "--client", "workbuddy", "--config", str(cfg), "--json"])
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out)["ok"])


if __name__ == "__main__":
    unittest.main()
