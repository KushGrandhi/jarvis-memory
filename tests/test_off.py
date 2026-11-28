"""`jarvis off`: the context hooks print nothing and never start jarvisd (PLAN D0 item 10)."""
import json
import os
import subprocess
import sys

from jarvis import cli, client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "bin", "jarvis-context")


def _hook(op, home):
    env = dict(os.environ, JARVIS_HOME=str(home), JARVIS_SOCKET=str(home / "none.sock"))
    return subprocess.run([sys.executable, HOOK, op], input=json.dumps({"cwd": str(home), "prompt": "hi"}),
                          capture_output=True, text=True, env=env, timeout=30)


def test_off_hooks_print_nothing_and_start_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    cli.main(["off"])
    assert client.is_off()
    for op in ("session", "prompt"):
        r = _hook(op, tmp_path)
        assert r.returncode == 0 and r.stdout == ""
    assert not (tmp_path / "logs").exists()  # start_daemon() creates logs/ before spawning jarvisd


def test_on_removes_the_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    cli.main(["off"])
    cli.main(["on"])
    assert not client.is_off()
    cli.main(["on"])  # idempotent
    assert not client.is_off()
