import importlib.util
import json
import os
import re
import subprocess as sp
import sys
import threading
import time
import types
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if "zoth_plugin" in sys.modules:
    mod = sys.modules["zoth_plugin"]
else:
    spec = importlib.util.spec_from_file_location(
        "zoth_plugin", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["zoth_plugin"] = mod
    spec.loader.exec_module(mod)
tools = mod.tools


class Ctx:
    def __init__(self, settings=None, redactor=None, profile_name=None):
        self.tools = {}
        self.skills = {}
        self.commands = {}
        self._settings = dict(settings or {})
        self._redactor = redactor
        self.profile_name = profile_name
        self._unloads = []

    def register_tool(self, name, toolset, schema, handler):
        self.tools[name] = (schema, handler)

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_command(self, name, handler, description="", args_hint=""):
        self.commands[name] = (handler, description, args_hint)

    def get_config(self, key, default=None):
        return self._settings.get(key, default)

    def redact_text(self, text, *, force=False):
        if self._redactor:
            return self._redactor(text, force=force)
        return text

    def on_unload(self, cb):
        self._unloads.append(cb)


@contextmanager
def _http_server(handler_cls):
    srv = HTTPServer(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield srv.server_port
    finally:
        srv.shutdown()
        srv.server_close()


def test_register():
    c = Ctx()
    mod.register(c)
    try:
        assert set(c.tools) == {
            "zoth_studio_search",
            "zoth_studio_tool",
            "zoth_status",
            "zoth_pull_tool",
            "zoth_bridge_post",
            "zoth_ecosystem_targets",
            "zoth_growth_directories",
        }
        assert "zoth-studio" in c.skills
        assert "zoth" in c.commands
        for name, (schema, _) in c.tools.items():
            assert schema["name"] == name
        desc = mod.schemas.PULL_TOOL["description"]
        assert "plugin-data/zoth" in desc
        assert "./tools" not in desc
        assert "skills" in desc and "plugins" in desc
    finally:
        for cb in c._unloads:
            cb()


def test_search_and_tool():
    r = json.loads(tools.studio_search({"query": "regex"}))
    assert r["results"][0]["id"] == "regex-droid-builder"
    assert r["results"][0]["execution_type"] == "browser"
    assert r["results"][0]["local_port"] == 8101
    t = json.loads(tools.studio_tool({"tool_id": "regex-droid-builder"}))
    assert t["studio_url"] == "https://zoth.tech/tools/regex-droid-builder/"
    assert t["local_port"] == 8101
    assert "error" in json.loads(tools.studio_tool({"tool_id": "nope"}))


def test_status_detects_local_service(monkeypatch):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true,"version":"2.0.0"}')

        def log_message(self, *a):
            pass

    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {"up": False, "active_state": "unavailable"})
    with _http_server(H) as port:
        monkeypatch.setattr(tools, "SERVICES", [("Fake", port, "/health")])
        r = json.loads(tools.status({"detailed": True}))
    assert r["services"][0]["up"] is True
    assert r["services"][0]["http_status"] == 200
    assert r["services"][0]["healthy"] is True
    assert r["services"][0]["health"] == {"ok": True, "version": "2.0.0"}


def test_pull_rejects_unpublished(tmp_path, monkeypatch):
    _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    # Use a synthetic unpublished entry so mirroring real repos never breaks this test
    fake_unpub = {
        "id": "unpub-demo-tool",
        "name": "Unpublished Demo",
        "category": "Test",
        "description": "Unpublished fixture repository",
        "version": "1.0.0",
        "github": "https://github.com/NullAITech/unpub-demo-tool",
        "published": False,
        "studio_url": "https://zoth.tech/tools/unpub-demo-tool/",
    }
    orig_find = tools._find
    monkeypatch.setattr(tools, "_find", lambda tid: fake_unpub if tid == "unpub-demo-tool" else orig_find(tid))
    r = json.loads(tools.pull_tool({"tool_id": "unpub-demo-tool"}))
    assert r["ok"] is False
    assert r["error"]["code"] == "not_published"
    assert r["error"]["studio_url"].startswith("https://zoth.tech/tools/")


_PUBLISHED = "osint-scout-skill"
_REPO = "osint-scout-skill"


class _GitResult:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _hermes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    hermes = home / ".hermes"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HERMES_HOME", str(hermes))
    monkeypatch.delenv("HERMES_DATA_DIR_SUFFIX", raising=False)
    cwd = tmp_path / "gateway-cwd"
    cwd.mkdir(exist_ok=True)
    monkeypatch.chdir(cwd)
    return hermes.resolve(), cwd


def _block_git(monkeypatch):
    def _run(*_a, **_k):
        raise AssertionError("git must not run")

    monkeypatch.setattr(tools.shutil, "which", lambda _name: "/usr/bin/git")
    monkeypatch.setattr(tools.subprocess, "run", _run)


def _capture_git(monkeypatch):
    captured = {}

    def _run(cmd, **kwargs):
        plain = [c for i, c in enumerate(cmd) if not (c == "-c" or (i and cmd[i - 1] == "-c"))]
        captured.setdefault("cmd", plain)
        captured.setdefault("kwargs", kwargs)
        captured.setdefault("all", []).append(plain)
        return _GitResult()

    monkeypatch.setattr(tools.shutil, "which", lambda _name: "/usr/bin/git")
    monkeypatch.setattr(tools.subprocess, "run", _run)
    return captured


def test_pull_allows_dest_under_clone_root(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    captured = _capture_git(monkeypatch)
    parent = hermes / "plugin-data" / "zoth" / "vendor"
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": str(parent)}))
    dest = (parent / _REPO).resolve()
    assert r["ok"] is True
    assert Path(r["path"]) == dest
    assert captured["cmd"] == ["git", "clone", "--depth", "1", "--", f"https://github.com/NullAITech/{_REPO}.git", str(dest)]
    assert captured["kwargs"].get("shell") is not True
    assert captured["kwargs"].get("stdin") == sp.DEVNULL
    assert dest.is_relative_to(hermes / "plugin-data" / "zoth")


def test_pull_refuses_escape_into_hermes_skills_or_plugins(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    attacks = [
        "~/.hermes/skills",
        str(hermes / "skills"),
        str(hermes / "plugins"),
        "../../skills",
        "../../plugins",
        "tools/../../../skills",
    ]
    for dest_dir in attacks:
        r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": dest_dir}))
        assert r["ok"] is False, dest_dir
        assert r["error"]["code"] == "dest_outside_root", dest_dir
    assert not (hermes / "skills").exists()
    assert not (hermes / "plugins").exists()
    assert not (hermes / "tools").exists()


def test_pull_refuses_env_var_exfil_nul_unc_and_drive_relative(tmp_path, monkeypatch):
    _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    synth_key = "sk-" + "secretleaked1234567890"
    monkeypatch.setenv("OPENAI_API_KEY", synth_key)
    bad_dirs = [
        "tools/$OPENAI_API_KEY",
        "tools/${OPENAI_API_KEY}",
        "tools/%OPENAI_API_KEY%",
        "tools\x00evil",
        "\\\\attacker\\share",
        "//attacker/share",
        "~root/.ssh",
        "tools\\sub",
    ]
    for d in bad_dirs:
        r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": d}))
        assert r["ok"] is False, d
        assert r["error"]["code"] == "bad_argument", (d, r)
        assert ("sk-" + "secretleaked") not in json.dumps(r)


def test_pull_refuses_absolute_path_outside_root(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    outside = tmp_path / "outside"
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": str(outside)}))
    assert r["ok"] is False
    assert r["error"]["code"] == "dest_outside_root"
    assert not outside.exists()
    assert not (hermes / "skills").exists()


def test_pull_refuses_symlink_that_resolves_outside_root(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = hermes / "plugin-data" / "zoth" / "linked"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside, target_is_directory=True)
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "linked"}))
    assert r["ok"] is False
    assert r["error"]["code"] == "dest_outside_root"
    assert list(outside.iterdir()) == []


