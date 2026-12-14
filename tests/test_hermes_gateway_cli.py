import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GW_PATH = ROOT / "bin" / "hermes-gateway"


def _load_gw():
    loader = importlib.machinery.SourceFileLoader("hermes_gateway_cli", str(GW_PATH))
    spec = importlib.util.spec_from_loader("hermes_gateway_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


gw = _load_gw()


def test_gw_parse_loopback_port_rejects_remote_spoof_and_pid_prefix():
    assert gw.parse_loopback_port(None, pid=1525) is None
    assert gw.parse_loopback_port("", pid=1525) is None

    # Remote address spoof (local is 0.0.0.0, peer is 127.0.0.1)
    spoof = 'LISTEN 0 128 0.0.0.0:59999 127.0.0.1:51234 users:(("hermes",pid=1525,fd=5))\n'
    assert gw.parse_loopback_port(spoof, pid=1525) is None

    # Non-LISTEN state rejected
    estab = 'ESTAB 0 0 127.0.0.1:51234 127.0.0.1:44444 users:(("hermes",pid=1525,fd=5))\n'
    assert gw.parse_loopback_port(estab, pid=1525) is None

    # PID prefix collision: pid=15 must NOT match pid=1525
    other = 'LISTEN 0 128 127.0.0.1:44444 0.0.0.0:* users:(("unrelated",pid=1525,fd=5))\n'
    assert gw.parse_loopback_port(other, pid=15) is None
    assert gw.parse_loopback_port(other, pid=1525) == 44444

    # Known PID with no matching listener must NOT fall back to arbitrary "hermes" process
    mixed = 'LISTEN 0 128 127.0.0.1:51234 0.0.0.0:* users:(("hermes",pid=9999,fd=5))\n'
    assert gw.parse_loopback_port(mixed, pid=1525) is None
    assert gw.parse_loopback_port(mixed, pid=None) == 51234

    # Privileged / out-of-range ports rejected; boundaries accepted
    assert gw.parse_loopback_port('LISTEN 0 128 127.0.0.1:80 0.0.0.0:* users:(("hermes",pid=10,fd=5))', pid=10) is None
    assert gw.parse_loopback_port('LISTEN 0 128 127.0.0.1:1023 0.0.0.0:* users:(("hermes",pid=10,fd=5))', pid=10) is None
    assert gw.parse_loopback_port('LISTEN 0 128 127.0.0.1:65536 0.0.0.0:* users:(("hermes",pid=10,fd=5))', pid=10) is None
    assert gw.parse_loopback_port('LISTEN 0 128 127.0.0.1:1024 0.0.0.0:* users:(("hermes",pid=10,fd=5))', pid=10) == 1024
    assert gw.parse_loopback_port('LISTEN 0 128 127.0.0.1:65535 0.0.0.0:* users:(("hermes",pid=10,fd=5))', pid=10) == 65535


def test_gw_probe_loopback_json_refuses_redirects_bad_inputs_and_http_errors(monkeypatch):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redir":
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.end_headers()
            elif self.path == "/err500":
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b'{"ok":false}')
            elif self.path == "/ok":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "ok": True,
                    "access_token": "opaque_secret_val",
                    "auth_required": True,
                    "path": "/" + "home/alice/.hermes/state.db",
                }).encode("utf-8"))
            else:
                # Write malformed HTTP line to exercise HTTPException handling
                self.wfile.write(b"NOT_HTTP\r\n")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_port
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        assert gw.probe_loopback_json(port, "/redir") is None
        assert gw.probe_loopback_json(port, "/err500") is None
        assert gw.probe_loopback_json(port, "/badhttp") is None
        assert gw.probe_loopback_json(True, "/ok") is None
        assert gw.probe_loopback_json(port, "//evil.example") is None
        assert gw.probe_loopback_json(port, "/ok\r\nX-Bad: 1") is None
        ok_data = gw.probe_loopback_json(port, "/ok")
        assert ok_data["ok"] is True
        assert ok_data["auth_required"] is True
        assert ok_data["access_token"] == "[REDACTED]"
        assert ok_data["path"] == "~/.hermes/state.db"
    finally:
        srv.shutdown()
        srv.server_close()


def test_gw_redact_obj_keys_patterns_pem_windows_and_depth():
    synth_pem = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA12345"
    synth_jwt = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    synth_aws = "AKIA" + "IOSFODNN7EXAMPLE"
    synth_sk = "sk-" + "proj-abcdef1234567890"
    posix_home = "/" + "home/alice"
    mac_home = "/" + "Users/bob"
    win_home = "C:\\" + "Users\\alice"
    payload = {
        "api_key": "raw-val",
        "access_token": "raw-val-2",
        "x-api-key": "raw-val-3",
        "client_secret": "raw-val-4",
        "auth_required": False,
        "token_count": 42,
        "pem": synth_pem,
        "jwt": synth_jwt,
        "aws": synth_aws,
        "sk": synth_sk,
        "win": win_home + "\\.hermes\\state.db",
        "posix": posix_home + "/.hermes/state.db",
        "file_uri": "file://localhost" + posix_home + "/.hermes/state.db",
        "tuple_val": (mac_home + "/secret",),
        posix_home + "/key": "val",
    }
    red = gw.redact_obj(payload)
    assert red["api_key"] == "[REDACTED]"
    assert red["access_token"] == "[REDACTED]"
    assert red["x-api-key"] == "[REDACTED]"
    assert red["client_secret"] == "[REDACTED]"
    assert red["auth_required"] is False
    assert red["token_count"] == 42
    assert "MIIEow" not in red["pem"]
    assert "SflKxw" not in red["jwt"]
    assert "IOSFODNN7EXAMPLE" not in red["aws"]
    assert "abcdef1234567890" not in red["sk"]
    assert "alice" not in red["win"]
    assert red["posix"] == "~/.hermes/state.db"
    assert red["file_uri"] == "~/.hermes/state.db"
    assert red["tuple_val"] == ["~/secret"]
    assert "~/key" in red

    # Depth cap prevents RecursionError
    deep = cur = {}
    for _ in range(40):
        nxt = {}
        cur["k"] = nxt
        cur = nxt
    red_deep = gw.redact_obj(deep)
    assert isinstance(red_deep, dict)


