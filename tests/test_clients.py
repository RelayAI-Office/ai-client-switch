"""测试多客户端配置读写、安全合并、Codex 防覆盖保护、防注入转义、备份与回滚。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_client_switch.clients import (
    apply_claude_code,
    apply_codex,
    apply_env,
    apply_workbuddy,
    default_config_path,
    list_backups,
    mask_secret,
    normalize_anthropic_base_url,
    normalize_chat_completions_url,
    normalize_openai_base_url,
    restore_latest_backup,
    validate_http_url,
)


class ClientsTestCase(unittest.TestCase):
    def test_url_normalization_and_security_validation(self) -> None:
        self.assertEqual(
            normalize_chat_completions_url("https://api.example.com"),
            "https://api.example.com/v1/chat/completions",
        )
        self.assertEqual(
            normalize_chat_completions_url("https://api.example.com/v1/"),
            "https://api.example.com/v1/chat/completions",
        )
        self.assertEqual(
            normalize_openai_base_url("https://api.example.com/v1/chat/completions"),
            "https://api.example.com/v1",
        )
        self.assertEqual(
            normalize_anthropic_base_url("https://api.example.com/v1/"),
            "https://api.example.com",
        )
        self.assertEqual(
            normalize_anthropic_base_url("https://api.example.com/v1/messages"),
            "https://api.example.com",
        )
        # 拒绝非安全协议、userinfo、query、fragment 及非本机明文 HTTP
        for bad in (
            "file:///etc/passwd",
            "https://user:pass@api.example.com/v1",
            "https://api.example.com/v1?token=1",
            "https://api.example.com/v1#frag",
            "http://remote.example.com/v1",
            "not-a-url",
        ):
            with self.assertRaises(ValueError, msg=f"应拦截非法 URL: {bad}"):
                validate_http_url(bad)

        # 本机回环 http 允许；显式放行远程 http 允许
        self.assertEqual(validate_http_url("http://127.0.0.1:8080/v1"), "http://127.0.0.1:8080/v1")
        self.assertEqual(
            validate_http_url("http://intranet.local/v1", allow_insecure_http=True),
            "http://intranet.local/v1",
        )

    def test_mask_secret(self) -> None:
        self.assertEqual(mask_secret("sk-1234567890abcd"), "sk-1***abcd")
        self.assertEqual(mask_secret("short"), "***")
        self.assertEqual(mask_secret(""), "<empty>")

    def test_workbuddy_merge_backup_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "models.json"
            original = [
                {
                    "id": "existing-local-model",
                    "name": "Existing",
                    "vendor": "Custom",
                    "url": "https://other.example/v1/chat/completions",
                    "apiKey": "sk-existing-9999",
                    "maxOutputTokens": 4096,
                    "useCustomProtocol": False,
                }
            ]
            cfg.write_text(json.dumps(original), encoding="utf-8")

            dry = apply_workbuddy(
                model_ids=["deepseek-v4-flash", "gpt-5.6-luna"],
                base_url="https://api.example.com/v1",
                api_key="sk-test-secret-123456",
                config_path=cfg,
                dry_run=True,
            )
            self.assertTrue(dry.dry_run)
            self.assertIsNone(dry.backup_path)
            self.assertNotIn("sk-test-secret-123456", dry.preview)
            self.assertNotIn("sk-existing-9999", dry.preview)

            res = apply_workbuddy(
                model_ids=["deepseek-v4-flash", "gpt-5.6-luna"],
                base_url="https://api.example.com/v1",
                api_key="sk-test-secret-123456",
                config_path=cfg,
            )
            self.assertIsNotNone(res.backup_path)
            self.assertEqual(len(list_backups(cfg)), 1)
            written = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual([m["id"] for m in written], ["deepseek-v4-flash", "gpt-5.6-luna", "existing-local-model"])
            self.assertEqual(written[0]["maxOutputTokens"], 8192)
            self.assertFalse(written[0]["useCustomProtocol"])

            restore_latest_backup(cfg)
            restored = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual([m["id"] for m in restored], ["existing-local-model"])

    def test_claude_code_dry_run_does_not_leak_existing_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            cfg.write_text(
                json.dumps(
                    {
                        "theme": "dark",
                        "env": {
                            "ANTHROPIC_API_KEY": "sk-ant-existing-super-secret",
                            "OTHER_API_TOKEN": "tok-existing-secret-xyz",
                        },
                    }
                ),
                encoding="utf-8",
            )
            dry = apply_claude_code(
                model_ids=["claude-sonnet-4-6", "claude-haiku-4-5"],
                base_url="https://api.example.com/v1",
                api_key="sk-new-secret-9999",
                config_path=cfg,
                dry_run=True,
            )
            self.assertNotIn("sk-ant-existing-super-secret", dry.preview)
            self.assertNotIn("tok-existing-secret-xyz", dry.preview)
            self.assertNotIn("sk-new-secret-9999", dry.preview)

            apply_claude_code(
                model_ids=["claude-sonnet-4-6", "claude-haiku-4-5"],
                base_url="https://api.example.com/v1",
                api_key="sk-new-secret-9999",
                config_path=cfg,
            )
            data = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(data["theme"], "dark")
            self.assertEqual(data["env"]["OTHER_API_TOKEN"], "tok-existing-secret-xyz")
            self.assertEqual(data["env"]["ANTHROPIC_BASE_URL"], "https://api.example.com")
            self.assertEqual(data["env"]["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "claude-haiku-4-5")

    def test_codex_default_is_separate_snippet_and_protects_existing_config_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            default_codex = default_config_path("codex", home_dir=home)
            self.assertEqual(default_codex.name, "ai-client-switch.provider.toml")

            existing_cfg = home / ".codex" / "config.toml"
            existing_cfg.parent.mkdir(parents=True, exist_ok=True)
            existing_cfg.write_text('[mcp_servers.demo]\ncommand = "echo"\n', encoding="utf-8")

            # 默认拒绝直接覆盖既有 config.toml（含 Windows 尾点别名）
            for alias in (existing_cfg, existing_cfg.with_name("config.toml.")):
                with self.assertRaises(ValueError):
                    apply_codex(
                        model_ids=["gpt-5.6-luna"],
                        base_url="https://api.example.com/v1",
                        provider_name="openai",
                        api_key_env="OPENAI_API_KEY",
                        config_path=alias,
                    )
            # 原文件必须原封不动
            self.assertIn("[mcp_servers.demo]", existing_cfg.read_text(encoding="utf-8"))

            # 写入独立片段，且 openai 规避保留段名
            snippet_res = apply_codex(
                model_ids=["gpt-4.1"],
                base_url="https://api.example.com/v1",
                provider_name="openai",
                api_key_env="OPENAI_API_KEY",
                config_path=default_codex,
                wire_api="chat",
            )
            text = default_codex.read_text(encoding="utf-8")
            self.assertIn('[model_providers.openai_custom]', text)
            self.assertIn('wire_api = "chat"', text)
            self.assertEqual(snippet_res.models_written, ["gpt-4.1"])

            # 拒绝含换行或 DEL 注入的配置值
            for bad_model in ('bad"\n[injected]', "bad\x7fmodel"):
                with self.assertRaises(ValueError):
                    apply_codex(
                        model_ids=[bad_model],
                        base_url="https://api.example.com/v1",
                        provider_name="demo",
                        api_key_env="DEMO_KEY",
                        config_path=default_codex,
                        replace=True,
                    )

    def test_env_rejects_newline_injection_and_escapes_dollar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_cfg = Path(tmp) / ".env.test"
            with self.assertRaises(ValueError):
                apply_env(
                    model_ids=["model-a"],
                    base_url="https://api.example.com/v1",
                    api_key="sk-abc\nMALICIOUS=1",
                    config_path=env_cfg,
                )
            apply_env(
                model_ids=["model-a"],
                base_url="https://api.example.com/v1",
                api_key="sk-${HOME}-literal",
                config_path=env_cfg,
            )
            text = env_cfg.read_text(encoding="utf-8")
            self.assertIn(r'OPENAI_API_KEY="sk-\${HOME}-literal"', text)


if __name__ == "__main__":
    unittest.main()
