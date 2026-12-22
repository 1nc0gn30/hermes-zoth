# Changelog

All notable changes to **hermes-zoth** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.4.2] - 2026-12-22

- Restricted numeric `service` filtering in `zoth_status` to known `SERVICES` ports or catalog-declared `local_port` entries (per maintainer review note on NousResearch/hermes-agent#169103).
- Updated Zoth Studio, ZothOS, ZothOS Lite, and ZothNet URLs from `*.nullai.tech` to canonical `https://zoth.tech` routes (`sync_catalog.py`, `tools.py`, `schemas.py`, `data/studio_tools.json`, docs, and tests).

## [1.4.1] - 2026-12-14

### Added
- `zoth_status` now includes integer summary counts `healthy_count`, `unhealthy_count`, and `timed_out_count` alongside `up` and `total` while preserving full backward compatibility with all existing response fields.
- Read-only `/zoth doctor` slash subcommand reporting plugin version (`1.4.1`), bundled catalog tool count, configured Studio/bridge URLs, status timeout, enabled state, active config/env overrides, `git` availability, and local loopback service probe summary without mutating state or creating files.
- `PLUGIN_VERSION` in `tools.py` and `__version__` in `__init__.py` aligned with `plugin.yaml`, `server.json`, `glama.json`, `README.md`, and `CHANGELOG.md`.
- `SECURITY.md` documenting loopback-only SSRF controls, trust boundaries, NousResearch Rules 11/12/13/17 compliance invariants, no credential/secret file access, and responsible disclosure.
- `CHANGELOG.md` and embedded `docs/banner.png` header banner in `README.md`.
- Expanded tests covering all 5 `config_schema` keys via `ctx.get_config()`, `zoth_status` summary counts (`healthy_count`, `unhealthy_count`, `timed_out_count`), `/zoth doctor`, hot-reload lifecycle (`register` -> `on_unload` -> `register`), multi-profile `HERMES_HOME` switching, and thread-safe concurrent tool calls.

### Changed
- Upgraded `.github/workflows/ci.yml` actions to `actions/checkout@v7`, `actions/setup-python@v7`, and `actions/setup-node@v7`, with `NousResearch/hermes-agent/.github/actions/plugin-validate@main` targeting `path: .`.
- Updated `tests/test_tools.py` repository hygiene checks to include `SECURITY.md` and `CHANGELOG.md` while skipping binary assets such as `docs/banner.png`.

## [1.4.0] - 2026-12-13

### Added
- Upgraded to Hermes **Manifest v2** (`manifest_version: 2`, `api_version: 1`, `license`, `homepage`, `tags`, `optional_env`, and 5-key `config_schema` wired live via `ctx.get_config()` with `ctx.on_unload()` cleanup) while keeping `isolation.host_ready == true`.
- In-session `/zoth` slash command via `ctx.register_command` (`status`, `search`, `tool`, `ecosystem`, `growth`, `help`).
- Synced `data/studio_tools.json` to all **87 open-access Zoth Studio v2 tools** (85 verified public GitHub repos, including `zoth-autobot` `:8192`, `zothnet` `v1.3.0`, `zoth-bot-os` `v2.1.0`, `zoth-comfy-foundry`, and `zoth-obsidian-tracker`) and fixed `local-daemon` schema/filter parity.
- Expanded `zoth_status` loopback service coverage (`:8110`, `:8114`, `:8136`, `:8192`, `:8765`, `:8797`, `:9393`, `:9494`) plus optional `service`, `include_gateway`, and `detailed` parameters.
- Tooling-only `pyproject.toml` (`--confcutdir=tests`) with zero Hermes runtime dependency declarations, plus CLI (`tests/test_hermes_gateway_cli.py`) and contract (`tests/test_contracts.py`) test suites.

### Security & Hardening
- Removed `expandvars` from `dest_dir`, closed clone-root and `.git`/gitfile symlink bypasses, added `_NoRedirect` + `HTTPException` handling to `bin/hermes-gateway`, fixed PID substring and local-column matching in `ss` parsers, hardened `_is_loopback_url` against userinfo/CRLF/DNS rebinding, added unified secret + `ctx.redact_text()` redaction, and enforced wall-clock budgets + `stdin=DEVNULL`.
- Improved search ranking (deterministic tie-breaking, camelCase and prefix tokenization, port matching, `c++`/`---` edge fixes), ergonomic boolean search filters (`published_only`, `local_only`, `has_local_port`), and thread-safe catalog reload.

## [1.3.0]

- Synced `data/studio_tools.json` to 85 Zoth Studio v2 tools, adding `zoth-bot-os` (`:8190`) and `zoth-comfy-foundry`, plus `execution_type` and `local_port` fields on every entry.
- Added optional `execution_type` filtering to `zoth_studio_search` and projected `execution_type` / `local_port` in search and tool responses.
- Removed hardcoded personal paths from `tools.py`, replacing them with `os.path.expanduser` / `Path.home()` and env overrides.
- Hardened SSRF and loopback guards and added Zoth Bot OS (`:8190`) and Chronicle memory vault (`:8161`) to `zoth_status`.

## [1.2.0]

- Added `zoth_bridge_post` (`http://127.0.0.1:8102/api/broadcast`), `zoth_ecosystem_targets`, and `zoth_growth_directories`.
- Synced catalog (83 tools) and aligned attribution to `1nc0gn30 (Zoth Studio)`.

## [1.1.4]

- Fixed `ref` cloning/updating for branches, tags, and 40-char SHAs.
- Added `source_owner`, `source_repo`, `third_party`, and `monorepo` flags; blocked cloning third-party repos (`third_party_repo`).
- Added git hardening, parallel `zoth_status` probing with 4 s budget, 64 KB response cap, and catalog reload on mtime change.

## [1.1.3]

- Synced catalog with Zoth Studio main (+6 tools) and merged into the Hermes plugin catalog.

---

MIT © 2026 Neal Frazier Tech (1nc0gn30) · Engineered by Neal Frazier Tech (@1nc0gn30) • NullAI Platform
