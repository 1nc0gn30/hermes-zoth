---
name: zoth-studio
description: Search the 87-tool Zoth Studio catalog, check local ZOTHOS services, pull public tool repos, broadcast to the local Sovereign Agent Bridge, and inspect Zoth/NullAI ecosystem targets and growth directories.
---

# Zoth Studio + ZOTHOS

1. Call `zoth_studio_search` with task keywords or a port number (e.g. `"regex"`, `"jwt"`, `"autobot"`, `"8192"`), optional `category` (exact name, family prefix like `"security"`, or keyword like `"recon"`/`"seo"`), optional `execution_type` (`"browser"`, `"local_cli"`, `"local-daemon"`, `"webgpu"`, `"hybrid"`), or boolean filters (`published_only`, `local_only`, `has_local_port`). An empty query lists the full 87-tool catalog.
2. Call `zoth_studio_tool` on the best match (accepts canonical id, underscore/space variant, or friendly name) and give the user its `studio_url`. Pass `check_live: true` only when the user asks to verify the live Studio URL. Browser tools run directly at `zoth.nullai.tech`; `local_cli` and `local-daemon` tools report their `local_port` (e.g. `zoth-bot-os` `:8190`, `zoth-autobot` `:8192`).
3. If the user wants source locally, offer `zoth_pull_tool` (clones published `NullAITech`/`1nc0gn30` repos under `<HERMES_HOME>/plugin-data/zoth/tools`, optional `ref` for branch/tag/40-char SHA; never allows paths under `~/.hermes/skills` or `~/.hermes/plugins`), or `npx @nullaitech/zoth studio` to run Studio on `http://127.0.0.1:3000`. If a tool returns `not_published`, share its `studio_url` instead.
4. On ZOTHOS or a local Zoth install, run `zoth_status` (optionally filtered by `service` name, port, or catalog `tool_id`, plus `include_gateway` / `detailed`) to verify which loopback services (Studio `:3000`, Neuro memory `:8094`, agent/security suite `:8095-8106`, Budget Sentinel `:8110`, Voice Call `:8114`, AZOTH `:8136`, Chronicle vault `:8161`, Bot OS `:8190`, AutoBot `:8192`, Relay `:8765`, Vault `:8787`, Konsole relay `:8797`, Civilization `:9393`, Bounty `:9494`, WebGen `:5173`, Ollama `:11434`, Linux `/dev/kvm`, and `hermes_gateway`) are accepting connections.
5. Use `zoth_bridge_post` (`body` required, <= 64 KiB; optional `sender`, `recipient`, `topic`) to broadcast structured status updates to the local Sovereign Agent Bridge (`http://127.0.0.1:8102/api/broadcast`).
6. Use `zoth_ecosystem_targets` (`zothos`, `zothos-lite`, `zothnet`, `zoth-studio`, `1nc0gn30`, `nullai`) and `zoth_growth_directories` (`directory`, `awesome-list`, `community`, `blog`) to inspect local workspace repositories, SEO/AEO file presence, and distribution channels. Users can also invoke `/zoth status|doctor|search|tool|ecosystem|growth|help` directly in chat.

## Guardrails & Error Recovery

- If a result has `third_party: true`, note it is an external repository and share the GitHub link instead of pulling it. If `monorepo: true`, tell the user the pull clones the parent repository (`zoth-studio-v2` or `zoth-os`).
- Never claim a local service or `hermes_gateway` is running unless `zoth_status` reports `up: true` for it.
- On `unknown_tool`, check `did_you_mean` or fall back to `zoth_studio_search`; on `unknown_category`, pick from the returned `categories` list; on `bridge_unreachable`, check port `:8102` with `zoth_status`.
