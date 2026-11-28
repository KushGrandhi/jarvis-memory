"""Per-prompt hints are off by default; the gate's V arm forces them per request (D0 item 1)."""
import json
import threading
import types

from jarvis import context, daemon


def _state():
    return types.SimpleNamespace(lock=threading.Lock(), db=None, cfg=types.SimpleNamespace(vault="/v", blobs="/b"),
                                 warnings={}, last_index=None, code="x")


def _config(tmp_path, monkeypatch, **cfg):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps(dict({"vault": str(tmp_path)}, **cfg)))


def _fake_blocks(monkeypatch):
    monkeypatch.setattr(context, "session_block", lambda *a, **k: ("", []))
    monkeypatch.setattr(context, "prompt_block", lambda *a, **k: ("<hits>", ["n"], True))


def test_hints_off_by_default(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch)
    _fake_blocks(monkeypatch)
    assert daemon.handle(_state(), {"op": "prompt", "prompt": "where is the retry endpoint"}) == ""


def test_request_flag_forces_hints(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch)
    _fake_blocks(monkeypatch)
    assert daemon.handle(_state(), {"op": "prompt", "prompt": "x", "hints": True}) == "<hits>"


def test_config_turns_hints_on(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, prompt_hints=True)
    _fake_blocks(monkeypatch)
    assert daemon.handle(_state(), {"op": "prompt", "prompt": "x"}) == "<hits>"