def test_gw_read_safe_local_files_and_warnings(tmp_path, monkeypatch):
    hdir = tmp_path / "hermes"
    hdir.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hdir))
    (hdir / "gateway.sock").write_text("", encoding="utf-8")
    with open(hdir / "state.db", "wb") as fh:
        fh.truncate(1024**3)
    (hdir / "gateway_state.json").write_text(
        json.dumps({
            "platforms": {
                "telegram": {"state": "fatal", "error_code": "TOKEN_REVOKED", "updated_at": "2026-01-01T00:00:00Z"},
                "discord": {"state": "connected"},
            },
            "served_profiles": ["main", "ops"],
        }),
        encoding="utf-8",
    )
    # Decoy secret files that must never be opened/leaked
    (hdir / ".env").write_text("OPENAI_API_KEY=" + "sk-" + "decoyneverread123456\n", encoding="utf-8")
    (hdir / "auth.json").write_text('{"token":"never-read-token"}\n', encoding="utf-8")

    local = gw.read_safe_local_files()
    assert local["socketExists"] is True
    assert local["stateDbBytes"] == 1024**3
    assert local["stateDbGb"] == 1.0
    assert local["servedProfiles"] == ["main", "ops"]
    assert local["platforms"]["telegram"]["state"] == "fatal"

    monkeypatch.setattr(gw, "read_systemd_unit", lambda: {
        "available": True,
        "unit": gw.UNIT_NAME,
        "active": True,
        "activeState": "active",
        "subState": "running",
        "pid": 1234,
        "memoryCurrentMb": 120.0,
        "memoryPeakMb": 3500.0,
        "memoryPeakBytes": 3 * 1024**3 + 100,
        "hardening": {"noNewPrivileges": False, "privateTmp": True},
    })
    monkeypatch.setattr(gw, "discover_loopback_port", lambda pid=None: None)
    status = gw.collect_status()
    codes = {w["code"] for w in status["warnings"]}
    assert "STATE_DB_LARGE" in codes
    assert "PLATFORM_TELEGRAM_FATAL" in codes
    assert "PLATFORM_DISCORD_FATAL" not in codes
    assert "CGROUP_MEMORY_PEAK_HIGH" in codes
    assert "UNIT_HARDENING_PENDING" in codes
    dumped = json.dumps(status)
    assert "decoyneverread" not in dumped
    assert "never-read-token" not in dumped


def test_gw_cli_subcommands_version_strict_and_guards(monkeypatch, capsys):
    assert gw.main(["--help"]) == 0
    assert "hermes-gateway" in capsys.readouterr().out

    assert gw.main(["--version", "--json"]) == 0
    ver = json.loads(capsys.readouterr().out)
    assert ver["wrapperVersion"] == gw.VERSION

    # NUL byte and leading-dash passthrough injection rejected
    assert gw.main(["status\x00x"]) == 2
    assert gw.main(["--unknown-flag"]) == 2
    assert gw.main(["doctor", "--fix"]) == 2
    assert gw.main(["status", "--bogus"]) == 2

    # health / port with --strict exit 1 when offline, 0 without --strict
    monkeypatch.setattr(gw, "read_systemd_unit", lambda: {
        "available": False, "unit": gw.UNIT_NAME, "active": False,
        "activeState": "unavailable", "subState": "unknown", "pid": None,
        "memoryCurrentMb": None, "memoryPeakMb": None, "memoryPeakBytes": None,
        "hardening": {},
    })
    monkeypatch.setattr(gw, "discover_loopback_port", lambda pid=None: None)
    assert gw.main(["port", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert gw.main(["port", "--json", "--strict"]) == 1
    capsys.readouterr()
    assert gw.main(["health", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert gw.main(["health", "--json", "--strict"]) == 1
    capsys.readouterr()

    # Passthrough missing binary exits 127
    monkeypatch.setattr(gw, "resolve_hermes_binary", lambda: None)
    assert gw.main(["doctor"]) == 127

    # Passthrough exec invokes expected argv
    called = {}
    monkeypatch.setattr(gw, "resolve_hermes_binary", lambda: ["/fake/hermes"])
    monkeypatch.setattr(gw, "_exec_hermes", lambda argv: (called.setdefault("argv", argv), 0)[1])
    assert gw.main(["list", "--json"]) == 0
    assert called["argv"] == ["/fake/hermes", "gateway", "list", "--json"]


def test_gw_subprocess_zero_home_leak(tmp_path):
    fake_home = "/" + "home/ci-leak-probe"
    env = {
        **os.environ,
        "HOME": fake_home,
        "HERMES_HOME": str(tmp_path / "hermes-home"),
    }
    proc = subprocess.run(
        [sys.executable, str(GW_PATH), "status", "--json"],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0
    assert fake_home not in proc.stdout
    data = json.loads(proc.stdout)
    assert data["readOnly"] is True
