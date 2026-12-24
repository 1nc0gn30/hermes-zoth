"""Handlers for the Zoth plugin. Each returns a JSON string and never raises."""

from __future__ import annotations

import difflib
import http.client
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

STUDIO_BASE = "https://zoth.tech"
PLUGIN_VERSION = "1.4.2"
_CATALOG_PATH = Path(__file__).parent / "data" / "studio_tools.json"
_catalog_lock = threading.Lock()
_catalog: list[dict[str, Any]] | None = None
_catalog_mtime: float = 0
_catalog_sig: tuple[Path, int, int] | None = None
_REQUIRED_CATALOG_FIELDS = ("id", "name", "category", "description")

# Optional Hermes PluginContext bound by register(ctx) and cleared on unload.
_ctx: Any = None


def bind_context(ctx: Any) -> None:
    """Bind or clear the active Hermes PluginContext (live config & redactor)."""
    global _ctx
    _ctx = ctx


def _plugin_config(key: str) -> Any:
    ctx = _ctx
    if ctx is None:
        return None
    getter = getattr(ctx, "get_config", None)
    if not callable(getter):
        return None
    try:
        return getter(key, None)
    except Exception:  # noqa: BLE001
        return None


# Loopback services documented in Zoth Studio's server/studio-api.mjs and ZOTHOS.
# Covers UI :3000, memory :8094, the full :8095-8106 agent/security suite,
# budget sentinel :8110, voice call :8114, AZOTH :8136, Chronicle memory vault :8161,
# Zoth Bot OS :8190, Zoth AutoBot :8192, Zoth Relay :8765, vault :8787, Konsole relay :8797,
# Zoth Civilization :9393, Zoth Bounty :9494, WebGen :5173, and Ollama :11434.
SERVICES = [
    ("Zoth Studio UI", 3000, "/"),
    ("Neuro memory daemon", 8094, "/health"),
    ("Agent egress sentinel", 8095, "/api/stats"),
    ("AudioCipher stego engine", 8096, "/health"),
    ("Agent mock twin", 8097, "/api/stats"),
    ("Agent prompt firewall", 8098, "/api/stats"),
    ("Schema illustrator studio", 8099, "/health"),
    ("PWA manifest builder", 8100, "/health"),
    ("Regex droid builder", 8101, "/health"),
    ("Sovereign agent bridge", 8102, "/api/health"),
    ("Anderson security sentinel", 8103, "/health"),
    ("Agent flight recorder", 8104, "/api/stats"),
    ("Agent capsule jail", 8105, "/api/stats"),
    ("Agent policy auditor", 8106, "/api/stats"),
    ("Agent budget sentinel", 8110, "/health"),
    ("Agent voice call", 8114, "/health"),
    ("AZOTH local agent", 8136, "/health"),
    ("Chronicle memory vault", 8161, "/health"),
    ("Zoth Bot OS", 8190, "/health"),
    ("Zoth AutoBot", 8192, "/health"),
    ("Zoth Relay (MCP bridge)", 8765, "/health"),
    ("Vault daemon", 8787, "/health"),
    ("Konsole relay (KDE D-Bus)", 8797, "/health"),
    ("Zoth Civilization", 9393, "/"),
    ("Zoth Bounty hub", 9494, "/health"),
    ("Zoth WebGen (Bolt.DIY)", 5173, "/api/health"),
    ("Ollama", 11434, "/api/tags"),
]

# Repos the plugin will clone. Both are 1nc0gn30 (Zoth Studio) accounts.
ALLOWED_OWNERS = {"nullaitech", "1nc0gn30"}
# Repos that hold many tools; pulling one of these fetches the whole project.
MONOREPOS = {"zoth-studio-v2", "zoth-os"}
STATUS_TOTAL_TIMEOUT = 4.0
PULL_TOTAL_TIMEOUT = 180.0
PROBE_MAX_BYTES = 64 * 1024
BRIDGE_MAX_BODY_BYTES = 64 * 1024
BRIDGE_MAX_FIELD_LEN = 128
_PROBE_SEMAPHORE = threading.BoundedSemaphore(32)

# Applied to every git call: no repo hooks, no symlinks, no fsmonitor, no credential helper,
# no file://, ext::, or ssh transports, no recursive submodules.
GIT_SAFE_CONFIG = [
    "-c", f"core.hooksPath={os.devnull}",
    "-c", "core.fsmonitor=false",
    "-c", "core.symlinks=false",
    "-c", "credential.helper=",
    "-c", "protocol.file.allow=never",
    "-c", "protocol.ext.allow=never",
    "-c", "protocol.ssh.allow=never",
    "-c", "submodule.recurse=false",
]
_ENV_PASSTHROUGH = (
    "PATH", "HOME", "LANG", "LC_ALL", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR",
    "COMSPEC", "PATHEXT", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "TMPDIR", "TEMP", "TMP",
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "GIT_SSL_CAINFO",
)
_SHA_RE = re.compile(r"[0-9a-fA-F]{40}")
_OWNER_REPO_RE = re.compile(r"[A-Za-z0-9._-]+")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_LOCAL_EXEC_TYPES = frozenset({"local_cli", "local-daemon", "hybrid"})
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[a-zA-Z])(?=[0-9]+[a-zA-Z])")
_TOKEN_RE = re.compile(r"[a-z0-9]+[+#]*")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_BODY_FORBIDDEN_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
BRIDGE_BROADCAST_URL = "http://127.0.0.1:8102/api/broadcast"


class _ProbeResult(tuple):
    """2-tuple (up, body) carrying optional HTTP telemetry attributes for backwards compatibility."""

    def __new__(
        cls,
        up: bool,
        body: Any,
        *,
        http_status: int | None = None,
        healthy: bool | None = None,
        latency_ms: float | None = None,
        probe_error: str | None = None,
    ):
        obj = super().__new__(cls, (up, body))
        obj.http_status = http_status
        obj.healthy = bool(up) if healthy is None else healthy
        obj.latency_ms = latency_ms
        obj.probe_error = probe_error
        return obj


def _source(t: dict) -> dict:
    """Owner/repo facts for a catalog entry, so the agent can tell users where code comes from."""
    gh = str(t.get("github") or "").strip()
    if not gh:
        return {"source_owner": None, "source_repo": None, "third_party": False, "monorepo": False}
    try:
        parsed = urllib.parse.urlsplit(gh)
    except ValueError:
        return {"source_owner": None, "source_repo": None, "third_party": False, "monorepo": False}
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() != "github.com"
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return {"source_owner": None, "source_repo": None, "third_party": False, "monorepo": False}
    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) < 2:
        return {"source_owner": None, "source_repo": None, "third_party": False, "monorepo": False}
    if ".." in segments or "." in segments:
        return {"source_owner": None, "source_repo": None, "third_party": False, "monorepo": False}
    owner = segments[0]
    repo = segments[1].removesuffix(".git")
    if (
        owner in {".", ".."}
        or repo in {".", ".."}
        or owner.startswith("-")
        or repo.startswith("-")
        or not _OWNER_REPO_RE.fullmatch(owner)
        or not _OWNER_REPO_RE.fullmatch(repo)
    ):
        return {"source_owner": None, "source_repo": None, "third_party": False, "monorepo": False}
    return {
        "source_owner": owner,
        "source_repo": repo,
        "third_party": owner.lower() not in ALLOWED_OWNERS,
        "monorepo": repo.lower() in MONOREPOS,
    }