def test_pull_refuses_data_root_symlink_pointing_outside_or_to_profiles(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    outside = tmp_path / "outside_root"
    outside.mkdir()
    link_parent = hermes / "plugin-data"
    link_parent.mkdir(parents=True)
    (link_parent / "zoth").symlink_to(outside, target_is_directory=True)
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "tools"}))
    assert r["ok"] is False
    assert r["error"]["code"] == "dest_outside_root"
    assert list(outside.iterdir()) == []

    # Also refuse when plugin-data/zoth points to another sensitive dir inside hermes (e.g. profiles)
    (link_parent / "zoth").unlink()
    profiles = hermes / "profiles"
    profiles.mkdir()
    (link_parent / "zoth").symlink_to(profiles, target_is_directory=True)
    r2 = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "tools"}))
    assert r2["ok"] is False
    assert r2["error"]["code"] == "dest_outside_root"


def test_pull_refuses_symlink_dotgit_gitfile_and_broken_dest_symlink(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    dest = hermes / "plugin-data" / "zoth" / "tools" / _REPO
    dest.parent.mkdir(parents=True)

    # 1. Broken symlink at dest
    dest.symlink_to(tmp_path / "does-not-exist")
    r_broken = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    assert r_broken["ok"] is False and r_broken["error"]["code"] == "dest_outside_root"
    dest.unlink()

    # 2. Symlinked .git inside dest
    dest.mkdir()
    outside_git = tmp_path / "outside.git"
    outside_git.mkdir()
    (dest / ".git").symlink_to(outside_git, target_is_directory=True)
    r_symgit = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    assert r_symgit["ok"] is False and r_symgit["error"]["code"] == "dest_outside_root"
    (dest / ".git").unlink()

    # 3. Gitfile (regular file .git containing gitdir: ...)
    (dest / ".git").write_text(f"gitdir: {outside_git}\n", encoding="utf-8")
    r_gitfile = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    assert r_gitfile["ok"] is False and r_gitfile["error"]["code"] == "dest_exists"


def test_pull_relative_dest_lands_under_clone_root(tmp_path, monkeypatch):
    hermes, cwd = _hermes(tmp_path, monkeypatch)
    captured = _capture_git(monkeypatch)
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "vendor"}))
    dest = (hermes / "plugin-data" / "zoth" / "vendor" / _REPO).resolve()
    assert r["ok"] is True
    assert Path(r["path"]) == dest
    assert captured["cmd"][-1] == str(dest)
    assert cwd not in dest.parents


def test_pull_refuses_when_data_root_symlink_points_at_skills(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    skills = hermes / "skills"
    skills.mkdir(parents=True)
    link_parent = hermes / "plugin-data"
    link_parent.mkdir(parents=True)
    (link_parent / "zoth").symlink_to(skills, target_is_directory=True)
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "tools"}))
    assert r["ok"] is False
    assert r["error"]["code"] == "dest_outside_root"
    assert list(skills.iterdir()) == []


def test_pull_refuses_dotdot_repo_name_and_url_traversal(tmp_path, monkeypatch):
    _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    for bad_gh in (
        "https://github.com/NullAITech/..",
        "https://github.com/NullAITech/safe/../../evilorg/badrepo",
        "https://github.com/NullAITech/-dash",
    ):
        monkeypatch.setattr(tools, "_find", lambda _tid, gh=bad_gh: {
            "id": "x", "published": True, "github": gh,
        })
        r = json.loads(tools.pull_tool({"tool_id": "x", "dest_dir": "tools"}))
        assert r["ok"] is False
        assert r["error"]["code"] == "bad_repo", (bad_gh, r)


def test_pull_prefers_get_hermes_home(tmp_path, monkeypatch):
    profile = tmp_path / "profile-home"
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "env-home"))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    fake = types.ModuleType("hermes_constants")
    fake.get_hermes_home = lambda: profile
    monkeypatch.setitem(sys.modules, "hermes_constants", fake)
    captured = _capture_git(monkeypatch)
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    dest = (profile / "plugin-data" / "zoth" / "tools" / _REPO).resolve()
    assert r["ok"] is True
    assert Path(r["path"]) == dest
    assert captured["cmd"][-1] == str(dest)
    assert "env-home" not in str(dest)


def test_pull_default_lands_under_plugin_data_root(tmp_path, monkeypatch):
    hermes, cwd = _hermes(tmp_path, monkeypatch)
    captured = _capture_git(monkeypatch)
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    dest = (hermes / "plugin-data" / "zoth" / "tools" / _REPO).resolve()
    assert r["ok"] is True
    assert Path(r["path"]) == dest
    assert captured["cmd"][-1] == str(dest)
    assert cwd not in dest.parents
    assert not (cwd / "tools").exists()
    assert not (hermes / "tools").exists()


def test_pull_existing_non_git_git_missing_timeout_and_permission_denied(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)

    # Non-git existing directory
    dest = hermes / "plugin-data" / "zoth" / "tools" / _REPO
    dest.mkdir(parents=True)
    (dest / "keep.txt").write_text("safe", encoding="utf-8")
    _block_git(monkeypatch)
    r_dir = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    assert r_dir["ok"] is False and r_dir["error"]["code"] == "dest_exists"
    assert (dest / "keep.txt").read_text(encoding="utf-8") == "safe"

    # Git missing
    monkeypatch.setattr(tools.shutil, "which", lambda _name: None)
    r_nogit = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "other"}))
    assert r_nogit["ok"] is False and r_nogit["error"]["code"] == "git_missing"

    # Git timeout
    monkeypatch.setattr(tools.shutil, "which", lambda _name: "/usr/bin/git")

    def _timeout(*_a, **_k):
        raise sp.TimeoutExpired(cmd="git", timeout=180)

    monkeypatch.setattr(tools.subprocess, "run", _timeout)
    r_to = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "to_dir"}))
    assert r_to["ok"] is False and r_to["error"]["code"] == "timeout"

    # Permission error on mkdir
    monkeypatch.setattr(tools, "_mkdir_under_hermes", lambda _p: (_ for _ in ()).throw(PermissionError("read-only")))
    r_perm = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "perm_dir"}))
    assert r_perm["ok"] is False and r_perm["error"]["code"] == "permission_denied"


def test_error_shapes():
    r = json.loads(tools.studio_tool({"tool_id": "regex-droid"}))
    assert r["ok"] is False and r["error"]["code"] == "unknown_tool"
    assert r["error"]["did_you_mean"] == ["regex-droid-builder"]
    assert json.loads(tools.studio_search({"limit": "x"}))["error"]["code"] == "bad_argument"
    assert json.loads(tools.studio_search({"limit": True}))["error"]["code"] == "bad_argument"
    assert json.loads(tools.studio_search({"category": "nope"}))["error"]["code"] == "unknown_category"


def test_z01_category_filtering():
    catalog = tools._tools()
    expected_recon = sum(1 for t in catalog if t["category"] == "Security & Recon")
    r1 = json.loads(tools.studio_search({"category": "Security & Recon", "limit": 100}))
    assert r1["ok"] is True
    assert r1["count"] == expected_recon
    assert all(t["category"] == "Security & Recon" for t in r1["results"])

    # Family prefix filter: 'security' matches all Security & * categories
    expected_sec = sum(1 for t in catalog if t["category"].startswith("Security &"))
    r2 = json.loads(tools.studio_search({"category": "security", "limit": 100}))
    assert r2["ok"] is True
    assert r2["count"] == expected_sec
    assert all(t["category"].startswith("Security &") for t in r2["results"])

    # Keyword and short prefix category matching
    r_kw = json.loads(tools.studio_search({"category": "recon"}))
    assert r_kw["ok"] is True and r_kw["count"] == expected_recon
    r_pre = json.loads(tools.studio_search({"category": "sec"}))
    assert r_pre["ok"] is True and r_pre["count"] == expected_sec

    # Invalid category returns unknown_category with full list
    r3 = json.loads(tools.studio_search({"category": "nope"}))
    assert r3["ok"] is False
    assert r3["error"]["code"] == "unknown_category"
    assert "Security & Recon" in r3["error"]["categories"]


def test_z02_limit_handling():
    r0 = json.loads(tools.studio_search({"limit": 0}))
    assert r0["ok"] is True
    assert len(r0["results"]) == 1

    r_def = json.loads(tools.studio_search({}))
    assert r_def["ok"] is True
    assert len(r_def["results"]) == 10

    r_bad = json.loads(tools.studio_search({"limit": "invalid"}))
    assert r_bad["ok"] is False
    assert r_bad["error"]["code"] == "bad_argument"


