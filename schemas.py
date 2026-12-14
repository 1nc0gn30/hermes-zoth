"""Tool schemas for the Zoth plugin."""

STUDIO_SEARCH = {
    "name": "zoth_studio_search",
    "description": (
        "Find tools in Zoth Studio (https://zoth.nullai.tech), a free, open-access collection of "
        "87 in-browser, local CLI, and local-daemon developer, security, agent-safety, media, and "
        "creator tools by NullAITech. Offline: searches a bundled catalog. Returns id, name, "
        "category, description, version, execution_type, local_port, Studio page URL, GitHub "
        "source flags, plus total_catalog, category_counts, and execution_types. An empty query "
        "lists everything; results are ranked deterministically by keyword matches."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Words, port number, or slug to match against id, name, category, description, and local_port.",
            },
            "category": {
                "type": "string",
                "description": (
                    "Optional category filter: exact name (e.g. 'Security & Recon'), family prefix "
                    "('security', 'sec'), or keyword ('recon', 'seo', '3d', 'telemetry'). See returned categories list."
                ),
            },
            "execution_type": {
                "type": "string",
                "description": (
                    "Optional execution type filter: 'browser', 'local_cli', 'local-daemon', 'webgpu', "
                    "or 'hybrid' (hyphens and underscores accepted interchangeably)."
                ),
            },
            "published_only": {
                "type": "boolean",
                "description": "If true, return only tools with a verified public GitHub repository (default false).",
            },
            "local_only": {
                "type": "boolean",
                "description": "If true, return only tools that execute locally (local_cli, local-daemon, hybrid) (default false).",
            },
            "has_local_port": {
                "type": "boolean",
                "description": "If true, return only tools that define a local_port (default false).",
            },
            "limit": {"type": "integer", "description": "Max results (default 10, min 1, max 100)."},
        },
        "required": [],
    },
}

STUDIO_TOOL = {
    "name": "zoth_studio_tool",
    "description": (
        "Get details for one Zoth Studio tool by id, underscore/space variant, or friendly name "
        "(from zoth_studio_search): Studio URL, GitHub repo, execution_type, local_port, "
        "`npx @nullaitech/zoth pull <repo>` command (NullAITech repos only), and source flags "
        "(source_owner, source_repo, third_party, monorepo). check_live=true makes one HTTPS GET "
        "request to zoth.nullai.tech (at most 2 same-origin HTTPS redirects). Unknown ids return "
        "did_you_mean suggestions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "tool_id": {
                "type": "string",
                "description": "Tool id or friendly name from zoth_studio_search, e.g. 'regex-droid-builder' or 'JWT Inspector Guard'.",
            },
            "check_live": {
                "type": "boolean",
                "description": "HTTPS GET the Studio page and report HTTP status (default false).",
            },
        },
        "required": ["tool_id"],
    },
}

STATUS = {
    "name": "zoth_status",
    "description": (
        "Check which Zoth services are running on 127.0.0.1 in parallel: Zoth Studio UI (:3000), "
        "Neuro memory daemon (:8094), agent and security suite (:8095-8106, including bridge :8102, "
        "budget sentinel :8110, voice call :8114, AZOTH agent :8136), Chronicle memory vault (:8161), "
        "Zoth Bot OS (:8190), Zoth AutoBot (:8192), Zoth Relay (:8765), Vault daemon (:8787), "
        "Konsole relay (:8797), Zoth Civilization (:9393), Zoth Bounty (:9494), WebGen (:5173), "
        "Ollama (:11434, with installed model names), /dev/kvm availability (Linux), and read-only "
        "hermes-gateway.service telemetry (systemd active state, dynamic loopback port via ss -tlnp, "
        "redacted /api/health, and gateway.sock presence). Optional `service` also probes any "
        "catalog tool_id by its local_port. Returns up/total plus healthy_count, unhealthy_count, "
        "and timed_out_count summary counts; up=true indicates a TCP connection was accepted on "
        "127.0.0.1. Read-only, loopback-only, no proxies or redirects."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "service": {
                "type": "string",
                "description": "Optional filter by service name substring, TCP port number (e.g. '8192'), or catalog tool_id.",
            },
            "include_gateway": {
                "type": "boolean",
                "description": "Include read-only hermes-gateway.service probe (default true).",
            },
            "detailed": {
                "type": "boolean",
                "description": "Attach compact redacted health metadata per service when available (default false).",
            },
        },
        "required": [],
    },
}