def _pull_command(t: dict):
    """`npx @nullaitech/zoth pull <repo>`; the CLI takes the repo name and lists NullAITech repos only."""
    src = _source(t)
    if not t.get("published") or (src["source_owner"] or "").lower() != "nullaitech" or not src["source_repo"]:
        return None
    return f"npx @nullaitech/zoth pull {src['source_repo']}"


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Allow at most 2 redirects only when scheme and netloc remain identical."""

    max_redirections = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        orig = urllib.parse.urlsplit(req.full_url)
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        target = urllib.parse.urlsplit(resolved)
        if (
            target.scheme != orig.scheme
            or target.netloc != orig.netloc
            or target.username is not None
            or target.password is not None
        ):
            safe_host = target.hostname or "<invalid>"
            raise urllib.error.URLError(f"refusing cross-host or scheme-changing redirect to {target.scheme}://{safe_host}")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP redirects on loopback requests to prevent SSRF."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("refusing redirect on loopback request")


_same_host_opener = urllib.request.build_opener(_SameHostRedirect)
_loopback_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _is_loopback_url(url: str) -> bool:
    """Return True only for clean http(s) URLs targeting a local loopback host."""
    if not isinstance(url, str) or not url:
        return False
    if any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in url) or "\\" in url or "#" in url:
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return False
    if host == "localhost":
        try:
            infos = socket.getaddrinfo(host, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError:
            return False
        if not infos:
            return False
        for info in infos:
            addr = info[4][0].split("%", 1)[0]
            try:
                if not ipaddress.ip_address(addr).is_loopback:
                    return False
            except ValueError:
                return False
    return True


def _is_allowed_studio_url(url: str) -> bool:
    """Verify studio_url points strictly to STUDIO_BASE /tools/... with no userinfo or control chars."""
    if not isinstance(url, str) or not url:
        return False
    if any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in url) or "\\" in url:
        return False
    try:
        base = urllib.parse.urlsplit(STUDIO_BASE)
        target = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if (
        target.scheme != base.scheme
        or target.netloc != base.netloc
        or target.username is not None
        or target.password is not None
    ):
        return False
    return target.path.startswith("/tools/")


def _read_bounded(resp: Any, max_bytes: int, deadline: float) -> bytes:
    """Read up to max_bytes from an HTTP response within a monotonic wall-clock deadline."""
    chunks: list[bytes] = []
    remaining_bytes = max_bytes
    while remaining_bytes > 0:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("HTTP response read exceeded deadline")
        raw_fp = getattr(resp, "fp", None)
        sock = getattr(raw_fp, "raw", None)
        sock_obj = getattr(sock, "_sock", None)
        if sock_obj is not None and hasattr(sock_obj, "settimeout"):
            try:
                sock_obj.settimeout(max(0.05, left))
            except OSError:
                pass
        chunk = resp.read(min(4096, remaining_bytes))
        if not chunk:
            break
        chunks.append(chunk)
        remaining_bytes -= len(chunk)
    return b"".join(chunks)


def _err(code: str, message: str, **extra) -> str:
    return json.dumps({"ok": False, "error": {"code": code, "message": message, **extra}})


def _tools() -> list[dict[str, Any]]:
    """Load the bundled Studio catalog thread-safely, reloading when path/mtime/size changes."""
    global _catalog, _catalog_mtime, _catalog_sig
    with _catalog_lock:
        path = _CATALOG_PATH
        st = path.stat()
        sig = (path, st.st_mtime_ns, st.st_size)
        if _catalog is None or sig != _catalog_sig:
            raw_text = path.read_text(encoding="utf-8")
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError as e:
                raise ValueError(f"corrupt catalog JSON: {e}") from e
            if not isinstance(data, list) or not all(
                isinstance(row, dict)
                and all(isinstance(row.get(k), str) and row.get(k).strip() for k in _REQUIRED_CATALOG_FIELDS)
                for row in data
            ):
                raise ValueError("bundled catalog must be a list of tool objects")
            _catalog = data
            _catalog_mtime = st.st_mtime
            _catalog_sig = sig
        return list(_catalog)


def _canonical_key(text: Any) -> str:
    """Normalize id/name into a lowercase hyphenated slug, tolerating underscores, spaces, and punctuation."""
    cleaned = re.sub(r"['’`]", "", str(text or "").strip().lower())
    return re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")


def _norm_exec_type(val: Any) -> str:
    """Normalize execution_type separator/case variants (e.g. 'local_daemon' == 'local-daemon')."""
    return re.sub(r"[\s_-]+", "_", str(val or "").strip().lower()).strip("_")


def _query_tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _field_tokens(text: str) -> set[str]:
    toks = set(_TOKEN_RE.findall(text.lower()))
    split_text = _CAMEL_SPLIT_RE.sub(" ", text)
    if split_text != text:
        toks.update(_TOKEN_RE.findall(split_text.lower()))
    return toks


def _suggest(tool_id: Any) -> list[str]:
    if tool_id is None or isinstance(tool_id, bool) or not isinstance(tool_id, str):
        return []
    raw = tool_id.strip().lower()
    if not raw:
        return []
    canon = _canonical_key(raw)
    catalog = _tools()
    ids = [t["id"] for t in catalog]

    # 1. Prefer prefix matches on id (raw or canonicalized), shortest/alphabetical first
    prefix = [
        t["id"]
        for t in catalog
        if t["id"].lower().startswith(raw) or (canon and _canonical_key(t["id"]).startswith(canon))
    ]
    if prefix:
        prefix.sort(key=lambda tid: (len(tid), tid.lower()))
        return prefix[:3]

    # 2. Substring matches on friendly name or canonicalized id/name
    by_name = [
        t["id"]
        for t in catalog
        if raw in t["name"].lower()
        or (canon and (canon in _canonical_key(t["id"]) or canon in _canonical_key(t["name"])))
    ]
    if by_name:
        by_name.sort(key=lambda tid: (len(tid), tid.lower()))
        return by_name[:3]

    # 3. Close matches on IDs, supplemented by canonicalized friendly names (cutoff 0.6)
    close = difflib.get_close_matches(canon or raw, ids, n=3, cutoff=0.6)
    if len(close) < 3 and canon:
        name_to_id = {_canonical_key(t["name"]): t["id"] for t in catalog}
        for nm in difflib.get_close_matches(canon, list(name_to_id.keys()), n=3, cutoff=0.6):
            tid = name_to_id[nm]
            if tid not in close:
                close.append(tid)
    return close[:3]


def _find(tool_id: Any):
    if tool_id is None or isinstance(tool_id, bool) or not isinstance(tool_id, str):
        return None
    slug = tool_id.strip().lower()
    if not slug:
        return None
    catalog = _tools()
    # 1. Exact ID match (case-insensitive, whitespace-trimmed)
    for t in catalog:
        if t["id"].lower() == slug:
            return t
    # 2. Exact friendly name match
    for t in catalog:
        if t["name"].strip().lower() == slug:
            return t
    # 3. Canonicalized ID or friendly name match (underscore/space/punctuation tolerant)
    canon = _canonical_key(slug)
    if canon:
        for t in catalog:
            if _canonical_key(t["id"]) == canon:
                return t
        for t in catalog:
            if _canonical_key(t["name"]) == canon:
                return t
    return None


def _match_category(cat_filter: str, item_category: str) -> bool:
    if not cat_filter:
        return True
    cf = cat_filter.strip().lower()
    ic = item_category.strip().lower()
    if cf == ic or ic.startswith(cf + " &") or ic.startswith(cf + " "):
        return True
    cf_tokens = [tok for tok in re.findall(r"[a-z0-9]+", cf) if tok != "and"]
    if not cf_tokens:
        return False
    ic_tokens = set(re.findall(r"[a-z0-9]+", ic))
    return all(
        tok in ic_tokens or (len(tok) >= 3 and any(w.startswith(tok) for w in ic_tokens))
        for tok in cf_tokens
    )


def _score_tool(t: dict, query_words: list[str], raw_query: str) -> int:
    if not raw_query:
        return 1
    if not query_words:
        return 0

    t_id = t["id"].lower()
    t_name = t["name"].lower()
    t_cat = t["category"].lower()
    t_desc = t["description"].lower()
    t_port = str(t.get("local_port")) if t.get("local_port") is not None else ""

    unique_words = list(dict.fromkeys(query_words))
    norm_slug = "-".join(unique_words)
    norm_phrase = " ".join(unique_words)

    if raw_query == t_id or norm_slug == t_id:
        return 1000
    if raw_query == t_name or (norm_slug and norm_slug == _canonical_key(t_name)):
        return 950

    id_words = _field_tokens(t["id"])
    name_words = _field_tokens(t["name"])
    cat_words = _field_tokens(t["category"])
    desc_words = _field_tokens(t["description"])
    all_words = id_words | name_words | cat_words | desc_words
    if t_port:
        all_words.add(t_port)

    # Require all query terms to match at least one scored tier (AND requirement)
    for qw in unique_words:
        allow_prefix = len(qw) >= 3
        allow_id_sub = len(qw) >= 3 or (len(qw) >= 2 and any(c.isdigit() for c in qw))
        allow_desc_sub = len(qw) >= 4
        if qw in all_words:
            continue
        if allow_prefix and any(w.startswith(qw) for w in all_words):
            continue
        if allow_id_sub and (qw in t_id or qw in t_name):
            continue
        if allow_desc_sub and (qw in t_cat or qw in t_desc):
            continue
        return 0

    score = 0
    t_name_norm = " ".join(_query_tokens(t_name))
    t_desc_norm = " ".join(_query_tokens(t_desc))
    allow_phrase = (
        len(unique_words) >= 2
        or len(raw_query) >= 3
        or (len(raw_query) >= 2 and any(c.isdigit() for c in raw_query))
    )

    if allow_phrase and (raw_query in t_id or norm_slug in t_id):
        score += 200
    if allow_phrase and (raw_query in t_name or norm_phrase in t_name_norm):
        score += 100
    if len(unique_words) >= 2 and (raw_query in t_desc or norm_phrase in t_desc_norm):
        score += 30

    for qw in unique_words:
        allow_prefix = len(qw) >= 3
        allow_id_sub = len(qw) >= 3 or (len(qw) >= 2 and any(c.isdigit() for c in qw))
        allow_desc_sub = len(qw) >= 4

        if qw == t_id:
            score += 150
        elif qw in id_words:
            score += 80
        elif allow_prefix and any(w.startswith(qw) for w in id_words):
            score += 55
        elif allow_id_sub and qw in t_id:
            score += 40

        if qw in name_words:
            score += 50
        elif allow_prefix and any(w.startswith(qw) for w in name_words):
            score += 35
        elif allow_id_sub and qw in t_name:
            score += 25

        if qw in cat_words:
            score += 20
        elif allow_prefix and any(w.startswith(qw) for w in cat_words):
            score += 12
        elif allow_desc_sub and qw in t_cat:
            score += 8

        if qw in desc_words:
            score += 5
        elif allow_prefix and any(w.startswith(qw) for w in desc_words):
            score += 3
        elif allow_desc_sub and qw in t_desc:
            score += 2

        if t_port and qw == t_port:
            score += 120

    return score


def _parse_bool_flag(args: dict, key: str, default: bool = False) -> tuple[bool, str | None]:
    val = args.get(key)
    if val is None:
        return default, None
    if not isinstance(val, bool):
        return default, _err("bad_argument", f"{key} must be a boolean")
    return val, None


def studio_search(args: dict, **kwargs) -> str:
    """Search the bundled Zoth Studio catalog by keyword, category, execution_type, and flags."""
    try:
        args = args if isinstance(args, dict) else {}
        raw_q = str(args.get("query") or "").strip().lower()
        q_words = _query_tokens(raw_q)
        cat = str(args.get("category") or "").strip().lower()
        exec_type = str(args.get("execution_type") or "").strip().lower()

        published_only, err = _parse_bool_flag(args, "published_only", False)
        if err:
            return err
        local_only, err = _parse_bool_flag(args, "local_only", False)
        if err:
            return err
        has_local_port, err = _parse_bool_flag(args, "has_local_port", False)
        if err:
            return err

        raw_limit = args.get("limit")
        if isinstance(raw_limit, bool):
            return _err("bad_argument", "limit must be an integer")
        try:
            limit = 10 if raw_limit is None else max(1, min(int(raw_limit), 100))
        except (TypeError, ValueError):
            return _err("bad_argument", "limit must be an integer")

        catalog = _tools()
        cats = sorted({t["category"] for t in catalog})
        if cat:
            matching_cats = [c for c in cats if _match_category(cat, c)]
            if not matching_cats:
                return _err("unknown_category", f"no category {args.get('category')!r}", categories=cats)

        exec_types = sorted({str(t.get("execution_type") or "browser").lower() for t in catalog})
        exec_type_map = {_norm_exec_type(et): et for et in exec_types}
        canonical_exec_type = ""
        if exec_type:
            canonical_exec_type = exec_type_map.get(_norm_exec_type(exec_type), "")
            if not canonical_exec_type:
                return _err(
                    "bad_argument",
                    f"unknown execution_type {args.get('execution_type')!r}",
                    execution_types=exec_types,
                )

        cat_counts: dict[str, int] = {}
        for t in catalog:
            c = t["category"]
            cat_counts[c] = cat_counts.get(c, 0) + 1

        hits = []
        for t in catalog:
            if cat and not _match_category(cat, t["category"]):
                continue
            item_exec = str(t.get("execution_type") or "browser").lower()
            if canonical_exec_type and item_exec != canonical_exec_type:
                continue
            if published_only and not t.get("published"):
                continue
            if local_only and item_exec not in _LOCAL_EXEC_TYPES:
                continue
            if has_local_port and t.get("local_port") is None:
                continue
            score = _score_tool(t, q_words, raw_q)
            if score > 0:
                hits.append((score, t))
        hits.sort(key=lambda h: (-h[0], h[1]["id"].lower()))
        out = [
            {
                "id": t["id"],
                "name": t["name"],
                "category": t["category"],
                "description": t["description"],
                "version": t.get("version", "1.0.0"),
                "execution_type": t.get("execution_type", "browser"),
                "local_port": t.get("local_port"),
                "studio_url": t["studio_url"],
                "github": t["github"],
                "published": t["published"],
                **_source(t),
                "score": score,
            }
            for score, t in hits[:limit]
        ]
        return json.dumps({
            "ok": True,
            "count": len(hits),
            "total_catalog": len(catalog),
            "results": out,
            "categories": cats,
            "category_counts": {c: cat_counts[c] for c in cats},
            "execution_types": exec_types,
        })
    except (OSError, ValueError) as e:
        return _err("catalog_unavailable", f"could not read bundled catalog: {e}")
    except Exception as e:  # noqa: BLE001
        return _err("internal", f"search failed: {_redact_hermes_value(str(e))}")


def studio_tool(args: dict, **kwargs) -> str:
    """Return full metadata for a single Zoth Studio tool by id or friendly name."""
    try:
        args = args if isinstance(args, dict) else {}
        raw_id = args.get("tool_id")
        try:
            t = _find(raw_id)
            suggestions = [] if t else _suggest(raw_id)
        except (OSError, ValueError) as e:
            return _err("catalog_unavailable", f"could not read bundled catalog: {e}")
        if not t:
            is_empty = raw_id is None or (isinstance(raw_id, str) and not raw_id.strip())
            display_id = "<missing>" if is_empty else repr(raw_id)
            return _err(
                "unknown_tool",
                f"unknown tool id {display_id}; use zoth_studio_search",
                did_you_mean=suggestions,
            )
        res = {"ok": True, **t, **_source(t)}
        res["pull_command"] = _pull_command(t)
        if args.get("check_live"):
            studio_url = str(t.get("studio_url") or "")
            if not _is_allowed_studio_url(studio_url):
                res["live_status"] = "refused: studio_url outside zoth.tech"
            else:
                try:
                    req = urllib.request.Request(studio_url, headers={"User-Agent": "hermes-zoth-plugin"})
                    with _same_host_opener.open(req, timeout=8) as r:
                        res["live_status"] = r.status
                except urllib.error.HTTPError as e:
                    res["live_status"] = e.code
                    try:
                        e.close()
                    except Exception:  # noqa: BLE001
                        pass
                except Exception as e:  # noqa: BLE001
                    res["live_status"] = f"unreachable: {_redact_hermes_value(str(e))}"
        return json.dumps(res)
    except Exception as e:  # noqa: BLE001
        return _err("internal", _redact_hermes_value(str(e)))


def _probe(port: int, path: str, timeout: float = 1.5) -> _ProbeResult:
    """Probe a single 127.0.0.1 service without proxies or HTTP redirects."""
    t0 = time.monotonic()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=min(0.6, timeout)):
            pass
    except OSError:
        return _ProbeResult(False, None, http_status=None, healthy=False, latency_ms=None, probe_error=None)
    deadline = time.monotonic() + timeout
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            headers={"User-Agent": "hermes-zoth-plugin"},
        )
        with _loopback_opener.open(req, timeout=timeout) as r:
            status_code = getattr(r, "status", 200)
            body_bytes = _read_bounded(r, PROBE_MAX_BYTES, deadline)
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        body = None
        try:
            body = json.loads(body_bytes)
        except ValueError:
            body = None
        unhealthy_body = isinstance(body, dict) and (
            body.get("ok") is False
            or str(body.get("status") or "").lower() in {"error", "unhealthy", "degraded"}
        )
        healthy = (200 <= status_code < 300) and not unhealthy_body
        return _ProbeResult(True, body, http_status=status_code, healthy=healthy, latency_ms=latency_ms, probe_error=None)
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            e.close()
        except Exception:  # noqa: BLE001
            pass
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return _ProbeResult(True, None, http_status=code, healthy=False, latency_ms=latency_ms, probe_error=f"http_{code}")
    except urllib.error.URLError as e:
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        reason = "redirect_refused" if "redirect" in str(e).lower() else "http_error"
        return _ProbeResult(True, None, http_status=None, healthy=False, latency_ms=latency_ms, probe_error=reason)
    except (OSError, http.client.HTTPException, TimeoutError, ValueError):
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return _ProbeResult(True, None, http_status=None, healthy=False, latency_ms=latency_ms, probe_error="http_error")


_POSIX_HOME_RE = re.compile(r"(?:file://(?:localhost)?)?/(?:var/)?(?:home|Users|media)/[A-Za-z0-9._-]+(?=/|$|[\s\"',:;)\]}])")
_WIN_HOME_RE = re.compile(r"(?:file:///)?[A-Za-z]:[/\\]{1,2}Users[/\\]{1,2}[^/\\\"\'\s,:;)\]}]+")
_HERMES_SECRET_RES = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{12,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}"),
    re.compile(r"\b(?:hf|gsk|npm)_[A-Za-z0-9]{16,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@"),
)
_SAFE_TELEMETRY_KEYS = frozenset({
    "auth_required", "max_tokens", "token_count", "total_tokens",
    "prompt_tokens", "completion_tokens", "input_tokens", "output_tokens",
})
_SECRET_KEY_TOKENS = frozenset({
    "token", "secret", "password", "passwd", "passphrase", "apikey",
    "authorization", "credential", "credentials", "cookie", "env", "bearer",
})


def _is_secret_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    norm = re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")
    if not norm or norm in _SAFE_TELEMETRY_KEYS:
        return False
    if norm in _SECRET_KEY_TOKENS or norm in {"api_key", "private_key", "set_cookie", "x_api_key"}:
        return True
    parts = norm.split("_")
    if parts[-1] in {"token", "secret", "password", "passwd", "passphrase", "key", "cookie", "credentials"}:
        if parts[-1] == "key" and norm not in {"api_key", "private_key", "secret_key", "access_key", "signing_key", "master_key", "encryption_key"}:
            return any(p in {"api", "private", "secret", "auth", "access", "signing", "master", "encrypt"} for p in parts[:-1])
        return True
    return False


def _redact_text(text: str) -> str:
    out = text
    ctx = _ctx
    host_redactor = getattr(ctx, "redact_text", None) if ctx is not None else None
    if callable(host_redactor):
        try:
            red = host_redactor(out, force=True)
            if isinstance(red, str):
                out = red
        except Exception:  # noqa: BLE001
            pass
    try:
        home_str = str(Path.home())
        if len(home_str) > 1 and home_str in out:
            out = out.replace(home_str, "~")
    except Exception:  # noqa: BLE001
        pass
    out = _POSIX_HOME_RE.sub("~", out)
    out = _WIN_HOME_RE.sub("~", out)
    for pat in _HERMES_SECRET_RES:
        if pat.groups:
            out = pat.sub(r"\1[REDACTED]@", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


def _redact_hermes_value(value: Any, _depth: int = 0) -> Any:
    if _depth > 32:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, list):
        return [_redact_hermes_value(v, _depth + 1) for v in value]
    if isinstance(value, tuple):
        return [_redact_hermes_value(v, _depth + 1) for v in value]
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for k, v in value.items():
            rk = _redact_text(k) if isinstance(k, str) else k
            if _is_secret_key(k):
                out[rk] = "[REDACTED]"
            else:
                out[rk] = _redact_hermes_value(v, _depth + 1)
        return out
    return value


def _parse_hermes_loopback_port(ss_output: str, pid: int | None = None) -> int | None:
    """Discover a 127.0.0.1 LISTEN loopback TCP port owned by hermes-gateway (never 0.0.0.0)."""
    if not ss_output:
        return None
    valid_pid = pid if (isinstance(pid, int) and not isinstance(pid, bool) and pid > 0) else None
    pid_re = re.compile(rf"(?<![0-9])pid={valid_pid}(?![0-9])") if valid_pid else None
    fallback: int | None = None
    for line in ss_output.splitlines():
        tokens = line.strip().split()
        if len(tokens) < 5 or "LISTEN" not in tokens[:2]:
            continue
        local_addr = next((tok for tok in tokens if ":" in tok and not tok.startswith("users:")), None)
        if not local_addr:
            continue
        m = re.fullmatch(r"127\.0\.0\.1(?:%[A-Za-z0-9_.-]+)?:(\d{1,5})", local_addr)
        if not m:
            continue
        port = int(m.group(1))
        if not (1024 <= port <= 65535):
            continue
        if pid_re:
            if pid_re.search(line):
                return port
            continue
        if ('"hermes"' in line or '"hermes-gateway"' in line) and fallback is None:
            fallback = port
    return fallback


def _probe_hermes_gateway() -> dict[str, Any]:
    """Read-only probe of hermes-gateway.service, dynamic loopback port & /api/health."""
    unit = "hermes-gateway.service"
    systemd_active = False
    active_state = "unavailable"
    sub_state = "unknown"
    pid: int | None = None
    discovery = "unavailable"

    if sys.platform.startswith("linux"):
        if shutil.which("systemctl"):
            try:
                proc = subprocess.run(
                    ["systemctl", "--user", "show", unit, "-p", "ActiveState,SubState,MainPID", "--no-pager"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    stdin=subprocess.DEVNULL,
                    timeout=0.8,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    kv = {}
                    for line in proc.stdout.splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            kv[k.strip()] = v.strip()
                    active_state = kv.get("ActiveState") or "unknown"
                    sub_state = kv.get("SubState") or "unknown"
                    systemd_active = active_state == "active"
                    raw_pid = kv.get("MainPID", "")
                    if raw_pid.isdigit() and int(raw_pid) > 0:
                        pid = int(raw_pid)
            except (OSError, subprocess.TimeoutExpired):
                pass
    else:
        active_state = "unsupported_platform"
        discovery = "unsupported_platform"

    port: int | None = None
    if sys.platform.startswith("linux") and shutil.which("ss"):
        try:
            ss_proc = subprocess.run(
                ["ss", "-tlnp"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=0.8,
                check=False,
            )
            if ss_proc.returncode == 0 and ss_proc.stdout:
                port = _parse_hermes_loopback_port(ss_proc.stdout, pid=pid)
                if port is not None:
                    discovery = "systemd+ss" if pid is not None else "ss"
        except (OSError, subprocess.TimeoutExpired):
            pass

    health = None
    health_up = False
    http_status: int | None = None
    if port is not None:
        res = _probe(port, "/api/health", timeout=1.0)
        up, body = res[0], res[1]
        http_status = getattr(res, "http_status", None)
        if isinstance(body, dict):
            health = _redact_hermes_value({
                "ok": bool(body.get("ok")),
                "version": body.get("displayVersion") or body.get("version"),
                "auth_required": body.get("auth_required"),
            })
            health_up = bool(up and (http_status is None or 200 <= http_status < 300) and body.get("ok") is not False)
        else:
            health_up = bool(up and http_status is not None and 200 <= http_status < 300)

    sock_path = _hermes_home() / "gateway.sock"
    socket_exists = False
    try:
        socket_exists = sock_path.exists()
    except OSError:
        pass

    return _redact_hermes_value({
        "name": "Hermes Agent Gateway",
        "unit": unit,
        "port": port,
        "up": bool(systemd_active or health_up),
        "http_status": http_status,
        "discovery": discovery,
        "active_state": active_state,
        "sub_state": sub_state,
        "pid": pid,
        "socket_exists": socket_exists,
        "socket_path": str(sock_path),
        "health": health,
    })


def _resolve_status_timeout() -> float:
    raw = os.environ.get("ZOTH_STATUS_TIMEOUT_S", "").strip()
    candidate: Any = raw if raw else _plugin_config("status_timeout_s")
    if candidate is not None and not isinstance(candidate, bool):
        try:
            val = float(candidate)
            if math.isfinite(val) and val > 0:
                return max(0.1, min(val, 60.0))
        except (TypeError, ValueError):
            pass
    return STATUS_TOTAL_TIMEOUT


def _select_services(service_filter: Any) -> tuple[list[tuple[str, int, str]], str | None]:
    if service_filter is None or (isinstance(service_filter, str) and not service_filter.strip()):
        return list(SERVICES), None
    if isinstance(service_filter, bool) or not isinstance(service_filter, (str, int)):
        return [], _err("bad_argument", "service filter must be a string or port number")
    raw = str(service_filter).strip()
    if raw.isdigit():
        port = int(raw)
        if not (1 <= port <= 65535):
            return [], _err("bad_argument", f"service port out of range: {port}")
        matched = [s for s in SERVICES if s[1] == port]
        if matched:
            return matched, None
        # Allow catalog tools that explicitly declare this loopback port (per #169103)
        try:
            for item in _tools():
                if isinstance(item.get("local_port"), int) and item["local_port"] == port:
                    return [(item["name"], port, "/health")], None
        except (OSError, ValueError):
            pass
        return [], _err(
            "bad_argument",
            f"unknown service port {port}; pass a known ZOTHOS service or catalog local_port",
        )
    low = raw.lower()
    matched = [s for s in SERVICES if low in s[0].lower()]
    if matched:
        return matched, None
    # Fall back to any catalog tool that declares a local_port
    try:
        t = _find(raw)
    except (OSError, ValueError):
        t = None
    if t and isinstance(t.get("local_port"), int):
        return [(t["name"], t["local_port"], "/health")], None
    return [], _err("bad_argument", f"no service matching {raw!r}")


def _compact_health(body: Any) -> dict[str, Any] | None:
    if not isinstance(body, dict):
        return None
    allow = ("ok", "status", "service", "version", "uptime_seconds", "uptime")
    picked = {k: body[k] for k in allow if k in body}
    return _redact_hermes_value(picked) if picked else None


def status(args: dict, **kwargs) -> str:
    """Probe local ZOTHOS / Zoth loopback services in parallel within a bounded wall-clock budget."""
    try:
        args = args if isinstance(args, dict) else {}
        include_gateway, err = _parse_bool_flag(args, "include_gateway", True)
        if err:
            return err
        detailed, err = _parse_bool_flag(args, "detailed", False)
        if err:
            return err
        targets, err = _select_services(args.get("service"))
        if err:
            return err

        budget = _resolve_status_timeout()
        results: dict[int, Any] = {}
        gw_box: dict[str, Any] = {}
        lock = threading.Lock()
        total_tasks = len(targets) + (1 if include_gateway else 0)
        remaining = [total_tasks]
        all_done = threading.Event()
        if total_tasks == 0:
            all_done.set()

        def _mark_done():
            with lock:
                remaining[0] -= 1
                if remaining[0] <= 0:
                    all_done.set()

        def _run_service(idx: int, port: int, path: str):
            acquired = _PROBE_SEMAPHORE.acquire(timeout=budget)
            if not acquired:
                _mark_done()
                return
            try:
                res = _probe(port, path)
                with lock:
                    results[idx] = res
            except Exception:  # noqa: BLE001
                with lock:
                    results[idx] = _ProbeResult(False, None, healthy=False, probe_error="probe_exception")
            finally:
                _PROBE_SEMAPHORE.release()
                _mark_done()

        def _run_gateway():
            acquired = _PROBE_SEMAPHORE.acquire(timeout=budget)
            if not acquired:
                _mark_done()
                return
            try:
                gw = _probe_hermes_gateway()
                with lock:
                    gw_box["value"] = gw
            except Exception:  # noqa: BLE001
                pass
            finally:
                _PROBE_SEMAPHORE.release()
                _mark_done()

        for idx, (_, port, path) in enumerate(targets):
            threading.Thread(target=_run_service, args=(idx, port, path), daemon=True).start()
        if include_gateway:
            threading.Thread(target=_run_gateway, daemon=True).start()

        all_done.wait(timeout=budget)

        rows = []
        with lock:
            snap_results = dict(results)
            snap_gw = gw_box.get("value")

        for idx, (name, port, _) in enumerate(targets):
            if idx in snap_results:
                res = snap_results[idx]
                up, body = bool(res[0]), res[1]
                row: dict[str, Any] = {"name": name, "port": port, "up": up}
                http_status = getattr(res, "http_status", None)
                latency_ms = getattr(res, "latency_ms", None)
                probe_error = getattr(res, "probe_error", None)
                healthy = getattr(res, "healthy", up)
                if http_status is not None:
                    row["http_status"] = http_status
                if latency_ms is not None:
                    row["latency_ms"] = latency_ms
                if up:
                    row["healthy"] = bool(healthy)
                if probe_error:
                    row["probe_error"] = probe_error
                if detailed and up:
                    compact = _compact_health(body)
                    if compact:
                        row["health"] = compact
            else:
                up, body = False, None
                row = {"name": name, "port": port, "up": False, "timed_out": True}
            if name == "Ollama" and up and isinstance(body, dict):
                row["models"] = _redact_hermes_value(
                    [m.get("name") for m in body.get("models", []) if isinstance(m, dict) and m.get("name")]
                )
            rows.append(row)

        if include_gateway:
            if snap_gw is not None:
                hermes_gw = snap_gw
            else:
                hermes_gw = {
                    "name": "Hermes Agent Gateway",
                    "unit": "hermes-gateway.service",
                    "port": None,
                    "up": False,
                    "timed_out": True,
                    "socket_path": "~/.hermes/gateway.sock",
                    "socket_exists": False,
                    "health": None,
                }
        else:
            hermes_gw = None

        healthy_count = sum(1 for r in rows if r.get("healthy") is True)
        unhealthy_count = sum(1 for r in rows if r.get("healthy") is False)
        timed_out_count = sum(1 for r in rows if r.get("timed_out") is True)
        gw_up = bool(isinstance(hermes_gw, dict) and hermes_gw.get("up"))
        return json.dumps({
            "ok": True,
            "host": "127.0.0.1",
            "up": sum(1 for r in rows if r["up"]),
            "total": len(rows),
            "healthy_count": healthy_count,
            "unhealthy_count": unhealthy_count,
            "timed_out_count": timed_out_count,
            "services": rows,
            "hermes_gateway": hermes_gw,
            "kvm": sys.platform.startswith("linux") and Path("/dev/kvm").exists(),
            "hint": None if (any(r["up"] for r in rows) or gw_up) else
            "Nothing is running. Start Zoth Studio with `npx @nullaitech/zoth studio`.",
        })
    except Exception as e:  # noqa: BLE001
        return _err("internal", _redact_hermes_value(str(e)))


def _fallback_hermes_home() -> Path:
    """Used only when this plugin is imported outside Hermes (unit tests)."""
    raw = os.environ.get("HERMES_HOME", "").strip()
    if raw:
        return Path(os.path.expanduser(os.path.expandvars(raw)))
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / "hermes"
    return Path.home() / ".hermes"


def _hermes_home() -> Path:
    """Active Hermes home: ``get_hermes_home()`` when Hermes is installed."""
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        return _fallback_hermes_home()
    return Path(get_hermes_home()).expanduser()


def _mkdir_under_hermes(path: Path) -> None:
    """Create directory under HERMES_HOME via Hermes helper when available."""
    try:
        from hermes_constants import mkdir_under_hermes_home
        mkdir_under_hermes_home(path)
    except ImportError:
        path.mkdir(parents=True, exist_ok=True)


def _expected_clone_root(hermes: Path) -> Path:
    """Canonical expected root ``<HERMES_HOME>/plugin-data/zoth`` without following root symlinks."""
    return hermes / "plugin-data" / "zoth"


def _clone_root() -> Path:
    """Only tree ``zoth_pull_tool`` may write: ``<HERMES_HOME>/plugin-data/zoth``."""
    return (_hermes_home().resolve() / "plugin-data" / "zoth").resolve()


def _strict_child(path: Path, root: Path) -> bool:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    return bool(rel.parts)


def _has_symlink_ancestor(path: Path, stop_at: Path) -> bool:
    """Return True if *path* or any existing ancestor down to *stop_at* is a symlink."""
    cur = path
    while True:
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
        if cur == stop_at or cur.parent == cur:
            break
        cur = cur.parent
    return False


def _clone_dest_allowed(dest: Path, root: Path, hermes: Path) -> bool:
    """True only when plugin-data/zoth has no symlink escapes and dest is strictly inside it."""
    plugin_data = hermes / "plugin-data"
    expected_root = _expected_clone_root(hermes)
    if plugin_data.is_symlink() or expected_root.is_symlink():
        return False
    if expected_root.resolve() != expected_root or root != expected_root:
        return False
    if not _strict_child(dest, expected_root):
        return False
    try:
        rel_hermes = dest.relative_to(hermes)
    except ValueError:
        return False
    if len(rel_hermes.parts) < 3:
        return False
    if rel_hermes.parts[0].lower() in {"skills", "plugins"}:
        return False
    if rel_hermes.parts[0] != "plugin-data" or rel_hermes.parts[1] != "zoth":
        return False
    return True


def _validate_dest_dir_raw(raw: Any) -> tuple[str | None, str | None]:
    """Validate raw dest_dir syntactically BEFORE calling .resolve() (blocks env vars, NUL, UNC, drive-relative)."""
    if raw is None:
        return "tools", None
    if isinstance(raw, bool) or not isinstance(raw, str):
        return None, _err("bad_argument", "dest_dir must be a string")
    text = raw.strip()
    if text == "":
        return "tools", None
    if "\x00" in text or any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
        return None, _err("bad_argument", "dest_dir contains invalid control characters")
    if "$" in text or "%" in text:
        return None, _err("bad_argument", "dest_dir must not contain environment variable references")
    if text.startswith("\\\\") or text.startswith("//"):
        return None, _err("bad_argument", "UNC paths are not allowed for dest_dir")
    if sys.platform != "win32" and "\\" in text:
        return None, _err("bad_argument", "backslashes are not allowed in dest_dir")
    if text.startswith("~") and not (text == "~" or text.startswith("~/") or (sys.platform == "win32" and text.startswith("~\\"))):
        return None, _err("bad_argument", "user-scoped tilde expansion is not allowed in dest_dir")
    cand = Path(text)
    if (cand.drive and not cand.is_absolute()) or (cand.root and not cand.is_absolute()):
        return None, _err("bad_argument", "drive-relative or rooted-relative paths are not allowed for dest_dir")
    return text, None


def _resolve_clone_dest(dest_dir: str, repo: str, expected_root: Path) -> tuple[Path, Path]:
    """Resolve ``dest_dir / repo`` under expected_root, returning (unresolved_candidate, resolved_dest)."""
    if dest_dir == "~":
        candidate = Path.home()
    elif dest_dir.startswith("~/") or (sys.platform == "win32" and dest_dir.startswith("~\\")):
        candidate = Path.home() / dest_dir[2:]
    else:
        candidate = Path(dest_dir)
    raw_parent = candidate if candidate.is_absolute() else (expected_root / candidate)
    raw_dest = raw_parent / repo
    return raw_dest, raw_dest.resolve()


def _dest_refused(root: Path) -> str:
    return _err(
        "dest_outside_root",
        "refusing to clone outside the zoth plugin data directory "
        f"({root}). Pass a relative dest_dir such as 'tools', or an absolute path inside that directory. "
        "Paths under the Hermes skills or plugins directories are not allowed.",
        root=str(root),
    )


def _git_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_PASSTHROUGH if k in os.environ}
    env.update({
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
    })
    return env


def _repo_url(t: dict) -> str:
    src = _source(t)
    if not src["source_owner"] or not src["source_repo"]:
        raise ValueError("invalid github repository URL")
    return f"https://github.com/{src['source_owner']}/{src['source_repo']}.git"


def _valid_ref(ref: str) -> bool:
    return (
        bool(ref)
        and len(ref) <= 256
        and not ref.startswith(("-", "/"))
        and not ref.endswith(("/", ".", ".lock"))
        and ".." not in ref
        and "//" not in ref
        and "@{" not in ref
        and re.fullmatch(r"[A-Za-z0-9._/-]+", ref) is not None
    )


class _GitError(Exception):
    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code, self.message, self.extra = code, message, extra


def _git(args: list[str], env: dict[str, str], log: list[str], timeout: float = 180.0, deadline: float | None = None) -> str:
    effective_timeout = timeout
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise _GitError("timeout", f"git exceeded total {int(PULL_TOTAL_TIMEOUT)} s budget", command=" ".join(["git", *args]))
        effective_timeout = min(timeout, left)
    cmd = ["git", *GIT_SAFE_CONFIG, *args]
    shown = " ".join(["git", *args])
    log.append(shown)
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=effective_timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise _GitError("timeout", f"git took longer than {int(effective_timeout)} s", command=shown)
    if p.returncode != 0:
        raise _GitError(
            "git_failed",
            f"git exited {p.returncode}",
            command=shown,
            output=_redact_text((p.stdout + p.stderr)[-2000:]),
        )
    return p.stdout


def pull_tool(args: dict, **kwargs) -> str:
    """Shallow-clone or fast-forward update one published NullAITech/1nc0gn30 repo under HERMES_HOME."""
    try:
        args = args if isinstance(args, dict) else {}
        raw_id = args.get("tool_id")
        try:
            t = _find(raw_id)
            suggestions = [] if t else _suggest(raw_id)
        except (OSError, ValueError) as e:
            return _err("catalog_unavailable", f"could not read bundled catalog: {e}")
        if not t:
            is_empty = raw_id is None or (isinstance(raw_id, str) and not raw_id.strip())
            display_id = "<missing>" if is_empty else repr(raw_id)
            return _err(
                "unknown_tool",
                f"unknown tool id {display_id}; use zoth_studio_search",
                did_you_mean=suggestions,
            )
        gh = str(t.get("github") or "")
        if not t.get("published") or not gh.startswith("https://github.com/"):
            return _err(
                "not_published",
                f"{t['id']} has no public GitHub repo; use its Studio page instead",
                studio_url=t.get("studio_url"),
            )
        src = _source(t)
        repo = src["source_repo"] or ""
        if not src["source_owner"] or repo in {"", ".", ".."} or repo.startswith("-") or not _OWNER_REPO_RE.fullmatch(repo):
            return _err("bad_repo", f"unexpected repo name {repo!r}")
        if src["third_party"]:
            return _err(
                "third_party_repo",
                f"{t['id']} points to {src['source_owner']}/{repo}, which is not a NullAITech repo; "
                "this plugin only clones NullAITech/1nc0gn30 repos. Give the user the GitHub link instead.",
                github=t["github"],
            )

        ref = args.get("ref")
        ref_str = None
        if ref is not None:
            if isinstance(ref, bool) or not isinstance(ref, str):
                return _err("bad_argument", f"invalid ref {ref!r}")
            if ref.strip() != "":
                ref_str = ref.strip()
                if not _valid_ref(ref_str):
                    return _err("bad_argument", f"invalid ref {ref!r}")

        dest_dir_clean, err = _validate_dest_dir_raw(args.get("dest_dir"))
        if err:
            return err

        hermes = _hermes_home().resolve()
        expected_root = _expected_clone_root(hermes)
        root = _clone_root()
        raw_dest, dest = _resolve_clone_dest(dest_dir_clean, repo, expected_root)
        if not _clone_dest_allowed(dest, root, hermes):
            return _dest_refused(expected_root)
        if raw_dest.is_symlink() or _has_symlink_ancestor(raw_dest, expected_root):
            return _dest_refused(expected_root)
        if shutil.which("git") is None:
            return _err("git_missing", "git is not installed or not on PATH")

        env = _git_env()
        try:
            url = _repo_url(t)
        except ValueError as e:
            return _err("bad_repo", str(e))
        log: list[str] = []
        d = str(dest)
        is_sha = bool(ref_str and _SHA_RE.fullmatch(ref_str))
        deadline = time.monotonic() + PULL_TOTAL_TIMEOUT
        try:
            git_dir = dest / ".git"
            if git_dir.is_symlink():
                return _dest_refused(expected_root)
            if git_dir.exists():
                if not git_dir.is_dir():
                    return _err("dest_exists", f"{dest} has a non-directory .git file (gitfile); refusing to touch it")
                toplevel = _git(["-C", d, "rev-parse", "--show-toplevel"], env, log, 10, deadline).strip()
                abs_git = _git(["-C", d, "rev-parse", "--absolute-git-dir"], env, log, 10, deadline).strip()
                if toplevel and Path(toplevel).resolve() != dest:
                    return _dest_refused(expected_root)
                if abs_git and Path(abs_git).resolve() != git_dir.resolve():
                    return _dest_refused(expected_root)
                origin = _git(["-C", d, "remote", "get-url", "origin"], env, log, 10, deadline).strip()
                if origin.rstrip("/").removesuffix(".git").lower() != url.removesuffix(".git").lower():
                    return _err(
                        "dest_exists",
                        f"{dest} is a checkout of {_redact_text(origin)!r}, not {url}; refusing to touch it",
                    )
                if ref_str:
                    _git(["-C", d, "fetch", "--depth", "1", "--", "origin", ref_str], env, log, 180, deadline)
                    _git(["-C", d, "checkout", "--detach", "FETCH_HEAD"], env, log, 60, deadline)
                else:
                    try:
                        _git(["-C", d, "symbolic-ref", "-q", "HEAD"], env, log, 10, deadline)
                        on_branch = True
                    except _GitError:
                        on_branch = False
                    if on_branch:
                        _git(["-C", d, "pull", "--ff-only", "origin"], env, log, 180, deadline)
                    else:
                        # Previously pinned (detached) checkout: move back to the default branch tip.
                        _git(["-C", d, "fetch", "--depth", "1", "--", "origin", "HEAD"], env, log, 180, deadline)
                        _git(["-C", d, "checkout", "--detach", "FETCH_HEAD"], env, log, 60, deadline)
            elif dest.exists() or dest.is_symlink():
                return _err("dest_exists", f"{dest} exists and is not a git checkout; refusing to overwrite")
            else:
                _mkdir_under_hermes(dest.parent)
                if not _clone_dest_allowed(dest.parent.resolve() / repo, _clone_root(), _hermes_home().resolve()):
                    return _dest_refused(expected_root)
                if ref_str and not is_sha:
                    _git(["clone", "--depth", "1", "--branch", ref_str, "--", url, d], env, log, 180, deadline)
                else:
                    _git(["clone", "--depth", "1", "--", url, d], env, log, 180, deadline)
                    if is_sha:
                        _git(["-C", d, "fetch", "--depth", "1", "--", "origin", ref_str], env, log, 180, deadline)
                        _git(["-C", d, "checkout", "--detach", "FETCH_HEAD"], env, log, 60, deadline)
            sha = _git(["-C", d, "rev-parse", "HEAD"], env, log, 10, deadline).strip()
        except _GitError as e:
            return _err(e.code, e.message, **e.extra)

        res: dict[str, Any] = {
            "ok": True,
            "path": d,
            "command": log[0] if log else None,
            "commands": log,
            "commit": sha if _SHA_RE.fullmatch(sha) else None,
            "source": f"github.com/{src['source_owner']}/{repo}",
            "monorepo": src["monorepo"],
        }
        if ref_str:
            res["ref"] = ref_str
        return json.dumps(res)
    except FileNotFoundError as e:
        return _err("permission_denied", _redact_text(str(e)))
    except PermissionError as e:
        return _err("permission_denied", _redact_text(str(e)))
    except Exception as e:  # noqa: BLE001
        return _err("internal", _redact_text(str(e)))


def _resolve_dir_setting(env_name: str, config_key: str, default_path: Path) -> Path:
    raw = os.environ.get(env_name, "").strip()
    if raw:
        return Path(os.path.expanduser(os.path.expandvars(raw)))
    cfg = _plugin_config(config_key)
    if isinstance(cfg, str) and cfg.strip():
        return Path(os.path.expanduser(cfg.strip()))
    return default_path


def _workspace_root() -> Path:
    """Resolve local Zoth/NullAI workspace root via ZOTH_WORKSPACE_ROOT, plugin setting, or ~/NullAITech."""
    return _resolve_dir_setting("ZOTH_WORKSPACE_ROOT", "workspace_root", Path.home() / "NullAITech")


def _growth_hub_dir() -> Path:
    """Resolve local growth-distribution directory via ZOTH_GROWTH_HUB_DIR, plugin setting, or <workspace>/growth-distribution."""
    return _resolve_dir_setting("ZOTH_GROWTH_HUB_DIR", "growth_hub_dir", _workspace_root() / "growth-distribution")


def _world_of_zoth_dir() -> Path:
    """Resolve local World of Zoth directory via ZOTH_WORLD_DIR, plugin setting, or ~/Desktop/world-of-zoth."""
    return _resolve_dir_setting("ZOTH_WORLD_DIR", "world_dir", Path.home() / "Desktop" / "world-of-zoth")


ECOSYSTEM_PRODUCTS = [
    {
        "id": "zothos",
        "name": "ZOTHOS (Sovereign Debian 13 AI Workstation OS)",
        "domain": "https://zoth.tech/os",
        "github": "https://github.com/NullAITech/zoth-os",
        "website_github": "https://github.com/NullAITech/zoth-os-website",
        "workspace_repos": ["zoth-os", "zoth-os-website"],
        "public_relpath": "zoth-os-website/public",
        "focus": "Debian 13 Trixie Live ISO, KDE Plasma 6 + XFCE4 workstation, pre-wired local daemons (:8094-:8106, :8161, :8190, :8192), CLI binaries, and zoth.tech/os website.",
    },
    {
        "id": "zothos-lite",
        "name": "ZOTHOS Lite (Portable Browser & Sovereign OS)",
        "domain": "https://zoth.tech/lite",
        "github": "https://github.com/NullAITech/zothos-lite",
        "workspace_repos": ["zothos-lite"],
        "public_relpath": "zothos-lite/public",
        "focus": "Lightweight browser-accessible and portable desktop environment with terminal, VM harness, and local tool execution.",
    },
    {
        "id": "zothnet",
        "name": "ZothNet (Zero-Cloud Mesh & Encrypted Network)",
        "domain": "https://zoth.tech/net",
        "github": "https://github.com/1nc0gn30/zothnet",
        "website_github": "https://github.com/1nc0gn30/zothnet-website",
        "workspace_repos": ["zothnet", "zothnet-website", "zothnet-android"],
        "public_relpath": "zothnet-website/public",
        "focus": "Encrypted P2P mesh networking, node discovery, agent transport, Android companion app, and zoth.tech/net portal.",
    },
    {
        "id": "zoth-studio",
        "name": "Zoth Studio v2 (88 Open-Access In-Browser & Local Tools)",
        "domain": "https://zoth.tech",
        "github": "https://github.com/NullAITech/zoth-studio-v2",
        "workspace_repos": ["zoth-studio-v2"],
        "public_relpath": "zoth-studio-v2/public",
        "focus": "88 free, open-access in-browser, local CLI, and local-daemon developer, security, AEO/SEO, media, and AI agent safety tools with local daemon bridges and zero paywalls.",
    },
    {
        "id": "1nc0gn30",
        "name": "1nc0gn30 · World of Zoth (Creator & Open-Source Hub)",
        "domain": "https://1nc0gn30.si",
        "github": "https://github.com/1nc0gn30",
        "workspace_repos": [],
        "use_world_dir": True,
        "public_relpath": "",
        "focus": "Interactive World of Zoth 3D/WebGL experience and @1nc0gn30 open-source engineering hub.",
    },
    {
        "id": "nullai",
        "name": "NullAI Platform (Local-First AI Research & Engineering)",
        "domain": "https://nullai.tech",
        "github": "https://github.com/1nc0gn30/nullai2026",
        "workspace_repos": ["nullai2026", "hermes-zoth"],
        "public_relpath": "nullai2026/public",
        "focus": "Umbrella local-first AI research platform uniting ZothOS, Zoth Studio, ZothNet, hermes-zoth plugin, and local agent infrastructure.",
    },
]

GROWTH_CHANNELS = [
    {"id": "product-hunt", "name": "Product Hunt", "type": "directory", "url": "https://www.producthunt.com", "status": "live", "products": ["zoth-studio", "zothos"], "notes": "Live on Product Hunt; publish changelog updates and media.", "pack_file": "submissions/product_hunt_maker_updates.md"},
    {"id": "hacker-news-show", "name": "Hacker News (Show HN)", "type": "community", "url": "https://news.ycombinator.com/submit", "status": "ready_to_post", "products": ["zoth-studio", "zothos", "zothnet", "hermes-zoth"], "pack_file": "submissions/show_hn.md"},
    {"id": "alternativeto", "name": "AlternativeTo", "type": "directory", "url": "https://alternativeto.net", "status": "ready_to_submit", "products": ["zothos", "zoth-studio", "zothnet"], "pack_file": "submissions/alternativeto.md"},
    {"id": "devhunt", "name": "DevHunt (Developer Tools Launchpad)", "type": "directory", "url": "https://devhunt.org", "status": "ready_to_submit", "products": ["zoth-studio", "hermes-zoth", "zothos"], "pack_file": "submissions/devhunt.md"},
    {"id": "saashub", "name": "SaaSHub", "type": "directory", "url": "https://www.saashub.com/submit", "status": "ready_to_submit", "products": ["zoth-studio", "zothos", "zothnet"], "pack_file": "submissions/devhunt.md"},
    {"id": "betalist", "name": "BetaList", "type": "directory", "url": "https://betalist.com/submit", "status": "ready_to_submit", "products": ["zothos-lite", "zothnet", "zoth-studio"], "pack_file": "submissions/devhunt.md"},
    {"id": "toolify", "name": "Toolify.ai", "type": "directory", "url": "https://www.toolify.ai/submit", "status": "ready_to_submit", "products": ["zoth-studio", "nullai"], "pack_file": "submissions/ai_directories.md"},
    {"id": "futurepedia", "name": "Futurepedia", "type": "directory", "url": "https://www.futurepedia.io/submit-tool", "status": "ready_to_submit", "products": ["zoth-studio", "nullai"], "pack_file": "submissions/ai_directories.md"},
    {"id": "taaft", "name": "There's An AI For That (TAAFT)", "type": "directory", "url": "https://theresanaiforthat.com/submit/", "status": "ready_to_submit", "products": ["zoth-studio", "zothos"], "pack_file": "submissions/ai_directories.md"},
    {"id": "uneed", "name": "Uneed.best", "type": "directory", "url": "https://www.uneed.best/submit-a-tool", "status": "ready_to_submit", "products": ["zoth-studio", "zothos-lite"], "pack_file": "submissions/devhunt.md"},
    {"id": "awesome-selfhosted", "name": "GitHub: awesome-selfhosted", "type": "awesome-list", "url": "https://github.com/awesome-selfhosted/awesome-selfhosted", "status": "pr_ready", "products": ["zoth-studio", "zothnet"], "pack_file": "submissions/awesome_lists_prs.md"},
    {"id": "awesome-mcp-servers", "name": "GitHub: punkpeye/awesome-mcp-servers", "type": "awesome-list", "url": "https://github.com/punkpeye/awesome-mcp-servers", "status": "pr_ready", "products": ["zoth-studio", "hermes-zoth"], "pack_file": "submissions/awesome_lists_prs.md"},
    {"id": "awesome-cli-apps", "name": "GitHub: agarrharr/awesome-cli-apps", "type": "awesome-list", "url": "https://github.com/agarrharr/awesome-cli-apps", "status": "pr_ready", "products": ["zothos", "zoth-studio"], "pack_file": "submissions/awesome_lists_prs.md"},
    {"id": "awesome-linux", "name": "GitHub: inputsh/awesome-linux", "type": "awesome-list", "url": "https://github.com/inputsh/awesome-linux", "status": "pr_ready", "products": ["zothos", "zothos-lite"], "pack_file": "submissions/awesome_lists_prs.md"},
    {"id": "reddit-selfhosted", "name": "Reddit: r/selfhosted", "type": "community", "url": "https://www.reddit.com/r/selfhosted/", "status": "ready_to_post", "products": ["zoth-studio", "zothos", "zothnet"], "pack_file": "submissions/reddit_launch_posts.md"},
    {"id": "reddit-localllama", "name": "Reddit: r/LocalLLaMA", "type": "community", "url": "https://www.reddit.com/r/LocalLLaMA/", "status": "ready_to_post", "products": ["zothos", "hermes-zoth", "zoth-studio"], "pack_file": "submissions/reddit_launch_posts.md"},
    {"id": "reddit-linux", "name": "Reddit: r/linux & r/commandline", "type": "community", "url": "https://www.reddit.com/r/linux/", "status": "ready_to_post", "products": ["zothos", "zothos-lite"], "pack_file": "submissions/reddit_launch_posts.md"},
    {"id": "devto-hashnode", "name": "Dev.to & Hashnode Technical Deep-Dives", "type": "blog", "url": "https://dev.to", "status": "ready_to_post", "products": ["zoth-studio", "zothos", "zothnet", "nullai"], "pack_file": "submissions/devto_hashnode_articles.md"},
    {"id": "indiehackers", "name": "IndieHackers", "type": "community", "url": "https://www.indiehackers.com", "status": "ready_to_post", "products": ["zoth-studio", "zothos", "nullai"], "pack_file": "submissions/devto_hashnode_articles.md"},
]


def _resolve_bridge_url() -> str:
    """Resolve Sovereign Agent Bridge broadcast URL: ZOTH_BRIDGE_URL > plugin setting > default."""
    env_url = os.environ.get("ZOTH_BRIDGE_URL", "").strip()
    if env_url:
        return env_url
    cfg_url = _plugin_config("bridge_url")
    if isinstance(cfg_url, str) and cfg_url.strip():
        return cfg_url.strip()
    return BRIDGE_BROADCAST_URL


def _sanitize_bridge_field(raw: Any, default: str, field_name: str) -> tuple[str | None, str | None]:
    if raw is None:
        clean_default = _CONTROL_CHAR_RE.sub("", default).strip()[:BRIDGE_MAX_FIELD_LEN]
        return clean_default or "hermes-zoth", None
    if not isinstance(raw, str):
        return None, _err("bad_argument", f"{field_name} must be a string")
    if _CONTROL_CHAR_RE.search(raw):
        return None, _err("bad_argument", f"{field_name} contains disallowed control characters")
    val = raw.strip()
    if not val:
        clean_default = _CONTROL_CHAR_RE.sub("", default).strip()[:BRIDGE_MAX_FIELD_LEN]
        return clean_default or "hermes-zoth", None
    if len(val) > BRIDGE_MAX_FIELD_LEN:
        return None, _err("bad_argument", f"{field_name} exceeds maximum length of {BRIDGE_MAX_FIELD_LEN} characters")
    return val, None


def bridge_post(args: dict, **kwargs) -> str:
    """POST a structured broadcast message to the local Sovereign Agent Bridge (:8102/api/broadcast)."""
    try:
        args = args if isinstance(args, dict) else {}
        raw_body = args.get("body")
        if raw_body is not None and not isinstance(raw_body, str):
            return _err("bad_argument", "body must be a string")
        body = (raw_body or "").strip()
        if not body:
            return _err("bad_argument", "body is required")
        if _BODY_FORBIDDEN_CTRL_RE.search(body):
            return _err("bad_argument", "body contains disallowed control characters")
        if len(body.encode("utf-8")) > BRIDGE_MAX_BODY_BYTES:
            return _err(
                "bad_argument",
                f"body exceeds maximum size of {BRIDGE_MAX_BODY_BYTES} bytes",
                max_bytes=BRIDGE_MAX_BODY_BYTES,
            )

        target_url = _resolve_bridge_url()
        if not _is_loopback_url(target_url):
            return _err(
                "bad_argument",
                "bridge URL must target loopback (127.0.0.1, localhost, or ::1)",
            )

        default_sender = getattr(_ctx, "profile_name", None) or os.environ.get("HERMES_PROFILE") or "hermes-zoth"
        sender, err = _sanitize_bridge_field(args.get("sender"), str(default_sender), "sender")
        if err:
            return err
        recipient, err = _sanitize_bridge_field(args.get("recipient"), "broadcast", "recipient")
        if err:
            return err
        topic, err = _sanitize_bridge_field(args.get("topic"), "hermes-swarm-update", "topic")
        if err:
            return err

        payload = json.dumps({
            "content": body,
            "metadata": {
                "sender": sender,
                "recipient": recipient,
                "topic": topic,
            },
        }).encode("utf-8")
        req = urllib.request.Request(
            target_url,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "hermes-zoth-plugin"},
            method="POST",
        )
        deadline = time.monotonic() + 4.0
        with _loopback_opener.open(req, timeout=4.0) as r:
            status_code = getattr(r, "status", 200)
            raw = _read_bounded(r, PROBE_MAX_BYTES, deadline).decode("utf-8", "replace")
        if not raw.strip():
            resp: Any = None
        else:
            try:
                resp = _redact_hermes_value(json.loads(raw))
            except ValueError:
                resp = {"raw": _redact_text(raw[:512])}
        return json.dumps({"ok": True, "status": status_code, "bridge_response": resp})
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = _redact_text(e.read(1024).decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                e.close()
            except Exception:  # noqa: BLE001
                pass
        return _err(
            "bridge_unreachable",
            f"Sovereign Agent Bridge returned HTTP {e.code}",
            status=e.code,
            reason="http_error",
            detail=detail,
        )
    except Exception as e:  # noqa: BLE001
        parsed = urllib.parse.urlsplit(_resolve_bridge_url())
        origin = f"{parsed.hostname or '127.0.0.1'}:{parsed.port or 8102}"
        low = str(e).lower()
        reason = "redirect_refused" if "redirect" in low else ("timeout" if isinstance(e, TimeoutError) or "timed out" in low else "connection_error")
        return _err(
            "bridge_unreachable",
            f"could not post to Sovereign Agent Bridge ({origin}): {_redact_text(str(e))}",
            reason=reason,
        )


def ecosystem_targets(args: dict, **kwargs) -> str:
    """Inspect the 6 Zoth/NullAI ecosystem targets, resolving local workspace paths dynamically."""
    try:
        args = args if isinstance(args, dict) else {}
        filt = str(args.get("product") or "").strip().lower()
        ws_root = _workspace_root()
        world_dir = _world_of_zoth_dir()
        try:
            catalog_count = len(_tools())
        except (OSError, ValueError):
            catalog_count = 87

        matched_items = ECOSYSTEM_PRODUCTS
        if filt:
            exact = [item for item in ECOSYSTEM_PRODUCTS if item["id"].lower() == filt]
            if exact:
                matched_items = exact
            else:
                matched_items = [
                    item for item in ECOSYSTEM_PRODUCTS
                    if filt in item["id"].lower() or filt in item["name"].lower()
                ]

        results = []
        for item in matched_items:
            if item.get("use_world_dir"):
                workspace_paths = [str(world_dir)]
                pub = world_dir
            else:
                workspace_paths = [str(ws_root / repo) for repo in item["workspace_repos"]]
                pub = ws_root / item["public_relpath"]
            name = item["name"]
            focus = item["focus"]
            if item["id"] == "zoth-studio":
                name = f"Zoth Studio v2 ({catalog_count} Open-Access In-Browser & Local Tools)"
                focus = (
                    f"{catalog_count} free, open-access in-browser, local CLI, and local-daemon "
                    "developer, security, AEO/SEO, media, and AI agent safety tools with local daemon bridges and zero paywalls."
                )
            row: dict[str, Any] = {
                "id": item["id"],
                "name": name,
                "domain": item["domain"],
                "github": item["github"],
                "workspace_paths": workspace_paths,
                "public_dir": str(pub),
                "focus": focus,
                "seo_health": {
                    "robots_txt": (pub / "robots.txt").exists(),
                    "sitemap_xml": (pub / "sitemap.xml").exists(),
                    "llms_txt": (pub / "llms.txt").exists(),
                },
                "existing_workspace_paths": [p for p in workspace_paths if Path(p).exists()],
            }
            if "website_github" in item:
                row["website_github"] = item["website_github"]
            results.append(row)
        return json.dumps({"ok": True, "count": len(results), "products": results})
    except Exception as e:  # noqa: BLE001
        return _err("internal", _redact_text(str(e)))


def growth_directories(args: dict, **kwargs) -> str:
    """List launch directories, communities, awesome-lists, and resolved local submission pack paths."""
    try:
        args = args if isinstance(args, dict) else {}
        ctype = str(args.get("channel_type") or "").strip().lower()
        valid_types = sorted({c["type"].lower() for c in GROWTH_CHANNELS})
        if ctype and ctype not in valid_types:
            return _err(
                "bad_argument",
                f"unknown channel_type {args.get('channel_type')!r}",
                channel_types=valid_types,
            )
        hub_dir = _growth_hub_dir()
        items = []
        for c in GROWTH_CHANNELS:
            if ctype and c["type"].lower() != ctype:
                continue
            row: dict[str, Any] = {
                "id": c["id"],
                "name": c["name"],
                "type": c["type"],
                "url": c["url"],
                "status": c["status"],
                "products": list(c["products"]),
            }
            if "notes" in c:
                row["notes"] = c["notes"]
            if "pack_file" in c:
                pack_path = hub_dir / c["pack_file"]
                row["pack"] = str(pack_path)
                row["pack_exists"] = pack_path.exists()
            items.append(row)
        return json.dumps({
            "ok": True,
            "count": len(items),
            "channel_types": valid_types,
            "channels": items,
            "hub_dir": str(hub_dir),
        })
    except Exception as e:  # noqa: BLE001
        return _err("internal", _redact_text(str(e)))


_CONFIG_ENV_PAIRS = (
    ("bridge_url", "ZOTH_BRIDGE_URL"),
    ("workspace_root", "ZOTH_WORKSPACE_ROOT"),
    ("growth_hub_dir", "ZOTH_GROWTH_HUB_DIR"),
    ("world_dir", "ZOTH_WORLD_DIR"),
    ("status_timeout_s", "ZOTH_STATUS_TIMEOUT_S"),
)


def _doctor_report() -> str:
    """Read-only diagnostic summary for `/zoth doctor` (never mutates state or creates files)."""
    try:
        try:
            catalog = _tools()
            published_count = sum(1 for t in catalog if t.get("published"))
            catalog_line = f"{len(catalog)} tools ({published_count} published)"
        except (OSError, ValueError) as exc:
            catalog_line = f"unavailable ({_redact_text(str(exc))})"

        ctx_bound = _ctx is not None
        raw_enabled = _plugin_config("enabled")
        enabled = raw_enabled if isinstance(raw_enabled, bool) else True

        bridge_url = _resolve_bridge_url()
        bridge_ok = _is_loopback_url(bridge_url)
        timeout_s = _resolve_status_timeout()
        ws_root = _redact_text(str(_workspace_root()))
        growth_dir = _redact_text(str(_growth_hub_dir()))
        world_dir = _redact_text(str(_world_of_zoth_dir()))
        hermes_dir = _redact_text(str(_hermes_home()))

        active_overrides: list[str] = []
        for cfg_key, env_key in _CONFIG_ENV_PAIRS:
            env_val = os.environ.get(env_key, "").strip()
            cfg_val = _plugin_config(cfg_key)
            has_cfg = cfg_val is not None and (not isinstance(cfg_val, str) or bool(cfg_val.strip()))
            if env_val:
                active_overrides.append(f"{cfg_key}=env")
            elif has_cfg:
                active_overrides.append(f"{cfg_key}=config")
        settings_line = ", ".join(active_overrides) if active_overrides else "defaults"

        git_state = "available" if shutil.which("git") is not None else "missing"

        probe = json.loads(status({}))
        if probe.get("ok"):
            svc_line = (
                f"{probe['up']}/{probe['total']} up "
                f"(healthy={probe['healthy_count']}, unhealthy={probe['unhealthy_count']}, "
                f"timed_out={probe['timed_out_count']}, kvm={'yes' if probe.get('kvm') else 'no'})"
            )
            gw = probe.get("hermes_gateway") or {}
            gw_line = f"{'UP' if gw.get('up') else 'down'} ({gw.get('active_state', 'unknown')}, port={gw.get('port')})"
        else:
            err_msg = probe.get("error", {}).get("message", "unknown")
            svc_line = f"probe error ({_redact_text(str(err_msg))})"
            gw_line = "unknown"

        lines = [
            f"Zoth Studio + ZOTHOS Doctor (v{PLUGIN_VERSION}, read-only)",
            f"  plugin_version: {PLUGIN_VERSION}",
            f"  enabled: {str(enabled).lower()} (context: {'bound' if ctx_bound else 'unbound'})",
            f"  catalog: {catalog_line}",
            f"  studio_base_url: {STUDIO_BASE}",
            f"  bridge_url: {_redact_text(bridge_url)} (loopback: {'ok' if bridge_ok else 'invalid'})",
            f"  status_timeout_s: {timeout_s:g}s",
            f"  workspace_root: {ws_root}",
            f"  growth_hub_dir: {growth_dir}",
            f"  world_dir: {world_dir}",
            f"  hermes_home: {hermes_dir}",
            f"  configured_settings: {settings_line}",
            f"  git: {git_state}",
            f"  services: {svc_line}",
            f"  gateway: {gw_line}",
        ]
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        return f"zoth doctor error: {_redact_text(str(e))}"


def slash_command(raw_args: str = "") -> str:
    """In-session /zoth slash command handler (host-isolated, read-only)."""
    text = (raw_args or "").strip()
    parts = text.split(None, 1)
    sub = parts[0].lower() if parts else "help"
    rest = parts[1].strip() if len(parts) > 1 else ""

    if sub in {"help", "-h", "--help"}:
        return (
            "Zoth Studio + ZOTHOS Plugin (/zoth)\n"
            "  /zoth status [service]     Probe local ZOTHOS loopback services & hermes-gateway\n"
            "  /zoth doctor               Show plugin version, catalog count, settings & probe summary\n"
            "  /zoth search <query>       Search the 88-tool Zoth Studio catalog\n"
            "  /zoth tool <id>            Show details & Studio URL for one tool\n"
            "  /zoth ecosystem [product]  Inspect the 6 Zoth/NullAI ecosystem targets\n"
            "  /zoth growth [type]        List launch directories & awesome-lists"
        )
    if sub == "doctor":
        return _doctor_report()
    if sub == "status":
        data = json.loads(status({"service": rest} if rest else {}))
        if not data.get("ok"):
            return f"zoth status error: {data.get('error', {}).get('message', 'unknown')}"
        up_rows = [s for s in data.get("services", []) if s.get("up")]
        lines = [
            f"ZOTHOS loopback status: {len(up_rows)}/{len(data.get('services', []))} services up on 127.0.0.1 "
            f"(healthy={data.get('healthy_count', 0)}, unhealthy={data.get('unhealthy_count', 0)}, "
            f"timed_out={data.get('timed_out_count', 0)})"
        ]
        for s in up_rows[:12]:
            st = f" (HTTP {s['http_status']})" if s.get("http_status") else ""
            lines.append(f"  + {s['name']} :{s['port']}{st}")
        gw = data.get("hermes_gateway") or {}
        if gw:
            lines.append(f"  gateway: {'UP' if gw.get('up') else 'down'} ({gw.get('active_state')}, port={gw.get('port')})")
        if data.get("hint"):
            lines.append(f"  hint: {data['hint']}")
        return "\n".join(lines)
    if sub == "search":
        data = json.loads(studio_search({"query": rest, "limit": 8}))
        if not data.get("ok"):
            return f"zoth search error: {data.get('error', {}).get('message', 'unknown')}"
        lines = [f"Zoth Studio search ({data['count']} matches of {data.get('total_catalog', '?')}):"]
        for item in data.get("results", []):
            port = f" :{item['local_port']}" if item.get("local_port") else ""
            lines.append(f"  - {item['id']} [{item['execution_type']}{port}] — {item['studio_url']}")
        return "\n".join(lines)
    if sub == "tool":
        data = json.loads(studio_tool({"tool_id": rest}))
        if not data.get("ok"):
            err = data.get("error", {})
            sugg = err.get("did_you_mean") or []
            extra = f" (did you mean: {', '.join(sugg)})" if sugg else ""
            return f"zoth tool error: {err.get('message', 'unknown')}{extra}"
        return (
            f"{data['name']} ({data['id']} v{data.get('version', '1.0.0')})\n"
            f"  category: {data['category']} | type: {data.get('execution_type')} | port: {data.get('local_port')}\n"
            f"  studio:   {data['studio_url']}\n"
            f"  github:   {data.get('github') or 'unpublished'}\n"
            f"  {data['description']}"
        )
    if sub == "ecosystem":
        data = json.loads(ecosystem_targets({"product": rest} if rest else {}))
        if not data.get("ok"):
            return f"zoth ecosystem error: {data.get('error', {}).get('message', 'unknown')}"
        lines = [f"Zoth / NullAI Ecosystem ({data['count']} targets):"]
        for p in data.get("products", []):
            lines.append(f"  - {p['id']}: {p['domain']} ({p['github']})")
        return "\n".join(lines)
    if sub == "growth":
        data = json.loads(growth_directories({"channel_type": rest} if rest else {}))
        if not data.get("ok"):
            return f"zoth growth error: {data.get('error', {}).get('message', 'unknown')}"
        lines = [f"Growth directories ({data['count']} channels):"]
        for c in data.get("channels", [])[:12]:
            lines.append(f"  - [{c['type']}] {c['name']} ({c['status']}) — {c['url']}")
        return "\n".join(lines)
    return f"Unknown /zoth subcommand {sub!r}. Try `/zoth help`."