def test_z03_search_ranking_filters_and_edge_cases():
    r_jwt = json.loads(tools.studio_search({"query": "jwt"}))
    assert r_jwt["ok"] is True
    assert r_jwt["results"][0]["id"] == "jwt-inspector-guard"
    assert {"version", "execution_type", "local_port", "score"} <= set(r_jwt["results"][0])
    assert r_jwt["total_catalog"] == len(tools._tools())
    assert "category_counts" in r_jwt and "execution_types" in r_jwt

    # Multi-term AND logic
    r_rb = json.loads(tools.studio_search({"query": "regex builder"}))
    assert r_rb["ok"] is True
    assert r_rb["results"][0]["id"] == "regex-droid-builder"
    assert "pwa-manifest-builder" not in [t["id"] for t in r_rb["results"]]

    # Fixed scoring regressions: c++ and punctuation-only queries return 0 hits
    assert json.loads(tools.studio_search({"query": "c++"}))["count"] == 0
    assert json.loads(tools.studio_search({"query": "---"}))["count"] == 0
    assert json.loads(tools.studio_search({"query": "!!!"}))["count"] == 0

    # Port number query & camelCase / prefix matching
    r_port = json.loads(tools.studio_search({"query": "8192"}))
    assert r_port["results"][0]["id"] == "zoth-autobot"
    r_crawl = json.loads(tools.studio_search({"query": "crawl"}))
    assert r_crawl["count"] >= 1
    r_cipher = json.loads(tools.studio_search({"query": "cipher"}))
    assert any(x["id"] == "audiocipher-stego-engine" for x in r_cipher["results"])

    # execution_type separator normalization (local_daemon <-> local-daemon)
    r_ld1 = json.loads(tools.studio_search({"execution_type": "local-daemon", "limit": 100}))
    r_ld2 = json.loads(tools.studio_search({"execution_type": "local_daemon", "limit": 100}))
    assert r_ld1["ok"] is True and r_ld1["count"] == r_ld2["count"] >= 9

    # Ergonomic boolean filters
    r_pub = json.loads(tools.studio_search({"published_only": True, "limit": 100}))
    assert all(x["published"] is True for x in r_pub["results"])
    r_loc = json.loads(tools.studio_search({"local_only": True, "limit": 100}))
    assert all(x["execution_type"] in {"local_cli", "local-daemon", "hybrid"} for x in r_loc["results"])
    r_hp = json.loads(tools.studio_search({"has_local_port": True, "limit": 100}))
    assert all(x["local_port"] is not None for x in r_hp["results"])
    assert json.loads(tools.studio_search({"published_only": "yes"}))["error"]["code"] == "bad_argument"

    # Deterministic alphabetical tie-breaking on empty query
    r_all = json.loads(tools.studio_search({"limit": 100}))
    ids = [x["id"] for x in r_all["results"]]
    assert ids == sorted(ids, key=str.lower)


def test_z04_suggest_noise_reduction():
    r = json.loads(tools.studio_tool({"tool_id": "regex-droid"}))
    assert r["ok"] is False
    assert r["error"]["code"] == "unknown_tool"
    assert r["error"]["did_you_mean"] == ["regex-droid-builder"]
    assert "zoth-bot-os" in tools._suggest("zoth_bot")
    assert tools._suggest(123) == []


def test_z05_friendly_name_and_separator_resolution():
    assert json.loads(tools.studio_tool({"tool_id": "JWT Inspector Guard"}))["id"] == "jwt-inspector-guard"
    assert json.loads(tools.studio_tool({"tool_id": "regex_droid_builder"}))["id"] == "regex-droid-builder"
    assert json.loads(tools.studio_tool({"tool_id": "zoth bot os"}))["id"] == "zoth-bot-os"
    assert json.loads(tools.studio_tool({"tool_id": "zoth_autobot"}))["id"] == "zoth-autobot"
    for empty_val in (None, "", "   "):
        r_none = json.loads(tools.studio_tool({"tool_id": empty_val}))
        assert r_none["ok"] is False
        assert "<missing>" in r_none["error"]["message"]


def test_z07_services_port_coverage():
    ports = {port for _, port, _ in tools.SERVICES}
    for p in range(8095, 8107):
        assert p in ports, f"Port {p} missing from SERVICES"
    for p in (3000, 5173, 8094, 8110, 8114, 8136, 8161, 8190, 8192, 8765, 8787, 8797, 9393, 9494, 11434):
        assert p in ports, f"Port {p} missing from SERVICES"


def test_z10_errors_documented_in_readme():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for code in (
        "bad_repo",
        "unknown_tool",
        "unknown_category",
        "bad_argument",
        "not_published",
        "git_missing",
        "bridge_unreachable",
        "dest_outside_root",
        "third_party_repo",
    ):
        assert code in readme


