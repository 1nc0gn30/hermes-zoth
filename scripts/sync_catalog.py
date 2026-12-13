#!/usr/bin/env python3
"""Regenerate data/studio_tools.json from Zoth Studio's catalog and verify every link.

    python3 scripts/sync_catalog.py --studio /path/to/zoth-studio-v2 [--no-verify] [--check]

Reads src/data/toolsData.js via `node` (Node 18+, bounded timeout & minimal env), falling back
to public/api/tools.json if toolsData.js or Node is unavailable, keeps only public fields,
then checks each Studio page (must return 200 and a tool-specific <title>, refusing cross-host
or scheme-changing redirects) and each GitHub repo (`git ls-remote` with safe config).
A repo that does not answer is written with "published": false.
--check exits 1 if the bundled file would change (for CI).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "data" / "studio_tools.json"
BASE = "https://zoth.nullai.tech/tools/"
GENERIC_TITLE = "Pantheon Matrix"  # the Studio home title, served for unknown routes
FIELDS = ("id", "name", "category", "description", "version", "github")
VALID_EXEC_TYPES = frozenset({"browser", "local_cli", "local-daemon", "webgpu", "hybrid"})
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\Z")
_GITHUB_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?(?:/(?:tree|blob)/.*)?\Z"
)
PII = [
    re.compile(p)
    for p in (
        r"(?<!\d)\+?1?[ (.-]*\d{3}[ ).-]*\d{3}[ .-]\d{4}(?!\d)",
        r"[\w.+-]+@[\w-]+\.[a-z]{2,}",
        r"/(home|media|Users)/[A-Za-z0-9._-]+",
        r"(?i)[A-Z]:[/\\]Users[/\\][A-Za-z0-9._-]+",
        r"\bsk-[A-Za-z0-9_-]{12,}\b",
        r"\bgh[pousr]_[A-Za-z0-9]{16,}\b",
        r"\bgithub_pat_[A-Za-z0-9_]{16,}\b",
        r"\bAIza[0-9A-Za-z_-]{20,}\b",
        r"\bAKIA[0-9A-Z]{16}\b",
        r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b",
        r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}",
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
    )
]
_TITLE_RE = re.compile(r"<title\b[^>]*>([^<]*)</title>", re.IGNORECASE)


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Allow at most 2 same-origin HTTPS redirects."""

    max_redirections = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        orig = urllib.parse.urlsplit(req.full_url)
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        target = urllib.parse.urlsplit(resolved)
        if target.scheme != "https" or target.netloc != orig.netloc:
            raise urllib.error.URLError("refusing cross-host or non-https redirect")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


_same_host_opener = urllib.request.build_opener(_SameHostRedirect)


def _load_api_json(studio: Path):
    api_json = (studio / "public/api/tools.json").resolve()
    if api_json.exists():
        raw = json.loads(api_json.read_text(encoding="utf-8"))
        return raw.get("tools", raw) if isinstance(raw, dict) else raw
    return None


def load(studio: Path):
    js = (studio / "src/data/toolsData.js").resolve()
    if js.exists() and shutil.which("node"):
        code = (
            f"import({json.dumps(js.as_uri())}).then(m=>{{"
            "if(!Array.isArray(m.microTools))process.exit(2);"
            "process.stdout.write(JSON.stringify(m.microTools));"
            "})"
        )
        node_env = {
            k: os.environ[k]
            for k in ("PATH", "HOME", "SYSTEMROOT", "WINDIR", "TMPDIR", "TEMP", "TMP")
            if k in os.environ
        }
        try:
            proc = subprocess.run(
                ["node", "-e", code],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                env=node_env,
                timeout=30,
            )
            data = json.loads(proc.stdout)
            if isinstance(data, list):
                return data
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            print(f"WARN node loader failed ({exc}); falling back to public/api/tools.json", file=sys.stderr)
    fallback = _load_api_json(studio)
    if fallback is not None:
        return fallback
    raise FileNotFoundError(f"neither {js} (with working node) nor {(studio / 'public/api/tools.json').resolve()} found")


def _normalize_port(val):
    if val is None or isinstance(val, (bool, float)):
        return None
    if isinstance(val, str):
        s = val.strip()
        if not s.isdigit():
            return None
        port = int(s)
    elif isinstance(val, int):
        port = val
    else:
        return None
    return port if 1 <= port <= 65535 else None


def _normalize_github_url(url: str) -> str:
    if not url:
        return ""
    m = _GITHUB_URL_RE.fullmatch(url.strip().rstrip("/"))
    if not m:
        return url.strip()
    owner, repo = m.group(1), m.group(2)
    if owner in {".", ".."} or repo in {".", ".."} or owner.startswith("-") or repo.startswith("-"):
        return ""
    return f"https://github.com/{owner}/{repo}"