PULL_TOOL = {
    "name": "zoth_pull_tool",
    "description": (
        "Download the source of one published Zoth Studio tool: shallow `git clone` from github.com "
        "into <HERMES_HOME>/plugin-data/zoth/<dest_dir>/<repo> (default dest_dir is tools), or "
        "`git pull --ff-only origin` if that checkout is already there. Returns destination path and "
        "git commit SHA. dest_dir is resolved under that plugin data directory, not the process "
        "working directory. Absolute paths, `..`, environment variables, symlinks, and segments that "
        "resolve anywhere else — including ~/.hermes/skills and ~/.hermes/plugins — are refused. "
        "Only repos listed in the catalog are allowed, and existing non-git folders or symlinked "
        ".git dirs are never overwritten. Only NullAITech/1nc0gn30 repos are cloned; third-party "
        "repos return third_party_repo. git runs with a minimal environment, repo hooks/symlinks/"
        "credential helpers disabled, file:// / ext:: / ssh transports blocked, and a 180 s budget."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "tool_id": {"type": "string", "description": "Tool id or friendly name from zoth_studio_search."},
            "dest_dir": {
                "type": "string",
                "description": (
                    "Directory under HERMES_HOME/plugin-data/zoth (default tools). "
                    "The repo is cloned to <that directory>/<repo>. "
                    "Absolute paths are accepted only when they resolve inside the same directory."
                ),
            },
            "ref": {
                "type": "string",
                "description": (
                    "Optional branch, tag, or full 40-character commit SHA. The checkout is detached at "
                    "that ref; calling again without ref moves it back to the default branch tip."
                ),
            },
        },
        "required": ["tool_id"],
    },
}

BRIDGE_POST = {
    "name": "zoth_bridge_post",
    "description": (
        "POST a structured message, progress update, audit report, or handoff (body max 64 KiB; "
        "metadata fields max 128 chars, control chars rejected) to the local Sovereign Agent Bridge "
        "at http://127.0.0.1:8102/api/broadcast (precedence: ZOTH_BRIDGE_URL env > plugin bridge_url "
        "setting > default). Loopback-only (127.0.0.1, localhost, or ::1), no proxies, no redirects."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "sender": {
                "type": "string",
                "description": "Sender agent handle (default HERMES_PROFILE or 'hermes-zoth', max 128 chars).",
            },
            "recipient": {
                "type": "string",
                "description": "Target agent or 'broadcast' (default 'broadcast', max 128 chars).",
            },
            "topic": {
                "type": "string",
                "description": "Short topic slug (default 'hermes-swarm-update', max 128 chars).",
            },
            "body": {
                "type": "string",
                "description": "Message or markdown report body (required, max 65536 UTF-8 bytes).",
            },
        },
        "required": ["body"],
    },
}

ECOSYSTEM_TARGETS = {
    "name": "zoth_ecosystem_targets",
    "description": (
        "Inspect the 6 Zoth / NullAI ecosystem products (ZothOS, ZothOS Lite, ZothNet, Zoth Studio, "
        "1nc0gn30 / World of Zoth, and NullAI Platform), returning resolved local workspace paths "
        "(under ZOTH_WORKSPACE_ROOT / plugin workspace_root or ~/NullAITech, plus ZOTH_WORLD_DIR / "
        "plugin world_dir or ~/Desktop/world-of-zoth for 1nc0gn30), GitHub repositories, production "
        "domains, existing local checkouts, and SEO/AEO file presence (robots.txt, sitemap.xml, llms.txt)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "product": {
                "type": "string",
                "description": "Optional filter: 'zothos', 'zothos-lite', 'zothnet', 'zoth-studio', '1nc0gn30', or 'nullai'. Empty lists all 6.",
            }
        },
        "required": [],
    },
}

GROWTH_DIRECTORIES = {
    "name": "zoth_growth_directories",
    "description": (
        "List launch directories, developer communities, blogs, and GitHub Awesome Lists for "
        "distributing ZothOS, ZothOS Lite, ZothNet, Zoth Studio, and hermes-zoth, returning "
        "submission URLs, channel types, status, resolved submission copy paths under "
        "ZOTH_GROWTH_HUB_DIR / plugin growth_hub_dir (default <workspace_root>/growth-distribution), "
        "and pack_exists status."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "channel_type": {
                "type": "string",
                "description": "Optional filter: 'directory', 'awesome-list', 'community', or 'blog'.",
            }
        },
        "required": [],
    },
}
