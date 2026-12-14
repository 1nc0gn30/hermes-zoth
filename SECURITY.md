# Security Policy

This document describes the security architecture, trust boundaries, Hermes Plugin Catalog compliance invariants, and vulnerability reporting process for **hermes-zoth**.

## Supported Versions

| Version | Supported |
| --- | --- |
| `1.4.x` | Yes |
| `< 1.4.0` | Upgrade to latest `1.4.x` |

## Trust Boundaries & Isolation

- **Host-ready isolation (`isolation.verdict == "host"`, `host_ready == true`):** `hermes-zoth` uses only official Hermes `PluginContext` APIs (`register_tool`, `register_hook`, `register_command`, `register_skill`, `get_config`, `redact_text`, `on_unload`) and guards optional context methods with `hasattr` / `getattr`.
- **Zero core overrides:** The plugin never monkeypatches Hermes internals, never rebinds core symbols, and never invokes undocumented host APIs.
- **Zero third-party runtime dependencies:** Runs exclusively on the Python 3.10+ standard library. `pyproject.toml` declares tooling settings only (`pytest` and `ruff`), with zero package dependencies.
- **Read-only by default:** 6 of the 7 tools (`zoth_studio_search`, `zoth_studio_tool`, `zoth_status`, `zoth_ecosystem_targets`, `zoth_growth_directories`, plus `/zoth` slash commands including `/zoth doctor`) never write to the filesystem. `zoth_bridge_post` sends a bounded JSON POST to the local loopback Sovereign Agent Bridge, and `zoth_pull_tool` is the sole tool that writes files.

## Loopback-Only SSRF Enforcement

All local service probes (`zoth_status`, `/zoth status`, `/zoth doctor`) and Sovereign Agent Bridge broadcasts (`zoth_bridge_post`) enforce strict anti-SSRF controls:

1. **Strict loopback hosts only:** Target hosts are limited to `127.0.0.1`, `::1`, or `localhost`. When `localhost` is supplied, every DNS `socket.getaddrinfo()` result is checked with `ipaddress.ip_address(...).is_loopback` to block DNS rebinding or non-loopback host entries.
2. **Malformed URL rejection:** URLs containing embedded userinfo (`@`), whitespace, CR/LF or ASCII control characters, backslashes, fragments, non-`http(s)` schemes, or out-of-range TCP ports are refused before any socket is opened.
3. **Zero proxies and zero redirects:** Loopback HTTP requests use a dedicated `urllib.request.build_opener(ProxyHandler({}), _NoRedirect)` opener that ignores `HTTP_PROXY` / `HTTPS_PROXY` and refuses all `3xx` redirects.
4. **Bounded response reads and wall-clock budgets:** HTTP responses are capped at 64 KiB (`PROBE_MAX_BYTES`) within monotonic wall-clock deadlines. Parallel probes in `zoth_status` share a bounded semaphore and configurable timeout (`status_timeout_s` / `ZOTH_STATUS_TIMEOUT_S`, clamped to `0.1`–`60.0` seconds).
5. **Opt-in Studio live check (`zoth_studio_tool` with `check_live=true`):** Explicitly validates `studio_url` against `https://zoth.nullai.tech/tools/...` and uses `_SameHostRedirect`, allowing at most 2 redirects strictly preserving identical scheme and netloc without userinfo.

## Filesystem Confinement & Git Hardening (`zoth_pull_tool`)

- **Strict write root:** Clones and updates are strictly confined under `<HERMES_HOME>/plugin-data/zoth/<dest_dir>/<repo>`. Paths resolving outside that directory — including `..` traversal, `~/.hermes/skills`, `~/.hermes/plugins`, `~/.hermes/profiles`, UNC paths, drive-relative paths, environment variable syntax (`$VAR` / `%VAR%`), NUL bytes, and symlinked roots, ancestors, targets, or `.git` entries — are refused.
- **First-party catalog allowlist:** Only published catalog entries owned by `NullAITech` or `1nc0gn30` on `https://github.com/` may be cloned. Third-party repos return `third_party_repo` without invoking `git`.
- **Safe git invocation:** Fixed `argv` lists with `shell=False` and `stdin=subprocess.DEVNULL`, stripped subprocess environment (`GIT_TERMINAL_PROMPT=0`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=<os.devnull>`, no ambient `GITHUB_TOKEN` or `GIT_DIR`), safe git flags (`core.hooksPath=<os.devnull>`, `core.fsmonitor=false`, `core.symlinks=false`, `credential.helper=`, `protocol.file.allow=never`, `protocol.ext.allow=never`, `protocol.ssh.allow=never`, `submodule.recurse=false`), and a shared 180-second wall-clock deadline.

## NousResearch Catalog Rules Compliance (Rules 11, 12, 13 & 17)

- **Rule 11 (No credential or secret file access):**
  - Neither the plugin runtime nor the optional `bin/hermes-gateway` CLI opens or reads `.env`, `auth.json`, `config.yaml`, SSH private keys, browser cookie stores, or OS keyrings.
  - Error messages, bridge responses, and service telemetry pass through `ctx.redact_text(text, force=True)` (when bound by Hermes) plus built-in home-directory path scrubbing and secret key/pattern redaction (API tokens, bearer headers, JWTs, cloud access keys, and private key blocks).
- **Rule 12 (Explicit disclosure of network, subprocess, and filesystem scope):**
  - Every network boundary, subprocess command (`git`, Linux read-only `systemctl --user show` and `ss -tlnp`), and filesystem check is documented in `README.md` and this policy.
  - Zero background daemons, zero telemetry or analytics endpoints, and zero self-updating code.
- **Rule 13 (No approval-gate bypasses or host tampering):**
  - Does not bypass Hermes approval gates, never writes into `~/.hermes/skills` or `~/.hermes/plugins`, and `bin/hermes-gateway` refuses mutating passthrough flags (such as `--fix` on `doctor`).
- **Rule 17 (Clean source payloads):**
  - Repository tracks plain source and metadata assets only — zero compiled executables, bytecode caches (`.pyc`/`.pyo`), wheels, or archives. Enforced automatically in CI and verified with `scan_plugin_payloads.py`.

## Responsible Disclosure

If you discover a security issue in `hermes-zoth`:

1. **Do not open a public GitHub issue** with exploit details before triage.
2. Report privately via [GitHub Security Advisories](https://github.com/1nc0gn30/hermes-zoth/security/advisories/new) on `1nc0gn30/hermes-zoth`.
3. Include reproduction steps, affected version, and expected vs. observed behavior.
4. Maintainer (`@1nc0gn30`) targets initial acknowledgment within 72 hours and coordinated fix + advisory publication once verified.

---

MIT © 2026 Neal Frazier Tech (1nc0gn30) · Engineered by Neal Frazier Tech (@1nc0gn30) • NullAI Platform