def _bare_repo(tmp_path):
    """Local bare repo with main (2 commits), a tag v1.0.0 on the first commit and a branch dev."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    work, bare = tmp_path / "work", tmp_path / "remote.git"
    run = lambda *a, cwd=work: sp.run(["git", *a], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()
    work.mkdir()
    run("init", "-q", "-b", "main")
    (work / "f.txt").write_text("one")
    run("add", ".")
    run("commit", "-qm", "one")
    first = run("rev-parse", "HEAD")
    run("tag", "v1.0.0")
    run("checkout", "-qb", "dev")
    (work / "f.txt").write_text("dev")
    run("commit", "-qam", "dev")
    dev = run("rev-parse", "HEAD")
    run("checkout", "-q", "main")
    (work / "f.txt").write_text("two")
    run("commit", "-qam", "two")
    second = run("rev-parse", "HEAD")
    run("clone", "-q", "--bare", str(work), str(bare), cwd=tmp_path)
    return bare, first, second, dev


def _use_local_remote(monkeypatch, bare):
    url = bare.resolve().as_uri()
    monkeypatch.setattr(tools, "_repo_url", lambda _t: url)
    monkeypatch.setattr(
        tools,
        "GIT_SAFE_CONFIG",
        ["-c", f"core.hooksPath={os.devnull}", "-c", "core.symlinks=false", "-c", "protocol.file.allow=always"],
    )


def test_z11_real_git_ref_checkout_and_ff_update(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    bare, first, second, dev = _bare_repo(tmp_path)
    _use_local_remote(monkeypatch, bare)
    dest = hermes / "plugin-data" / "zoth" / "tools" / _REPO
    pull = lambda **kw: json.loads(tools.pull_tool({"tool_id": _PUBLISHED, **kw}))

    r = pull(ref="v1.0.0")
    assert r["ok"] is True, r
    assert r["commit"] == first and (dest / "f.txt").read_text() == "one"

    r = pull(ref="dev")
    assert r["ok"] is True, r
    assert r["commit"] == dev and (dest / "f.txt").read_text() == "dev"

    r = pull(ref=first)
    assert r["ok"] is True, r
    assert r["commit"] == first

    r = pull()
    assert r["ok"] is True, r
    assert r["commit"] == second and (dest / "f.txt").read_text() == "two"

    r = pull(ref="no-such-ref")
    assert r["ok"] is False and r["error"]["code"] == "git_failed"


def test_z11_real_git_fresh_clone_by_sha_and_branch_ff(tmp_path, monkeypatch):
    hermes, _cwd = _hermes(tmp_path, monkeypatch)
    bare, first, second, _dev = _bare_repo(tmp_path)
    _use_local_remote(monkeypatch, bare)
    monkeypatch.setattr(tools, "GIT_SAFE_CONFIG", tools.GIT_SAFE_CONFIG + ["-c", "uploadpack.allowAnySHA1InWant=true"])
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "ref": first}))
    assert r["ok"] is True, r
    assert r["commit"] == first

    # Branch checkout + ff-only re-pull
    r2 = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "branch_test"}))
    assert r2["ok"] is True and r2["commit"] == second
    r3 = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "dest_dir": "branch_test"}))
    assert r3["ok"] is True and any("pull --ff-only origin" in c for c in r3["commands"])


def test_pull_refuses_checkout_of_another_remote(tmp_path, monkeypatch):
    _hermes(tmp_path, monkeypatch)
    bare, *_ = _bare_repo(tmp_path)
    _use_local_remote(monkeypatch, bare)
    assert json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))["ok"] is True
    monkeypatch.setattr(tools, "_repo_url", lambda _t: "https://github.com/NullAITech/other.git")
    r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    assert r["ok"] is False and r["error"]["code"] == "dest_exists"


def test_bad_refs_rejected(tmp_path, monkeypatch):
    _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    for bad in ["-b", "--upload-pack=x", "a/../b", "..", "a//b", "main.lock", "x@{1}", "a b", "/abs", "a;rm", "a" * 300, True, 123]:
        r = json.loads(tools.pull_tool({"tool_id": _PUBLISHED, "ref": bad}))
        assert r["ok"] is False and r["error"]["code"] == "bad_argument", bad


def test_git_env_is_minimal_and_hooks_disabled(tmp_path, monkeypatch):
    _hermes(tmp_path, monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "should-not-leak")
    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    captured = _capture_git(monkeypatch)
    json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    env = captured["kwargs"]["env"]
    assert "GITHUB_TOKEN" not in env and "GIT_DIR" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert f"core.hooksPath={os.devnull}" in tools.GIT_SAFE_CONFIG
    assert "core.symlinks=false" in tools.GIT_SAFE_CONFIG
    assert "credential.helper=" in tools.GIT_SAFE_CONFIG
    assert "protocol.file.allow=never" in tools.GIT_SAFE_CONFIG
    assert "protocol.ssh.allow=never" in tools.GIT_SAFE_CONFIG


def test_third_party_and_monorepo_flags(tmp_path, monkeypatch):
    _hermes(tmp_path, monkeypatch)
    _block_git(monkeypatch)
    g = json.loads(tools.studio_tool({"tool_id": "ghidra-mcp-bridge"}))
    assert g["third_party"] is False and g["pull_command"] == "npx @nullaitech/zoth pull ghidra-mcp-bridge"
    fake_tp = {
        "id": "ext-third-party-demo",
        "name": "External Demo",
        "category": "Test",
        "description": "External third-party repository",
        "version": "1.0.0",
        "github": "https://github.com/external-org/ext-tool",
        "published": True,
        "studio_url": "https://zoth.tech/tools/ext-third-party-demo/",
    }
    orig_find = tools._find
    monkeypatch.setattr(tools, "_find", lambda tid: fake_tp if tid == "ext-third-party-demo" else orig_find(tid))
    tp = json.loads(tools.studio_tool({"tool_id": "ext-third-party-demo"}))
    assert tp["third_party"] is True and tp["pull_command"] is None
    r = json.loads(tools.pull_tool({"tool_id": "ext-third-party-demo"}))
    assert r["error"]["code"] == "third_party_repo"
    monkeypatch.setattr(tools, "_find", orig_find)
    w = json.loads(tools.studio_tool({"tool_id": "azoth-local-agent"}))
    assert w["pull_command"] == "npx @nullaitech/zoth pull azoth-local-agent"
    assert json.loads(tools.studio_tool({"tool_id": "wcag-contrast-guard"}))["pull_command"] is None
    m = json.loads(tools.studio_tool({"tool_id": "webmcp-protocol-inspector"}))
    assert m["monorepo"] is True and m["third_party"] is False
    s = json.loads(tools.studio_search({"query": "ghidra"}))["results"][0]
    assert {"source_owner", "source_repo", "third_party", "monorepo"} <= set(s)


def test_pull_command_only_for_nullaitech_repos():
    for t in tools._tools():
        cmd = tools._pull_command(t)
        src = tools._source(t)
        if cmd:
            assert src["source_owner"] == "NullAITech" and cmd.endswith(" " + src["source_repo"])


def test_status_total_timeout_and_service_filter(monkeypatch):
    monkeypatch.setattr(tools, "SERVICES", [("Slow", 1, "/"), ("Fast", 2, "/")])
    monkeypatch.setattr(tools, "STATUS_TOTAL_TIMEOUT", 0.3)
    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {"up": False, "active_state": "unavailable"})
    monkeypatch.setattr(tools, "_probe", lambda port, path, timeout=1.5: (time.sleep(1.5), (True, None))[1] if port == 1 else (False, None))
    t0 = time.monotonic()
    r = json.loads(tools.status({}))
    assert time.monotonic() - t0 < 1.2
    assert r["services"][0].get("timed_out") is True and r["services"][1]["up"] is False

    # include_gateway=False and service filter by port / catalog tool_id
    r_filt = json.loads(tools.status({"service": "Fast", "include_gateway": False}))
    assert r_filt["ok"] is True
    assert r_filt["hermes_gateway"] is None
    assert len(r_filt["services"]) == 1 and r_filt["services"][0]["name"] == "Fast"

    r_cat = json.loads(tools.status({"service": "zoth-autobot", "include_gateway": False}))
    assert r_cat["ok"] is True and r_cat["services"][0]["port"] == 8192

    assert json.loads(tools.status({"service": "nonexistent_svc_xyz"}))["error"]["code"] == "bad_argument"
    assert json.loads(tools.status({"service": 9999, "include_gateway": False}))["error"]["code"] == "bad_argument"
    assert json.loads(tools.status({"service": "8192", "include_gateway": False}))["ok"] is True
    assert json.loads(tools.status({"include_gateway": "yes"}))["error"]["code"] == "bad_argument"


def test_status_ollama_models_and_64kb_cap(monkeypatch):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/tags":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"models": [{"name": "qwen2.5:7b"}, "bad", {"name": "llama3:8b"}]}).encode())
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"big":"' + b"x" * (128 * 1024) + b'"}')

        def log_message(self, *a):
            pass

    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {"up": False, "active_state": "unavailable"})
    with _http_server(H) as port:
        monkeypatch.setattr(tools, "SERVICES", [("Ollama", port, "/api/tags")])
        r = json.loads(tools.status({}))
        assert r["services"][0]["models"] == ["qwen2.5:7b", "llama3:8b"]

        up, body = tools._probe(port, "/huge")
        assert up is True and body is None


def test_check_live_refuses_cross_host_and_downgrade_redirects_and_live_http(monkeypatch):
    import urllib.request as ur

    h = tools._SameHostRedirect()
    req = ur.Request("https://zoth.tech/tools/x/")
    for bad_target in (
        "https://evil.example/",
        "http://zoth.tech/tools/x/",
        "//evil.example/x",
        "https://zoth.tech:8443/x",
        "https://zoth.tech@evil.example/x",
    ):
        with pytest.raises(tools.urllib.error.URLError):
            h.redirect_request(req, None, 302, "Found", {}, bad_target)
    assert h.redirect_request(req, None, 302, "Found", {}, "https://zoth.tech/tools/x") is not None
    assert h.redirect_request(req, None, 302, "Found", {}, "/tools/x") is not None

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/tools/ok/":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<title>OK</title>")
            elif self.path == "/tools/missing/":
                self.send_response(404)
                self.end_headers()
            else:
                self.send_response(302)
                self.send_header("Location", "https://evil.example/")
                self.end_headers()

        def log_message(self, *a):
            pass

    with _http_server(H) as port:
        monkeypatch.setattr(tools, "STUDIO_BASE", f"http://127.0.0.1:{port}")
        for slug, expected in (("ok", 200), ("missing", 404)):
            monkeypatch.setattr(tools, "_find", lambda _id, s=slug: {
                "id": s, "name": s, "category": "Test", "description": "T",
                "version": "1.0.0", "github": "", "published": False,
                "studio_url": f"http://127.0.0.1:{port}/tools/{s}/",
            })
            res = json.loads(tools.studio_tool({"tool_id": slug, "check_live": True}))
            assert res["live_status"] == expected

        monkeypatch.setattr(tools, "_find", lambda _id: {
            "id": "evil", "name": "evil", "category": "Test", "description": "T",
            "version": "1.0.0", "github": "", "published": False,
            "studio_url": f"http://127.0.0.1:{port}/tools/redir/",
        })
        res_redir = json.loads(tools.studio_tool({"tool_id": "evil", "check_live": True}))
        assert str(res_redir["live_status"]).startswith("unreachable:")


def test_check_live_refuses_tampered_studio_url(monkeypatch):
    monkeypatch.setattr(tools, "_find", lambda _id: {
        "id": "tampered",
        "name": "Tampered",
        "category": "Test",
        "description": "Test",
        "version": "1.0.0",
        "github": "",
        "published": False,
        "studio_url": "http://169.254.169.254/latest/meta-data/",
    })
    r = json.loads(tools.studio_tool({"tool_id": "tampered", "check_live": True}))
    assert r["ok"] is True
    assert r["live_status"].startswith("refused:")


def test_z12_catalog_cache_invalidation_corrupt_and_concurrency(tmp_path, monkeypatch):
    test_catalog = tmp_path / "studio_tools.json"
    t1 = [{"id": "t1", "name": "Tool 1", "category": "Test", "description": "D1", "published": True, "github": "https://github.com/1nc0gn30/t1", "studio_url": "https://zoth.tech/tools/t1/", "version": "1.0.0"}]
    test_catalog.write_text(json.dumps(t1), encoding="utf-8")
    monkeypatch.setattr(tools, "_CATALOG_PATH", test_catalog)
    monkeypatch.setattr(tools, "_catalog", None)
    monkeypatch.setattr(tools, "_catalog_mtime", 0)
    monkeypatch.setattr(tools, "_catalog_sig", None)

    assert len(tools._tools()) == 1

    t2 = t1 + [{"id": "t2", "name": "Tool 2", "category": "Test", "description": "D2", "published": True, "github": "https://github.com/1nc0gn30/t2", "studio_url": "https://zoth.tech/tools/t2/", "version": "1.0.0"}]
    test_catalog.write_text(json.dumps(t2), encoding="utf-8")
    os.utime(test_catalog, (test_catalog.stat().st_atime + 10, test_catalog.stat().st_mtime + 10))
    assert len(tools._tools()) == 2

    # Concurrent reload stress
    errors = []
    barrier = threading.Barrier(8)

    def _worker():
        try:
            barrier.wait()
            for _ in range(25):
                rows = tools._tools()
                assert isinstance(rows, list) and len(rows) >= 1
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert errors == []

    # Corrupt JSON returns catalog_unavailable across search, tool, and pull without poisoning cache on recovery
    test_catalog.write_text("{corrupt", encoding="utf-8")
    os.utime(test_catalog, (test_catalog.stat().st_atime + 20, test_catalog.stat().st_mtime + 20))
    assert json.loads(tools.studio_search({}))["error"]["code"] == "catalog_unavailable"
    assert json.loads(tools.studio_tool({"tool_id": "t1"}))["error"]["code"] == "catalog_unavailable"
    assert json.loads(tools.pull_tool({"tool_id": "t1"}))["error"]["code"] == "catalog_unavailable"

    test_catalog.write_text(json.dumps(t2), encoding="utf-8")
    os.utime(test_catalog, (test_catalog.stat().st_atime + 30, test_catalog.stat().st_mtime + 30))
    assert json.loads(tools.studio_search({}))["count"] == 2


def test_bundled_catalog_has_no_personal_data():
    text = (ROOT / "data" / "studio_tools.json").read_text(encoding="utf-8")
    assert not re.search(r"\+?1?[ (.-]*\d{3}[ ).-]*\d{3}[ .-]\d{4}", text)
    assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", text)
    assert not re.search(r"/(home|media|Users)/", text)
    assert not re.search(r"ghp_|github_pat_|sk-[A-Za-z0-9]{16}|AKIA[0-9A-Z]{16}|xox[bp]-", text)
    rows = json.loads(text)
    assert len({r["id"] for r in rows}) == len(rows)
    assert all(r["studio_url"].startswith("https://zoth.tech/tools/") for r in rows)


def test_catalog_integrity():
    rows = json.loads((ROOT / "data" / "studio_tools.json").read_text(encoding="utf-8"))
    assert len(rows) == 88
    by_id = {r["id"]: r for r in rows}
    assert len(by_id) == 88

    valid_exec_types = {"browser", "local_cli", "local-daemon", "webgpu", "hybrid"}
    for r in rows:
        assert r["id"] and r["name"] and r["category"] and r["description"]
        assert r["execution_type"] in valid_exec_types, r["id"]
        port = r["local_port"]
        assert port is None or (isinstance(port, int) and 1 <= port <= 65535), (r["id"], port)
        assert isinstance(r["published"], bool)
        assert r["studio_url"] == f"https://zoth.tech/tools/{r['id']}/"

    assert by_id["zoth-bot-os"]["local_port"] == 8190
    assert by_id["zoth-bot-os"]["execution_type"] == "local_cli"
    assert by_id["zoth-bot-os"]["category"] == "Swarm & Core"

    assert by_id["zoth-comfy-foundry"]["execution_type"] == "local_cli"
    assert by_id["zoth-comfy-foundry"]["category"] == "Media & 3D"

    assert by_id["zoth-autobot"]["local_port"] == 8192
    assert by_id["zoth-autobot"]["execution_type"] == "local_cli"
    assert by_id["zoth-autobot"]["category"] == "Swarm & Core"
    assert by_id["zoth-autobot"]["published"] is True


def test_studio_search_execution_type_and_none_args():
    catalog = tools._tools()
    expected_cli = sum(1 for t in catalog if t["execution_type"] == "local_cli")
    r_cli = json.loads(tools.studio_search({"execution_type": "local_cli", "limit": 100}))
    assert r_cli["ok"] is True
    assert r_cli["count"] == expected_cli
    assert all(item["execution_type"] == "local_cli" for item in r_cli["results"])
    cli_ids = {item["id"] for item in r_cli["results"]}
    assert {"zoth-bot-os", "zoth-comfy-foundry", "zoth-autobot"} <= cli_ids

    r_bad = json.loads(tools.studio_search({"execution_type": "quantum"}))
    assert r_bad["ok"] is False and r_bad["error"]["code"] == "bad_argument"

    r_none = json.loads(tools.studio_search(None))
    assert r_none["ok"] is True and r_none["count"] == len(catalog)


def test_bridge_post_targets_broadcast_route_and_payload(monkeypatch):
    assert tools.BRIDGE_BROADCAST_URL == "http://127.0.0.1:8102/api/broadcast"
    assert "/api/agents/message" not in (ROOT / "tools.py").read_text(encoding="utf-8")
    monkeypatch.delenv("ZOTH_BRIDGE_URL", raising=False)

    received = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            received["path"] = self.path
            received["payload"] = payload
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({
                "status": "ok",
                "broadcast": {"broadcast_id": "test-123", "content": payload["content"]},
            }).encode("utf-8"))

        def log_message(self, *a):
            pass

    with _http_server(H) as port:
        monkeypatch.setattr(tools, "BRIDGE_BROADCAST_URL", f"http://127.0.0.1:{port}/api/broadcast")
        r = json.loads(tools.bridge_post({
            "body": "hello swarm",
            "sender": "hermes-auditor",
            "recipient": "all",
            "topic": "route-check",
        }))

    assert r["ok"] is True
    assert r["status"] == 200
    assert received["path"] == "/api/broadcast"
    assert received["payload"] == {
        "content": "hello swarm",
        "metadata": {
            "sender": "hermes-auditor",
            "recipient": "all",
            "topic": "route-check",
        },
    }
    assert r["bridge_response"]["status"] == "ok"

    # Empty, oversized, and control-char inputs rejected cleanly
    assert json.loads(tools.bridge_post({"body": "   "}))["error"]["code"] == "bad_argument"
    assert json.loads(tools.bridge_post({"body": "x" * (65 * 1024)}))["error"]["code"] == "bad_argument"
    assert json.loads(tools.bridge_post({"body": "ok", "topic": "bad\nline"}))["error"]["code"] == "bad_argument"
    assert json.loads(tools.bridge_post({"body": "ok", "sender": "a" * 200}))["error"]["code"] == "bad_argument"
    assert json.loads(tools.bridge_post({"body": "bad\x00nul"}))["error"]["code"] == "bad_argument"


def test_bridge_post_loopback_guard_config_precedence_and_errors(monkeypatch):
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "https://evil.example/api/broadcast",
        "file:///etc/passwd",
        "http://10.0.0.1:8102/api/broadcast",
        "http://evil.com@127.0.0.1:8102/api/broadcast",
        "http://127.0.0.1:99999/api/broadcast",
        "http://127.0.0.1:8102/api/broadcast\r\nX-Inject: 1",
        "http://127.0.0.1.evil.com/api/broadcast",
    ):
        monkeypatch.setenv("ZOTH_BRIDGE_URL", bad_url)
        r = json.loads(tools.bridge_post({"body": "ping"}))
        assert r["ok"] is False and r["error"]["code"] == "bad_argument", bad_url

    monkeypatch.delenv("ZOTH_BRIDGE_URL", raising=False)

    # Plugin config_schema override via ctx.get_config()
    fake_alice = "/" + "home/alice"

    class ErrHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(500)
            self.end_headers()
            self.wfile.write(f"bridge boom {fake_alice}/secret".encode("utf-8"))

        def log_message(self, *a):
            pass

    with _http_server(ErrHandler) as port:
        ctx = Ctx(settings={"bridge_url": f"http://localhost:{port}/api/broadcast"})
        tools.bind_context(ctx)
        try:
            r = json.loads(tools.bridge_post({"body": "ping"}))
        finally:
            tools.bind_context(None)
    assert r["ok"] is False
    assert r["error"]["code"] == "bridge_unreachable"
    assert r["error"]["status"] == 500
    assert fake_alice not in r["error"]["detail"]


def test_probe_refuses_redirects_and_ignores_proxy(monkeypatch):
    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()

        def log_message(self, *a):
            pass

    with _http_server(RedirectHandler) as port:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        res = tools._probe(port, "/health")
        up, body = res
    assert up is True
    assert body is None
    assert res.probe_error == "redirect_refused"


def test_ecosystem_targets_and_growth_directories_dynamic_paths(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    pub = ws / "zoth-studio-v2" / "public"
    pub.mkdir(parents=True)
    (pub / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    (pub / "sitemap.xml").write_text("<urlset/>", encoding="utf-8")
    hub = tmp_path / "growth-hub"
    (hub / "submissions").mkdir(parents=True)
    (hub / "submissions" / "awesome_lists_prs.md").write_text("# PRs\n", encoding="utf-8")
    woz = tmp_path / "woz"
    woz.mkdir()
    (woz / "llms.txt").write_text("# llms\n", encoding="utf-8")

    monkeypatch.setenv("ZOTH_WORKSPACE_ROOT", str(ws))
    monkeypatch.setenv("ZOTH_GROWTH_HUB_DIR", str(hub))
    monkeypatch.setenv("ZOTH_WORLD_DIR", str(woz))

    eco = json.loads(tools.ecosystem_targets({"product": "zoth-studio"}))
    assert eco["ok"] is True and eco["count"] == 1
    p = eco["products"][0]
    assert p["id"] == "zoth-studio"
    assert str(len(tools._tools())) in p["name"]
    assert p["public_dir"] == str(pub)
    assert p["seo_health"] == {"robots_txt": True, "sitemap_xml": True, "llms_txt": False}
    assert p["existing_workspace_paths"] == [str(ws / "zoth-studio-v2")]

    # Exact-id match prevents 'zothos' colliding with 'zothos-lite'
    eco_os = json.loads(tools.ecosystem_targets({"product": "zothos"}))
    assert eco_os["count"] == 1 and eco_os["products"][0]["id"] == "zothos"

    # 1nc0gn30 uses ZOTH_WORLD_DIR
    eco_w = json.loads(tools.ecosystem_targets({"product": "1nc0gn30"}))
    assert eco_w["count"] == 1 and eco_w["products"][0]["seo_health"]["llms_txt"] is True

    eco_all = json.loads(tools.ecosystem_targets({}))
    assert eco_all["ok"] is True and eco_all["count"] == len(tools.ECOSYSTEM_PRODUCTS)

    g = json.loads(tools.growth_directories({"channel_type": "awesome-list"}))
    assert g["ok"] is True
    assert g["count"] == sum(1 for c in tools.GROWTH_CHANNELS if c["type"] == "awesome-list")
    assert g["hub_dir"] == str(hub)
    assert all(c["type"] == "awesome-list" and c["pack_exists"] is True for c in g["channels"])

    # Invalid channel_type rejected with bad_argument
    g_bad = json.loads(tools.growth_directories({"channel_type": "podcast"}))
    assert g_bad["ok"] is False and g_bad["error"]["code"] == "bad_argument"


def test_repo_has_no_hardcoded_personal_paths_or_secrets():
    binary_suffixes = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf"}
    checked_files = [
        ROOT / "__init__.py",
        ROOT / "tools.py",
        ROOT / "schemas.py",
        ROOT / "plugin.yaml",
        ROOT / "pyproject.toml",
        ROOT / "server.json",
        ROOT / "glama.json",
        ROOT / "README.md",
        ROOT / "SECURITY.md",
        ROOT / "CHANGELOG.md",
        ROOT / "docs" / "banner.png",
        ROOT / "skills" / "zoth-studio" / "SKILL.md",
        ROOT / "data" / "studio_tools.json",
        ROOT / "scripts" / "sync_catalog.py",
        ROOT / "bin" / "hermes-gateway",
        ROOT / ".github" / "workflows" / "ci.yml",
    ]
    personal_path_re = re.compile(r"/home/(?!ci-leak-test\b)[a-zA-Z0-9._-]+|/Users/[a-zA-Z0-9._-]+|[A-Za-z]:[/\\]Users[/\\][a-zA-Z0-9._-]+")
    secret_re = re.compile(r"ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[bp]-[A-Za-z0-9-]+")
    scanned_text_files = 0
    skipped_binary_files = 0
    for path in checked_files:
        assert path.exists(), f"Expected tracked file missing: {path}"
        if path.suffix.lower() in binary_suffixes:
            skipped_binary_files += 1
            continue
        text = path.read_text(encoding="utf-8")
        scanned_text_files += 1
        assert not personal_path_re.search(text), f"Hardcoded personal path in {path}"
        assert not secret_re.search(text), f"Potential secret in {path}"
    assert skipped_binary_files >= 1
    assert scanned_text_files == len(checked_files) - skipped_binary_files


def test_hermes_gateway_port_parser_and_redaction():
    ss_out = (
        'LISTEN 0 128 0.0.0.0:59999 0.0.0.0:* users:(("hermes",pid=999,fd=4))\n'
        'LISTEN 0 2048 127.0.0.1:51234 0.0.0.0:* users:(("hermes",pid=1525,fd=5))\n'
    )
    assert tools._parse_hermes_loopback_port(ss_out, pid=1525) == 51234
    assert tools._parse_hermes_loopback_port(ss_out, pid=None) == 51234
    # PID prefix collision must NOT match pid=15 against pid=1525
    assert tools._parse_hermes_loopback_port(ss_out, pid=15) is None
    assert tools._parse_hermes_loopback_port('LISTEN 0 128 0.0.0.0:51234 0.0.0.0:* users:(("hermes",pid=1525,fd=5))', pid=1525) is None
    assert tools._parse_hermes_loopback_port('LISTEN 0 128 0.0.0.0:59999 127.0.0.1:51234 users:(("hermes",pid=1525,fd=5))', pid=1525) is None

    synth_bearer = "Bearer " + "-".join(["sk", "dummy", "1234567890abcdef"])
    redacted = tools._redact_hermes_value({
        "path": "/" + "home/operator/.hermes/config.yaml",
        "win_path": "C:\\" + "Users\\operator\\.hermes\\state.db",
        "token": synth_bearer,
        "api_key": "opaque-secret-value",
        "auth_required": True,
    })
    assert redacted["path"] == "~/.hermes/config.yaml"
    assert "operator" not in redacted["win_path"]
    assert redacted["token"] == "[REDACTED]"
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["auth_required"] is True

    # Host ctx.redact_text hook is invoked when bound
    called = []
    ctx = Ctx(redactor=lambda s, force=False: (called.append(force), s.replace("CUSTOM_SECRET", "[HOST_REDACTED]"))[1])
    tools.bind_context(ctx)
    try:
        assert tools._redact_hermes_value("val=CUSTOM_SECRET") == "val=[HOST_REDACTED]"
        assert called == [True]
    finally:
        tools.bind_context(None)


def test_status_includes_hermes_gateway_live(monkeypatch):
    monkeypatch.setattr(tools, "SERVICES", [])
    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {
        "name": "Hermes Agent Gateway",
        "unit": "hermes-gateway.service",
        "port": 51234,
        "up": True,
        "active_state": "active",
        "sub_state": "running",
        "pid": 1525,
        "socket_exists": True,
        "socket_path": "~/.hermes/gateway.sock",
        "health": {"ok": True, "version": "0.23.3+1139", "auth_required": False},
    })
    res = json.loads(tools.status({}))
    assert res["ok"] is True
    assert res["hermes_gateway"]["up"] is True
    assert res["hermes_gateway"]["port"] == 51234
    assert res["hint"] is None


def test_hermes_gateway_probe_offline_fallback(tmp_path, monkeypatch):
    _hermes(tmp_path, monkeypatch)

    class _FailProc:
        returncode = 1
        stdout = ""

    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **kw: _FailProc())
    gw_off = tools._probe_hermes_gateway()
    assert gw_off["unit"] == "hermes-gateway.service"
    assert gw_off["port"] is None
    assert gw_off["up"] is False
    assert gw_off["socket_exists"] is False
    assert "/home/" not in json.dumps(gw_off)


def test_slash_command_read_only_routes(monkeypatch):
    monkeypatch.setattr(tools, "SERVICES", [])
    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {"up": False, "active_state": "unavailable", "port": None})
    assert "/zoth status" in tools.slash_command("help")
    assert "/zoth doctor" in tools.slash_command("help")
    assert "ZOTHOS loopback status" in tools.slash_command("status")
    assert "Zoth Studio + ZOTHOS Doctor" in tools.slash_command("doctor")
    assert "regex-droid-builder" in tools.slash_command("search regex")
    assert "zoth.tech/tools/zoth-autobot/" in tools.slash_command("tool zoth-autobot")
    assert "zoth-studio" in tools.slash_command("ecosystem")
    assert "awesome-list" in tools.slash_command("growth awesome-list")
    assert "Unknown /zoth subcommand" in tools.slash_command("bogus")


def test_all_five_config_schema_keys_via_ctx_get_config_and_env_precedence(tmp_path, monkeypatch):
    for env_key in (
        "ZOTH_BRIDGE_URL",
        "ZOTH_WORKSPACE_ROOT",
        "ZOTH_GROWTH_HUB_DIR",
        "ZOTH_WORLD_DIR",
        "ZOTH_STATUS_TIMEOUT_S",
    ):
        monkeypatch.delenv(env_key, raising=False)

    ws_cfg = tmp_path / "cfg_ws"
    (ws_cfg / "zoth-studio-v2" / "public").mkdir(parents=True)
    (ws_cfg / "zoth-studio-v2" / "public" / "robots.txt").write_text("User-agent: *\n", encoding="utf-8")
    hub_cfg = tmp_path / "cfg_hub"
    (hub_cfg / "submissions").mkdir(parents=True)
    world_cfg = tmp_path / "cfg_world"
    world_cfg.mkdir(parents=True)
    (world_cfg / "llms.txt").write_text("# world\n", encoding="utf-8")

    received = {}

    class BridgeHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received["path"] = self.path
            received["body"] = json.loads(raw.decode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def log_message(self, *a):
            pass

    with _http_server(BridgeHandler) as port:
        cfg_url = f"http://127.0.0.1:{port}/api/broadcast"
        ctx = Ctx(settings={
            "bridge_url": cfg_url,
            "workspace_root": str(ws_cfg),
            "growth_hub_dir": str(hub_cfg),
            "world_dir": str(world_cfg),
            "status_timeout_s": 1.25,
        })
        tools.bind_context(ctx)
        try:
            # 1. bridge_url
            b_res = json.loads(tools.bridge_post({"body": "cfg-test"}))
            assert b_res["ok"] is True
            assert received["path"] == "/api/broadcast"
            assert received["body"]["content"] == "cfg-test"

            # 2. workspace_root
            eco_studio = json.loads(tools.ecosystem_targets({"product": "zoth-studio"}))
            assert eco_studio["products"][0]["workspace_paths"] == [str(ws_cfg / "zoth-studio-v2")]
            assert eco_studio["products"][0]["seo_health"]["robots_txt"] is True

            # 3. growth_hub_dir
            growth_res = json.loads(tools.growth_directories({}))
            assert growth_res["hub_dir"] == str(hub_cfg)

            # 4. world_dir
            eco_world = json.loads(tools.ecosystem_targets({"product": "1nc0gn30"}))
            assert eco_world["products"][0]["public_dir"] == str(world_cfg)
            assert eco_world["products"][0]["seo_health"]["llms_txt"] is True

            # 5. status_timeout_s
            assert tools._resolve_status_timeout() == 1.25

            # Environment variables take precedence over ctx.get_config() for all 5 keys
            ws_env = tmp_path / "env_ws"
            hub_env = tmp_path / "env_hub"
            world_env = tmp_path / "env_world"
            monkeypatch.setenv("ZOTH_BRIDGE_URL", "http://127.0.0.1:8102/api/env-override")
            monkeypatch.setenv("ZOTH_WORKSPACE_ROOT", str(ws_env))
            monkeypatch.setenv("ZOTH_GROWTH_HUB_DIR", str(hub_env))
            monkeypatch.setenv("ZOTH_WORLD_DIR", str(world_env))
            monkeypatch.setenv("ZOTH_STATUS_TIMEOUT_S", "7.5")

            assert tools._resolve_bridge_url() == "http://127.0.0.1:8102/api/env-override"
            assert tools._workspace_root() == ws_env
            assert tools._growth_hub_dir() == hub_env
            assert tools._world_of_zoth_dir() == world_env
            assert tools._resolve_status_timeout() == 7.5
        finally:
            tools.bind_context(None)


def test_status_summary_counts_healthy_unhealthy_timed_out_and_offline(monkeypatch):
    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {"up": False, "active_state": "unavailable"})

    # 1. Real HTTP server probing healthy (200 OK), HTTP 500, and degraded JSON body
    class MixedHTTP(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/healthy":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
            elif self.path == "/http500":
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b'{"ok":false}')
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":false,"status":"degraded"}')

        def log_message(self, *a):
            pass

    with _http_server(MixedHTTP) as port:
        monkeypatch.setattr(tools, "SERVICES", [
            ("HealthySvc", port, "/healthy"),
            ("Err500Svc", port, "/http500"),
            ("DegradedSvc", port, "/degraded"),
        ])
        res_http = json.loads(tools.status({"include_gateway": False}))
    assert res_http["ok"] is True
    assert res_http["total"] == 3
    assert res_http["up"] == 3
    assert res_http["healthy_count"] == 1
    assert res_http["unhealthy_count"] == 2
    assert res_http["timed_out_count"] == 0
    assert type(res_http["healthy_count"]) is int
    assert type(res_http["unhealthy_count"]) is int
    assert type(res_http["timed_out_count"]) is int

    # 2. Mixed healthy + unhealthy + offline + timed-out within short budget
    monkeypatch.setattr(tools, "STATUS_TOTAL_TIMEOUT", 0.25)
    monkeypatch.setattr(tools, "SERVICES", [
        ("Healthy", 1001, "/health"),
        ("Unhealthy", 1002, "/health"),
        ("Offline", 1003, "/health"),
        ("TimedOut", 1004, "/health"),
    ])

    def _fake_probe(port, path, timeout=1.5):
        if port == 1001:
            return tools._ProbeResult(True, {"ok": True}, http_status=200, healthy=True, latency_ms=2.0)
        if port == 1002:
            return tools._ProbeResult(True, None, http_status=503, healthy=False, latency_ms=3.0, probe_error="http_503")
        if port == 1003:
            return tools._ProbeResult(False, None, http_status=None, healthy=False)
        time.sleep(1.2)
        return tools._ProbeResult(True, {"ok": True}, http_status=200, healthy=True)

    monkeypatch.setattr(tools, "_probe", _fake_probe)
    res_mix = json.loads(tools.status({"include_gateway": False}))
    assert res_mix["ok"] is True
    assert res_mix["host"] == "127.0.0.1"
    assert res_mix["total"] == 4
    assert res_mix["up"] == 2
    assert res_mix["healthy_count"] == 1
    assert res_mix["unhealthy_count"] == 1
    assert res_mix["timed_out_count"] == 1
    assert res_mix["services"][3].get("timed_out") is True

    # 3. All offline -> healthy=0, unhealthy=0, timed_out=0
    monkeypatch.setattr(tools, "SERVICES", [("DownA", 2001, "/health"), ("DownB", 2002, "/health")])
    monkeypatch.setattr(tools, "_probe", lambda port, path, timeout=1.5: tools._ProbeResult(False, None, healthy=False))
    res_off = json.loads(tools.status({"include_gateway": False}))
    assert res_off["up"] == 0
    assert res_off["total"] == 2
    assert res_off["healthy_count"] == 0
    assert res_off["unhealthy_count"] == 0
    assert res_off["timed_out_count"] == 0
    assert res_off["hint"] is not None


def test_slash_command_doctor_read_only_and_settings(tmp_path, monkeypatch):
    hermes_home = tmp_path / "uncreated_hermes"
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    for env_key in (
        "ZOTH_BRIDGE_URL",
        "ZOTH_WORKSPACE_ROOT",
        "ZOTH_GROWTH_HUB_DIR",
        "ZOTH_WORLD_DIR",
        "ZOTH_STATUS_TIMEOUT_S",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.delitem(sys.modules, "hermes_constants", raising=False)

    monkeypatch.setattr(tools, "SERVICES", [
        ("SvcHealthy", 3001, "/health"),
        ("SvcDegraded", 3002, "/health"),
    ])
    monkeypatch.setattr(
        tools,
        "_probe",
        lambda port, path, timeout=1.5: (
            tools._ProbeResult(True, {"ok": True}, http_status=200, healthy=True)
            if port == 3001
            else tools._ProbeResult(True, None, http_status=500, healthy=False, probe_error="http_500")
        ),
    )
    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {
        "up": True,
        "active_state": "active",
        "port": 51234,
    })

    before_entries = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))

    ctx = Ctx(settings={
        "bridge_url": "http://127.0.0.1:8102/api/broadcast",
        "status_timeout_s": 2.5,
        "enabled": True,
    })
    tools.bind_context(ctx)
    try:
        out = tools.slash_command("doctor")
    finally:
        tools.bind_context(None)

    after_entries = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    assert before_entries == after_entries
    assert not hermes_home.exists()

    assert f"plugin_version: {tools.PLUGIN_VERSION}" in out
    assert "1.4.2" in out
    assert "88 tools" in out
    assert "studio_base_url: https://zoth.tech" in out
    assert "bridge_url: http://127.0.0.1:8102/api/broadcast (loopback: ok)" in out
    assert "status_timeout_s: 2.5s" in out
    assert "enabled: true (context: bound)" in out
    assert "bridge_url=config" in out
    assert "status_timeout_s=config" in out
    assert "services: 2/2 up (healthy=1, unhealthy=1, timed_out=0" in out
    assert "gateway: UP (active, port=51234)" in out

    # Unbound context + disabled flag check
    out_unbound = tools.slash_command("doctor")
    assert "context: unbound" in out_unbound
    assert "configured_settings: defaults" in out_unbound

    ctx_disabled = Ctx(settings={"enabled": False})
    tools.bind_context(ctx_disabled)
    try:
        out_disabled = tools.slash_command("doctor")
        assert "enabled: false (context: bound)" in out_disabled
    finally:
        tools.bind_context(None)


def test_hot_reload_lifecycle_register_unload_register(tmp_path, monkeypatch):
    monkeypatch.delenv("ZOTH_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("ZOTH_STATUS_TIMEOUT_S", raising=False)

    ws1 = tmp_path / "ws_first"
    ws2 = tmp_path / "ws_second"

    ctx1 = Ctx(settings={"workspace_root": str(ws1), "status_timeout_s": 1.5})
    mod.register(ctx1)
    assert tools._ctx is ctx1
    assert tools._workspace_root() == ws1
    assert tools._resolve_status_timeout() == 1.5
    assert len(ctx1._unloads) == 1
    assert len(ctx1.tools) == 7

    # Unload first registration -> context cleared and settings revert to defaults
    for cb in ctx1._unloads:
        cb()
    assert tools._ctx is None
    assert tools._resolve_status_timeout() == tools.STATUS_TOTAL_TIMEOUT
    assert tools._workspace_root() != ws1

    # Second registration (hot-reload) cleanly binds new context and settings
    ctx2 = Ctx(settings={"workspace_root": str(ws2), "status_timeout_s": 6.0})
    mod.register(ctx2)
    try:
        assert tools._ctx is ctx2
        assert tools._workspace_root() == ws2
        assert tools._resolve_status_timeout() == 6.0
        assert set(ctx2.tools) == set(ctx1.tools)
        assert "zoth" in ctx2.commands
        assert "zoth-studio" in ctx2.skills
        assert len(ctx2._unloads) == 1
    finally:
        for cb in ctx2._unloads:
            cb()
    assert tools._ctx is None


def test_multi_profile_hermes_home_switching(tmp_path, monkeypatch):
    alpha = tmp_path / "profiles" / "alpha"
    beta = tmp_path / "profiles" / "beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    (alpha / "gateway.sock").write_text("", encoding="utf-8")

    # 1. Switching via HERMES_HOME env fallback (when hermes_constants is absent)
    monkeypatch.setitem(sys.modules, "hermes_constants", None)

    class _FailProc:
        returncode = 1
        stdout = ""

    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **kw: _FailProc())
    monkeypatch.setenv("HERMES_HOME", str(alpha))
    gw_a = tools._probe_hermes_gateway()
    assert gw_a["socket_exists"] is True

    captured_a = _capture_git(monkeypatch)
    pull_a = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    assert pull_a["ok"] is True
    assert Path(pull_a["path"]) == (alpha / "plugin-data" / "zoth" / "tools" / _REPO).resolve()
    assert captured_a["cmd"][-1] == pull_a["path"]

    # Switch to profile beta dynamically without reloading module
    monkeypatch.setenv("HERMES_HOME", str(beta))
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **kw: _FailProc())
    gw_b = tools._probe_hermes_gateway()
    assert gw_b["socket_exists"] is False

    captured_b = _capture_git(monkeypatch)
    pull_b = json.loads(tools.pull_tool({"tool_id": _PUBLISHED}))
    assert pull_b["ok"] is True
    assert Path(pull_b["path"]) == (beta / "plugin-data" / "zoth" / "tools" / _REPO).resolve()
    assert captured_b["cmd"][-1] == pull_b["path"]
    assert str(alpha) not in pull_b["path"]

    # 2. Switching via dynamic hermes_constants.get_hermes_home()
    active_profile = [alpha]
    fake_hc = types.ModuleType("hermes_constants")
    fake_hc.get_hermes_home = lambda: active_profile[0]
    monkeypatch.setitem(sys.modules, "hermes_constants", fake_hc)
    assert tools._hermes_home().resolve() == alpha.resolve()
    active_profile[0] = beta
    assert tools._hermes_home().resolve() == beta.resolve()


def test_thread_safe_concurrent_tool_calls(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    hub = tmp_path / "hub"
    world = tmp_path / "world"
    ws.mkdir()
    hub.mkdir()
    world.mkdir()

    monkeypatch.setenv("ZOTH_WORKSPACE_ROOT", str(ws))
    monkeypatch.setenv("ZOTH_GROWTH_HUB_DIR", str(hub))
    monkeypatch.setenv("ZOTH_WORLD_DIR", str(world))
    monkeypatch.setattr(tools, "SERVICES", [
        ("ConcHealthy", 4001, "/health"),
        ("ConcUnhealthy", 4002, "/health"),
    ])
    monkeypatch.setattr(
        tools,
        "_probe",
        lambda port, path, timeout=1.5: (
            tools._ProbeResult(True, {"ok": True}, http_status=200, healthy=True)
            if port == 4001
            else tools._ProbeResult(True, None, http_status=500, healthy=False, probe_error="http_500")
        ),
    )
    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {
        "up": False,
        "active_state": "unavailable",
        "port": None,
    })

    worker_count = 12
    barrier = threading.Barrier(worker_count)
    errors: list[Exception] = []
    err_lock = threading.Lock()

    def _worker(idx: int):
        try:
            barrier.wait(timeout=5.0)
            for _ in range(6):
                s = json.loads(tools.studio_search({"query": "bot", "limit": 5}))
                assert s["ok"] is True and s["total_catalog"] == 88

                t = json.loads(tools.studio_tool({"tool_id": "zoth-autobot"}))
                assert t["ok"] is True and t["local_port"] == 8192

                st = json.loads(tools.status({"include_gateway": True}))
                assert st["ok"] is True
                assert st["up"] == 2 and st["total"] == 2
                assert st["healthy_count"] == 1
                assert st["unhealthy_count"] == 1
                assert st["timed_out_count"] == 0

                eco = json.loads(tools.ecosystem_targets({"product": "zoth-studio"}))
                assert eco["ok"] is True and eco["count"] == 1

                gr = json.loads(tools.growth_directories({"channel_type": "directory"}))
                assert gr["ok"] is True and gr["count"] >= 1

                if idx % 3 == 0:
                    doc = tools.slash_command("doctor")
                    assert tools.PLUGIN_VERSION in doc and "88 tools" in doc
        except Exception as exc:  # noqa: BLE001
            with err_lock:
                errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(worker_count)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=15.0)
        assert not th.is_alive(), "concurrent worker thread deadlocked"
    assert errors == []
