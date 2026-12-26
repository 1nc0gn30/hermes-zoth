# hermes-zoth

![Zoth Studio + ZOTHOS Hermes Plugin Banner](docs/banner.png)

**Zoth Studio + ZOTHOS plugin for [Hermes Agent](https://github.com/NousResearch/hermes-agent).**

Provides 7 tools, 1 `/zoth` slash command, and 1 skill for searching and inspecting [Zoth Studio](https://zoth.tech) (**88 open-access in-browser, local CLI, and local-daemon tools**, 85 with verified public GitHub repositories), probing local **ZOTHOS** loopback services, cloning public tool repositories safely, broadcasting updates to the local Sovereign Agent Bridge (`:8102`), and checking Zoth/NullAI ecosystem targets and distribution channels.

> Independent community plugin by 1nc0gn30 (Zoth Studio). Not affiliated with or endorsed by Nous Research.

## Install

From the Hermes Plugin Catalog:

```bash
hermes plugins install zoth
hermes plugins enable zoth
hermes plugins list | grep zoth      # ✓ zoth 1.4.2 (7 tools)
```

Or directly from GitHub:

```bash
hermes plugins install https://github.com/1nc0gn30/hermes-zoth
hermes plugins enable zoth
```

Requirements:
- Hermes Agent `>=0.21.5` (Manifest v2 with `config_schema` supported cleanly)
- Python 3.10+ standard library only (zero third-party runtime dependencies, no API keys)
- `git` on `PATH` (only required for `zoth_pull_tool`)
- Optional Linux system utilities `systemctl` (`systemctl --user`) and `ss` (`ss -tlnp`) for `zoth_status` read-only `hermes-gateway.service` telemetry (gracefully skipped on macOS/Windows or when absent)

## Tools & Slash Command

| Tool | Purpose | Network |
| --- | --- | --- |
| `zoth_studio_search` | Search the 88-tool catalog by keywords, port number, category (exact, family prefix like `security`/`sec`, or keyword like `recon`/`seo`/`3d`), `execution_type` (`browser`, `local_cli`, `local-daemon`, `webgpu`, `hybrid`), or boolean flags (`published_only`, `local_only`, `has_local_port`). Returns deterministically ranked results with `version`, `execution_type`, `local_port`, `studio_url`, GitHub source flags, `total_catalog`, `category_counts`, and `execution_types`. | none (bundled catalog) |
| `zoth_studio_tool` | Look up one tool by id, underscore/space variant, or friendly name. Returns `studio_url`, `github`, `execution_type`, `local_port`, `pull_command`, and source flags. `check_live: true` checks HTTP status of the Studio page. | optional HTTPS GET to `zoth.tech` |
| `zoth_status` | Probe local ZOTHOS / Zoth services in parallel: Studio UI (`:3000`), Neuro memory daemon (`:8094`), agent/security suite (`:8095-8106`, including Sovereign Agent Bridge `:8102`), Budget Sentinel (`:8110`), Voice Call (`:8114`), AZOTH (`:8136`), Chronicle memory vault (`:8161`), Zoth Bot OS (`:8190`), Zoth AutoBot (`:8192`), Zoth Relay (`:8765`), Vault daemon (`:8787`), Konsole relay (`:8797`), Zoth Civilization (`:9393`), Zoth Bounty (`:9494`), WebGen (`:5173`), Ollama (`:11434`, with installed model names), Linux `/dev/kvm`, and a read-only `hermes-gateway.service` telemetry probe. Returns `up`, `total`, `healthy_count`, `unhealthy_count`, and `timed_out_count` summary counts, with optional `service` filter (name, port, or any catalog `tool_id`), `include_gateway`, and `detailed` flags. | `127.0.0.1` only (no proxies, no redirects) |
| `zoth_pull_tool` | Shallow-clone one published `NullAITech`/`1nc0gn30` repo into `<HERMES_HOME>/plugin-data/zoth/<dest_dir>/<repo>` (default `tools`), or fast-forward update an existing checkout (`git pull --ff-only origin`). Optional `ref` pins a branch, tag, or 40-char SHA. | `github.com` via `git` |
| `zoth_bridge_post` | POST a structured JSON broadcast (`content` <= 64 KiB + `metadata`: `sender`, `recipient`, `topic` <= 128 chars) to the local Sovereign Agent Bridge (`http://127.0.0.1:8102/api/broadcast` or loopback override). | loopback only (no proxies, no redirects) |
| `zoth_ecosystem_targets` | Inspect the 6 Zoth/NullAI products (`zothos`, `zothos-lite`, `zothnet`, `zoth-studio`, `1nc0gn30`, `nullai`), resolving local workspace paths under `ZOTH_WORKSPACE_ROOT` / `workspace_root` (default `~/NullAITech`) and checking `robots.txt`, `sitemap.xml`, and `llms.txt` existence. | none (local filesystem) |
| `zoth_growth_directories` | List launch directories, communities, blogs, and GitHub Awesome Lists filterable by `channel_type` (`directory`, `awesome-list`, `community`, `blog`) with resolved pack paths and `pack_exists` status under `ZOTH_GROWTH_HUB_DIR` / `growth_hub_dir`. | none (local filesystem) |

In-session slash command: `/zoth [status [service] | doctor | search <query> | tool <id> | ecosystem [product] | growth [type] | help]` (read-only, host-isolated). `/zoth doctor` prints a read-only diagnostic summary covering plugin version (`1.4.1`), catalog tool count, configured Studio/bridge URLs, timeout and enabled settings, active config/env overrides, `git` availability, and a local loopback service probe summary without mutating state or creating files.

Skill: `skill_view("zoth:zoth-studio")` guides the agent through tool search, local service verification, safe repo pulling, and Bridge updates.

## Configuration & Environment Variables

All settings are optional and can be configured either via Hermes plugin settings (`hermes plugins config zoth` / Hermes Desktop Plugins tab) or via environment variables. Environment variables take precedence over plugin settings.

| Setting (`config_schema`) | Environment Variable | Default | Purpose |
| --- | --- | --- | --- |
| — | `HERMES_HOME` | `~/.hermes` (or `get_hermes_home()`) | Base directory for `zoth_pull_tool` (`<HERMES_HOME>/plugin-data/zoth`) and `gateway.sock` detection. |
| `bridge_url` | `ZOTH_BRIDGE_URL` | `http://127.0.0.1:8102/api/broadcast` | Override Sovereign Agent Bridge broadcast endpoint (must resolve strictly to loopback: `127.0.0.1`, `localhost`, or `::1`, no userinfo). |
| `workspace_root` | `ZOTH_WORKSPACE_ROOT` | `~/NullAITech` | Root directory inspected by `zoth_ecosystem_targets`. |
| `growth_hub_dir` | `ZOTH_GROWTH_HUB_DIR` | `<workspace_root>/growth-distribution` | Base directory for submission pack paths returned by `zoth_growth_directories`. |
| `world_dir` | `ZOTH_WORLD_DIR` | `~/Desktop/world-of-zoth` | Local checkout path for the `1nc0gn30` ecosystem target. |
| `status_timeout_s` | `ZOTH_STATUS_TIMEOUT_S` | `4.0` | Wall-clock timeout budget in seconds (`0.1`–`60.0`) for parallel `zoth_status` probes. |
| — | `HERMES_PROFILE` | `hermes-zoth` | Default `sender` handle for `zoth_bridge_post` when `sender` is omitted. |

## Examples

Prompts that work directly in Hermes Agent:

```text
Find me a Zoth tool for building a regex and give me the link.
List local_cli tools in Zoth Studio related to AutoBot or Bot OS.
Which Zoth services are running on this machine, and which Ollama models are installed?
Pull the osint-scout-skill repository into tools/.
Broadcast a status update to the Sovereign Agent Bridge on topic catalog-sync.
```

### Sample Tool Responses

`zoth_studio_search {"query": "bot os", "execution_type": "local_cli", "limit": 2}`

```json
{
  "ok": true,
  "count": 1,
  "total_catalog": 87,
  "results": [
    {
      "id": "zoth-bot-os",
      "name": "Zoth Bot OS",
      "category": "Swarm & Core",
      "description": "Mobile-first PWA and desktop Command Deck (:8190) unifying Hermes, Antigravity (AGY), Chronicle Vault, Social Teach-by-Recording Playbooks, and Netlify Cove over local loopback and Tailscale HTTPS.",
      "version": "2.1.0",
      "execution_type": "local_cli",
      "local_port": 8190,
      "studio_url": "https://zoth.tech/tools/zoth-bot-os/",
      "github": "https://github.com/NullAITech/zoth-bot-os",
      "published": true,
      "source_owner": "1nc0gn30",
      "source_repo": "zoth-bot-os",
      "third_party": false,
      "monorepo": false,
      "score": 450
    }
  ],
  "categories": ["..."],
  "category_counts": {"...": 1},
  "execution_types": ["browser", "hybrid", "local-daemon", "local_cli", "webgpu"]
}
```

`zoth_studio_tool {"tool_id": "regex-droid"}` (typo returns suggestions)

```json
{
  "ok": false,
  "error": {
    "code": "unknown_tool",
    "message": "unknown tool id 'regex-droid'; use zoth_studio_search",
    "did_you_mean": ["regex-droid-builder"]
  }
}
```

`zoth_status {}` when no local services are started (services list abbreviated)

```json
{
  "ok": true,
  "host": "127.0.0.1",
  "up": 0,
  "total": 27,
  "healthy_count": 0,
  "unhealthy_count": 0,
  "timed_out_count": 0,
  "services": [
    {"name": "Zoth Studio UI", "port": 3000, "up": false},
    {"name": "Neuro memory daemon", "port": 8094, "up": false},
    {"name": "Zoth Bot OS", "port": 8190, "up": false},
    {"name": "Zoth AutoBot", "port": 8192, "up": false}
  ],
  "hermes_gateway": {
    "name": "Hermes Agent Gateway",
    "unit": "hermes-gateway.service",
    "port": null,
    "up": false,
    "http_status": null,
    "discovery": "unavailable",
    "active_state": "unavailable",
    "sub_state": "unknown",
    "pid": null,
    "socket_exists": false,
    "socket_path": "~/.hermes/gateway.sock",
    "health": null
  },
  "kvm": true,
  "hint": "Nothing is running. Start Zoth Studio with `npx @nullaitech/zoth studio`."
}
```

`zoth_bridge_post {"sender": "hermes-auditor", "topic": "health-check", "body": "All 87 catalog entries verified."}`

```json
{
  "ok": true,
  "status": 200,
  "bridge_response": {
    "status": "ok",
    "broadcast": {"broadcast_id": "...", "content": "All 87 catalog entries verified."}
  }
}
```

In the Hermes CLI banner:

```text
  zoth: zoth_studio_search, zoth_studio_tool, zoth_status, zoth_pull_tool, zoth_bridge_post, zoth_ecosystem_targets, zoth_growth_directories
```

### Source Flags

Search and tool results include `source_owner`, `source_repo`, `third_party`, and `monorepo`:

- `third_party: true`: catalog entry points to a GitHub owner outside `NullAITech` / `1nc0gn30` (currently 0 entries in the bundled 88-tool catalog; `ghidra-mcp-bridge` is a first-party `1nc0gn30` repository inspired by `LaurieWired/GhidraMCP`). When set, `zoth_pull_tool` returns `third_party_repo`; share the GitHub link instead.
- `monorepo: true`: tool lives inside `zoth-studio-v2` or `zoth-os`, so pulling clones the parent repository.
- `pull_command`: populated only for published `NullAITech` repos supported by `npx @nullaitech/zoth pull <repo>`.

### Errors

Every handler returns JSON and never raises. Failures have the shape `{"ok": false, "error": {"code": "...", "message": "..."}}`.

Error codes: `unknown_tool` (with `did_you_mean`), `unknown_category`, `bad_argument`, `not_published`, `bad_repo`, `git_missing`, `dest_outside_root`, `dest_exists`, `third_party_repo`, `git_failed`, `timeout`, `permission_denied`, `bridge_unreachable`, `catalog_unavailable`, `internal`.

## Keeping the Catalog Current

`data/studio_tools.json` is generated from Zoth Studio's registry (`src/data/toolsData.js` in [NullAITech/zoth-studio-v2](https://github.com/NullAITech/zoth-studio-v2), with automatic fallback to `public/api/tools.json`):

```bash
python3 scripts/sync_catalog.py --studio ../zoth-studio-v2           # regenerate + verify
python3 scripts/sync_catalog.py --studio ../zoth-studio-v2 --check   # CI: exit 1 if stale
```

The sync script keeps only public fields (`id`, `name`, `category`, `description`, `version`, `github`, `execution_type`, `local_port`, `published`, `studio_url`), verifies every Studio page returns HTTP 200 with a tool-specific `<title>` (refusing cross-host or scheme-downgrade redirects), runs `git ls-remote` on each repo (marking unreachable repos `published: false`), and fails non-zero if any field matches PII/secret/path patterns.

## Disclosures & Trust Model

- **Subprocesses (fixed argv, `shell=False`, `stdin=DEVNULL`):**
  - `zoth_pull_tool`: invokes `git` (`clone`, `fetch`, `checkout`, `pull`, `remote`, `symbolic-ref`, `rev-parse`) with strict safety config (`core.hooksPath=<os.devnull>`, `core.fsmonitor=false`, `core.symlinks=false`, `credential.helper=`, `protocol.file.allow=never`, `protocol.ext.allow=never`, `protocol.ssh.allow=never`, `submodule.recurse=false`), stripped environment (`GIT_TERMINAL_PROMPT=0`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=<os.devnull>`), and a shared 180 s wall-clock budget.
  - `zoth_status`: on Linux only, runs read-only `systemctl --user show hermes-gateway.service ...` (0.8 s timeout) and `ss -tlnp` (0.8 s timeout) when available on `PATH` to discover the local `hermes-gateway` loopback port.
  - Standalone optional CLI `bin/hermes-gateway` (not invoked by the Hermes plugin runtime): runs read-only `systemctl --user show` and `ss -tlnp` for `status`/`health`/`port`, and passes `list`/`doctor`/`<subcommand>` to the local `hermes` executable (refusing mutating flags on `doctor`/`list`).
- **Local filesystem reads outside `<HERMES_HOME>/plugin-data/zoth/`:**
  - Bundled catalog `data/studio_tools.json` (stat + UTF-8 read, thread-safe mtime/size reload).
  - `zoth_status`: existence-only checks on `<HERMES_HOME>/gateway.sock` and Linux `/dev/kvm`. Never reads `.env`, `auth.json`, or `config.yaml` directly.
  - `zoth_ecosystem_targets` / `zoth_growth_directories`: existence-only checks on workspace paths, `robots.txt`/`sitemap.xml`/`llms.txt`, and submission pack files under `ZOTH_WORKSPACE_ROOT` / `ZOTH_WORLD_DIR` / `ZOTH_GROWTH_HUB_DIR` (zero file content reads).
  - Standalone `bin/hermes-gateway`: stats `<HERMES_HOME>/state.db` size, checks `<HERMES_HOME>/gateway.sock`, and reads bounded (<= 256 KiB, non-symlink) non-secret platform/profile states from `<HERMES_HOME>/gateway_state.json`.
- **Network boundaries:**
  - `zoth_studio_tool` with `check_live=true` (default `false`) sends one HTTPS GET (8 s timeout, at most 2 same-origin redirects) to `https://zoth.tech/tools/<id>/`.
  - `zoth_status` and `zoth_bridge_post` strictly enforce loopback hosts (`127.0.0.1`, `localhost` verified to loopback IPs, `::1`), reject URL userinfo/control chars, bypass `HTTP_PROXY`/`HTTPS_PROXY`, refuse all HTTP redirects, and cap response reads at 64 KiB within a wall-clock deadline.
  - `zoth_pull_tool` clones/fetches from `https://github.com/<owner>/<repo>.git` only for published catalog entries owned by `NullAITech` or `1nc0gn30`.
- **Filesystem writes, credentials, telemetry, and updates:**
  - Writes are strictly confined to `<HERMES_HOME>/plugin-data/zoth/` (rejecting `..`, environment variables, UNC/drive-relative paths, NUL bytes, symlinked roots/ancestors/`.git`, gitfiles, `~/.hermes/skills`, and `~/.hermes/plugins`).
  - Telemetry and error outputs pass through `ctx.redact_text(text, force=True)` (when bound in Hermes) plus home-path and secret pattern/key redaction.
  - No background daemons, no self-updating code, no telemetry/analytics, no stored credentials, and no approval-gate bypasses.
  - See [SECURITY.md](SECURITY.md) for the full threat model, SSRF controls, NousResearch catalog rule compliance, and vulnerability disclosure policy.

## Portable `hermes-gateway` CLI Wrapper (`bin/hermes-gateway`)

This repository also ships the optional standalone `bin/hermes-gateway` read-only telemetry and passthrough wrapper (`v2.5.0`, installed in ZothOS at `/usr/local/bin/hermes-gateway` and `~/.local/bin/hermes-gateway`, not loaded by Hermes plugin runtime):

```bash
hermes-gateway status --json     # Read-only systemd + dynamic loopback port + profiles + advisories
hermes-gateway health --json     # Redacted /api/health + systemd active state (add --strict for exit 1 when down)
hermes-gateway port --json       # Dynamically discovered 127.0.0.1 loopback port (add --strict for exit 1 when absent)
hermes-gateway --version --json  # Wrapper version
hermes-gateway list              # Read-only passthrough to `hermes gateway list`
hermes-gateway doctor            # Read-only passthrough to `hermes doctor`
```

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for full release notes.

### 1.4.2
- Restricted numeric `service` filtering in `zoth_status` to known `SERVICES` ports or catalog-declared `local_port` entries (`#169103`).
- Updated Zoth Studio, ZothOS, ZothOS Lite, and ZothNet links to canonical `https://zoth.tech` routes.

### 1.4.1

- Added `healthy_count`, `unhealthy_count`, and `timed_out_count` integer summary counts to `zoth_status` JSON responses while preserving full backward compatibility with existing fields.
- Added read-only `/zoth doctor` slash subcommand reporting plugin version (`1.4.1`), catalog tool count, configured Studio/bridge URLs, timeout, enabled state, active config/env overrides, and local loopback service probe summary without mutating state or creating files.
- Added [SECURITY.md](SECURITY.md), [CHANGELOG.md](CHANGELOG.md), and the `docs/banner.png` header banner in `README.md`.
- Upgraded GitHub Actions workflows to `actions/checkout@v7`, `actions/setup-python@v7`, and `actions/setup-node@v7`.
- Expanded test coverage for all 5 `config_schema` keys via `ctx.get_config()`, `zoth_status` summary counts, `/zoth doctor`, hot-reload lifecycle (`register` -> `on_unload` -> `register`), multi-profile `HERMES_HOME` switching, and thread-safe concurrent tool calls.

### 1.4.0

- Upgraded to Hermes **Manifest v2** (`manifest_version: 2`, `api_version: 1`, `license`, `homepage`, `tags`, `optional_env`, and 5-key `config_schema` wired live via `ctx.get_config()` with `ctx.on_unload()` cleanup) while keeping `isolation.host_ready == true`.
- Added in-session `/zoth` slash command via `ctx.register_command`.
- Synced `data/studio_tools.json` to all **87 open-access Zoth Studio v2 tools** (85 verified public GitHub repos, including `zoth-autobot` `:8192`, `zothnet` `v1.3.0`, `zoth-bot-os` `v2.1.0`, `zoth-comfy-foundry`, and `zoth-obsidian-tracker`) and fixed `local-daemon` schema/filter parity.
- Hardened security across `tools.py`, `bin/hermes-gateway`, and `scripts/sync_catalog.py`: removed `expandvars` from `dest_dir`, closed clone-root and `.git`/gitfile symlink bypasses, added `_NoRedirect` + `HTTPException` handling to `bin/hermes-gateway`, fixed PID substring & local-column matching in `ss` parsers, hardened `_is_loopback_url` against userinfo/CRLF/DNS rebinding, added unified secret + `ctx.redact_text()` redaction, and added wall-clock budgets + `stdin=DEVNULL`.
- Upgraded search ranking (deterministic tie-breaking, camelCase & prefix tokenization, port matching, `c++`/`---` edge fixes), ergonomic search filters (`published_only`, `local_only`, `has_local_port`), thread-safe catalog reload, and `zoth_status` expanded daemon coverage (`:8110`, `:8114`, `:8136`, `:8192`, `:8765`, `:8797`, `:9393`, `:9494`) + optional `service`/`include_gateway`/`detailed` flags.
- Added tooling-only `pyproject.toml` (`--confcutdir=tests`) so bare `pytest` works from repo root with zero Hermes PM dependency declarations, plus comprehensive CLI and contract test suites.

### 1.3.0

- Synced `data/studio_tools.json` to 85 Zoth Studio v2 tools, adding `zoth-bot-os` (`:8190`) and `zoth-comfy-foundry`, plus `execution_type` and `local_port` fields on every entry.
- Added optional `execution_type` filtering to `zoth_studio_search` and projected `execution_type` / `local_port` in search and tool responses.
- Removed hardcoded personal paths from `tools.py`, replacing them with `os.path.expanduser` / `Path.home()` and env overrides.
- Hardened SSRF and loopback guards and added Zoth Bot OS (`:8190`) and Chronicle memory vault (`:8161`) to `zoth_status`.

### 1.2.0

- Added `zoth_bridge_post` (`http://127.0.0.1:8102/api/broadcast`), `zoth_ecosystem_targets`, and `zoth_growth_directories`.
- Synced catalog (then 83 tools) and aligned attribution to `1nc0gn30 (Zoth Studio)`.

### 1.1.4

- Fixed `ref` cloning/updating for branches, tags, and 40-char SHAs.
- Added `source_owner`, `source_repo`, `third_party`, and `monorepo` flags; blocked cloning third-party repos (`third_party_repo`).
- Added git hardening, parallel `zoth_status` probing with 4 s budget, 64 KB response cap, and catalog reload on mtime change.

### 1.1.3

- Synced catalog with Zoth Studio main (+6 tools) and merged into the Hermes plugin catalog.

## Development

```bash
pytest -v
hermes plugins validate . --install-deps
hermes plugins doctor . --ci
```

## License & Attribution

MIT © 2026 Neal Frazier Tech (1nc0gn30)

Engineered by Neal Frazier Tech (@1nc0gn30) • NullAI Platform · [github.com/1nc0gn30/hermes-zoth](https://github.com/1nc0gn30/hermes-zoth) · [nullai.tech](https://nullai.tech)

---

**Ecosystem:** [nullai.tech](https://nullai.tech) · [zoth.tech](https://zoth.tech) · [1nc0gn30.si](https://1nc0gn30.si) · [nealfrazier.tech](https://www.nealfrazier.tech)
