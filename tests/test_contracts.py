import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_plugin():
    if "zoth_plugin" in sys.modules:
        return sys.modules["zoth_plugin"]
    spec = importlib.util.spec_from_file_location(
        "zoth_plugin", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["zoth_plugin"] = mod
    spec.loader.exec_module(mod)
    return mod


mod = _load_plugin()
tools = mod.tools


def _parse_manifest_top_fields(text: str) -> dict:
    """Minimal stdlib YAML parser for top-level scalar fields and simple lists in plugin.yaml."""
    out: dict = {}
    current_list: str | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw.startswith(" "):
            current_list = None
            if ":" in raw:
                k, v = raw.split(":", 1)
                k = k.strip()
                v = v.strip()
                if v == "[]":
                    out[k] = []
                elif v == "":
                    out[k] = []
                    current_list = k
                else:
                    out[k] = v.strip('"').strip("'")
        elif current_list and raw.startswith("  - "):
            out[current_list].append(raw.strip()[2:].strip().strip('"').strip("'"))
    return out


class _Ctx:
    def __init__(self):
        self.tools = {}
        self.skills = {}
        self.commands = {}
        self.unloads = []

    def register_tool(self, name, toolset, schema, handler):
        self.tools[name] = (schema, handler)

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_command(self, name, handler, description="", args_hint=""):
        self.commands[name] = (handler, description, args_hint)

    def on_unload(self, cb):
        self.unloads.append(cb)


def test_manifest_provides_tools_and_v2_fields_match_registrations():
    manifest = _parse_manifest_top_fields((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    ctx = _Ctx()
    mod.register(ctx)
    assert manifest["name"] == "zoth"
    assert manifest["manifest_version"] == "2"
    assert manifest["api_version"] == "1"
    assert manifest["license"] == "MIT"
    assert manifest["provides_tools"] == list(ctx.tools.keys())
    assert manifest["provides_hooks"] == []
    # Manifest v2 must NOT include unknown key provides_middleware (which triggers loader warnings)
    assert "provides_middleware" not in manifest
    assert "zoth" in ctx.commands
    assert "doctor" in ctx.commands["zoth"][2]
    assert "zoth-studio" in ctx.skills
    assert len(ctx.unloads) == 1
    ctx.unloads[0]()


def test_manifest_versions_aligned_across_all_files():
    manifest = _parse_manifest_top_fields((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    ver = manifest["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", ver)

    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    glama = json.loads((ROOT / "glama.json").read_text(encoding="utf-8"))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    assert tools.PLUGIN_VERSION == ver
    assert mod.__version__ == ver
    assert server["version"] == ver
    assert glama["version"] == ver
    assert f"✓ zoth {ver}" in readme
    assert "docs/banner.png" in readme
    assert (ROOT / "docs" / "banner.png").is_file()
    assert (ROOT / "SECURITY.md").is_file()
    m = re.search(r"## Changelog[\s\S]*?### (\d+\.\d+\.\d+)", readme)
    assert m and m.group(1) == ver
    cm = re.search(r"## \[(\d+\.\d+\.\d+)\]", changelog)
    assert cm and cm.group(1) == ver
    assert "## [1.4.0]" in changelog


def test_glama_env_vars_and_server_json_integrity():
    glama = json.loads((ROOT / "glama.json").read_text(encoding="utf-8"))
    env_vars = set(glama["environmentVariables"])
    tools_src = (ROOT / "tools.py").read_text(encoding="utf-8")
    referenced = set(re.findall(r'os\.environ\.get\(\s*"((?:HERMES|ZOTH)_[A-Z0-9_]+)"', tools_src))
    referenced.update(re.findall(r'_resolve_dir_setting\(\s*"(ZOTH_[A-Z0-9_]+)"', tools_src))
    assert referenced.issubset(env_vars), f"Missing from glama.json: {referenced - env_vars}"
    assert "pip install" not in glama["buildSpec"]["command"]

    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    assert "icons" not in server or all((ROOT / icon["src"].split("/main/", 1)[-1]).exists() for icon in server["icons"])


def test_skill_md_frontmatter_and_tool_references():
    ctx = _Ctx()
    mod.register(ctx)
    skill_text = (ROOT / "skills" / "zoth-studio" / "SKILL.md").read_text(encoding="utf-8")
    assert skill_text.startswith("---\n")
    parts = skill_text.split("---\n", 2)
    assert len(parts) == 3
    fm = parts[1]
    assert "name: zoth-studio" in fm
    assert "description:" in fm
    referenced = set(re.findall(r"`(zoth_[a-z0-9_]+)`", skill_text))
    assert referenced == set(ctx.tools.keys())


def test_all_tool_schemas_valid_json_schema_and_execution_types_documented():
    ctx = _Ctx()
    mod.register(ctx)
    for name, (schema, _) in ctx.tools.items():
        assert schema["name"] == name
        assert re.fullmatch(r"zoth_[a-z0-9_]+", name)
        assert isinstance(schema["description"], str) and len(schema["description"]) >= 20
        params = schema["parameters"]
        assert params["type"] == "object"
        assert isinstance(params["properties"], dict)
        assert isinstance(params["required"], list)
        assert set(params["required"]).issubset(params["properties"].keys())
        for prop in params["properties"].values():
            assert prop["type"] in {"string", "integer", "number", "boolean", "array", "object"}
            assert isinstance(prop.get("description"), str) and prop["description"].strip()

    actual_exec_types = {t["execution_type"] for t in tools._tools()}
    search_desc = mod.schemas.STUDIO_SEARCH["parameters"]["properties"]["execution_type"]["description"]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "zoth-studio" / "SKILL.md").read_text(encoding="utf-8")
    for et in actual_exec_types:
        assert et in search_desc, f"{et} missing from schemas.STUDIO_SEARCH"
        assert et in readme, f"{et} missing from README.md"
        assert et in skill, f"{et} missing from SKILL.md"


def test_all_error_codes_documented_in_readme():
    src = (ROOT / "tools.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'_err\(\s*"([a-z0-9_]+)"', src))
    codes.update(re.findall(r'_GitError\(\s*"([a-z0-9_]+)"', src))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for code in sorted(codes):
        assert code in readme, f"Error code {code!r} undocumented in README.md"


def test_every_handler_never_raises_on_malformed_args(monkeypatch):
    ctx = _Ctx()
    mod.register(ctx)
    monkeypatch.setattr(tools, "_probe", lambda port, path, timeout=1.5: (False, None))
    monkeypatch.setattr(tools, "_probe_hermes_gateway", lambda: {"up": False, "active_state": "unavailable"})
    monkeypatch.setattr(tools.shutil, "which", lambda _name: None)

    bad_inputs = [{}, None, "bad", 123, [], {"tool_id": 123}, {"tool_id": ["x"]}, {"body": 123}, {"limit": object()}]
    for name, (_, handler) in ctx.tools.items():
        for arg in bad_inputs:
            raw = handler(arg)
            parsed = json.loads(raw)
            assert isinstance(parsed.get("ok"), bool), (name, arg)

    r_num = json.loads(tools.studio_tool({"tool_id": 123}))
    assert r_num["ok"] is False and r_num["error"]["code"] == "unknown_tool"


def test_sync_catalog_helpers(tmp_path):
    spec = importlib.util.spec_from_file_location("sync_catalog", ROOT / "scripts" / "sync_catalog.py")
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)

    assert sync._normalize_port(None) is None
    assert sync._normalize_port(True) is None
    assert sync._normalize_port(8100.9) is None
    assert sync._normalize_port(0) is None
    assert sync._normalize_port(65536) is None
    assert sync._normalize_port("abc") is None
    assert sync._normalize_port("8192") == 8192
    assert sync._normalize_port(8192) == 8192

    assert sync._normalize_github_url("https://github.com/1nc0gn30/zoth-autobot/tree/main") == "https://github.com/1nc0gn30/zoth-autobot"
    assert sync._normalize_github_url("https://github.com/1nc0gn30/zoth-autobot.git") == "https://github.com/1nc0gn30/zoth-autobot"

    # Fallback to public/api/tools.json
    studio = tmp_path / "studio"
    (studio / "public" / "api").mkdir(parents=True)
    (studio / "public" / "api" / "tools.json").write_text(json.dumps({"tools": [{"id": "demo"}]}), encoding="utf-8")
    assert sync.load(studio) == [{"id": "demo"}]
