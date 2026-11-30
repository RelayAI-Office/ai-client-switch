# Security Policy

## Reporting a Vulnerability

如果您在 `ai-client-switch` 中发现安全问题（例如配置文件覆盖、凭证泄露、重定向转发或报告注入风险），请通过本仓库的 **GitHub Security Advisories（私密漏洞报告）** 提交复现步骤与影响范围，避免在公开 Issue 中披露未修复的利用细节。

## Security Guarantees & Boundaries

- 所有携带 `Authorization` / `x-api-key` 的在线请求均**禁止自动跟随 HTTP 3xx 重定向**，防止密钥泄露给第三方或降级端点。
- 非本机（非 `127.0.0.1`/`localhost`/`::1`）明文 `http://` 默认拒绝，需显式 `--allow-insecure-http`。
- `apply --client codex` 默认写入独立 TOML 片段，不直接覆盖既有 `~/.codex/config.toml`。
- POSIX 环境下含密钥的配置文件与备份以 `0600` 权限创建；Windows 环境下请确保用户主目录 ACL 仅限本人访问。
