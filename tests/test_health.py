"""Health warnings must be true: mining checks only when the miner runs (PLAN D0 item 4)."""
import json
import time

from jarvis import health


def _stale_queue(home):
    (home / "queue.jsonl").write_text(json.dumps({"state": "pending", "ts": time.time() - 7200}) + "\n")
    (home / "backups").mkdir()
    (home / "backups" / "last-ok").write_text("")


def test_no_miner_warning_when_miner_is_off(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    _stale_queue(tmp_path)
    assert health.check(None, jobs={"backup", "episodes"}) == []


def test_miner_warning_when_miner_runs_and_is_stuck(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    _stale_queue(tmp_path)
    assert health.check(None, jobs={"backup", "miner"}) == ["miner is behind (sessions waiting over an hour)"]


def test_backup_warning_always_applies(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    assert health.check(None) == ["no successful backup yet"]
