"""Install/uninstall touch only what Jarvis owns (tested on a copy, never real settings)."""
import json
import subprocess

import pytest

from jarvis import install

V1 = {"model": "opus", "autoMemoryDirectory": "~/vault", "hooks": {"UserPromptSubmit": [{"hooks": [
    {"type": "command", "command": "/Users/me/.brain/venv/bin/python /Users/me/.brain/brain.py hook"}]}],
    "Notification": [{"hooks": [{"type": "command", "command": "say hi"}]}]}}


@pytest.fixture
def settings(tmp_path, monkeypatch):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps(V1))
    monkeypatch.setattr(install, "SETTINGS", str(p))
    monkeypatch.setattr(install, "STATE", str(tmp_path / "state.json"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    return p


def test_install_twice_then_uninstall_restores_and_keeps_user_edits(settings):
    install.install_claude_code("/x/python")
    install.install_claude_code("/x/python")  # idempotent: no duplicate hooks
    s = json.loads(settings.read_text())
    cmds = [h["command"] for gs in s["hooks"].values() for g in gs for h in g["hooks"]]
    assert len(cmds) == len(set(cmds)) and not any("brain.py" in c for c in cmds)
    assert s["autoMemoryEnabled"] is False and "autoMemoryDirectory" not in s
    s["model"] = "sonnet"  # an edit made after install must survive uninstall
    settings.write_text(json.dumps(s))
    install.uninstall_claude_code()
    after = json.loads(settings.read_text())
    assert after["model"] == "sonnet" and after["autoMemoryDirectory"] == "~/vault"
    assert "autoMemoryEnabled" not in after and "permissions" not in after
    assert after["hooks"]["Notification"] == V1["hooks"]["Notification"]
    assert any("brain.py" in h["command"] for g in after["hooks"]["UserPromptSubmit"] for h in g["hooks"])
    assert not any("jarvis" in h["command"].lower() for gs in after["hooks"].values() for g in gs for h in g["hooks"])


def test_install_without_settings_file(settings):
    settings.unlink()
    install.install_claude_code("/x/python")
    assert json.loads(settings.read_text())["autoMemoryEnabled"] is False