def page_ok(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "zoth.nullai.tech" or not parsed.path.startswith("/tools/"):
        return False
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hermes-zoth-sync"})
            with _same_host_opener.open(req, timeout=15) as r:
                m = _TITLE_RE.search(r.read(65536).decode("utf-8", "replace"))
                if r.status == 200 and bool(m) and GENERIC_TITLE not in m.group(1):
                    return True
        except Exception:
            pass
    return False


def repo_ok(url: str) -> bool:
    m = _GITHUB_URL_RE.fullmatch(url.strip().rstrip("/"))
    if not m:
        return False
    owner, repo = m.group(1), m.group(2)
    if owner in {".", ".."} or repo in {".", ".."} or owner.startswith("-") or repo.startswith("-"):
        return False
    base = f"https://github.com/{owner}/{repo}"
    env = {
        k: os.environ[k]
        for k in ("PATH", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "GIT_SSL_CAINFO", "SYSTEMROOT")
        if k in os.environ
    }
    env.update({
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
    })
    for _ in range(2):
        try:
            proc = subprocess.run(
                [
                    "git",
                    "-c", "credential.helper=",
                    "-c", "core.fsmonitor=false",
                    "-c", "protocol.file.allow=never",
                    "-c", "protocol.ext.allow=never",
                    "-c", "protocol.ssh.allow=never",
                    "ls-remote", "-q", "--", base, "HEAD",
                ],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                env=env,
                timeout=30,
            )
            if proc.returncode == 0:
                return True
        except Exception:
            pass
    return False


def _prev_published_map() -> dict[str, bool]:
    if not OUT.exists():
        return {}
    try:
        rows = json.loads(OUT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(rows, list):
        return {}
    return {
        str(r["id"]): bool(r.get("published"))
        for r in rows
        if isinstance(r, dict) and isinstance(r.get("id"), str)
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--studio", required=True, type=Path)
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)

    if not a.no_verify and shutil.which("git") is None:
        print("ERROR: git is required when running without --no-verify", file=sys.stderr)
        return 2

    prev_pub = _prev_published_map() if a.no_verify else {}
    tools: list[dict] = []
    seen_ids: set[str] = set()
    for t in load(a.studio):
        row = {k: ("" if t.get(k) is None else str(t.get(k)).strip()) for k in FIELDS}
        if not _ID_RE.fullmatch(row["id"]):
            print(f"ERROR: invalid tool id {row['id']!r}", file=sys.stderr)
            return 1
        if row["id"] in seen_ids:
            print(f"ERROR: duplicate tool id {row['id']!r}", file=sys.stderr)
            return 1
        seen_ids.add(row["id"])
        row["github"] = _normalize_github_url(row["github"])
        exec_type = str(t.get("executionType") or t.get("execution_type") or "browser").strip()
        if exec_type not in VALID_EXEC_TYPES:
            print(f"WARN unexpected execution_type {exec_type!r} on {row['id']}", file=sys.stderr)
        row["execution_type"] = exec_type
        raw_port = next((t[k] for k in ("localPort", "local_port", "port") if t.get(k) is not None), None)
        row["local_port"] = _normalize_port(raw_port)
        pub = bool(t.get("published"))
        if a.no_verify and row["id"] in prev_pub and not prev_pub[row["id"]] and pub:
            pub = False
            print(f"INFO preserving previously verified published=false for {row['id']} under --no-verify", file=sys.stderr)
        row["published"] = pub
        row["studio_url"] = BASE + row["id"] + "/"
        tools.append(row)

    problems: list[str] = []
    pii_hits: list[str] = []
    if not a.no_verify:
        with cf.ThreadPoolExecutor(16) as ex:
            pages = list(ex.map(lambda t: page_ok(t["studio_url"]), tools))
            repos = list(ex.map(lambda t: repo_ok(t["github"]) if t["published"] else False, tools))
        for t, p, r in zip(tools, pages, repos):
            if not p:
                problems.append(f"page not live: {t['studio_url']}")
            if t["published"] and not r:
                t["published"] = False
                problems.append(f"repo unreachable, marked unpublished: {t['github']}")

    for t in tools:
        for field in ("id", "name", "description", "category", "version", "execution_type", "github", "studio_url"):
            val = str(t.get(field) or "")
            if any(p.search(val) for p in PII):
                pii_hits.append(f"possible personal data/secret in {t['id']}.{field}")

    for p in problems:
        print("WARN", p, file=sys.stderr)
    if pii_hits:
        for hit in pii_hits:
            print("ERROR", hit, file=sys.stderr)
        return 1

    new = json.dumps(tools, indent=1, ensure_ascii=False) + "\n"
    if a.check:
        same = OUT.exists() and OUT.read_text(encoding="utf-8") == new
        print("up to date" if same else "catalog is stale; run without --check")
        return 0 if same else 1

    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(new, encoding="utf-8")
    tmp.replace(OUT)
    print(f"wrote {len(tools)} tools ({sum(t['published'] for t in tools)} published) to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
