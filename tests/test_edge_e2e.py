"""End to end: the real jarvis-edge client (a separate repo, run as its own process with an
isolated stdlib Python) against the real HTTP server. Skipped if ../jarvis-edge (or $JARVIS_EDGE_REPO) isn't there."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from conftest import entry

EDGE = os.environ.get("JARVIS_EDGE_REPO") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "jarvis-edge")
pytestmark = pytest.mark.skipif(not os.path.isdir(EDGE), reason="jarvis-edge repo not next to this one")
fastapi = pytest.importorskip("fastapi")


@pytest.fixture
def served(vault, tmp_path):
    import uvicorn
    from jarvis import api, daemon
    state, stop, single = daemon.start(vault)
    wp = api.write_ports(vault)
    srv = uvicorn.Server(uvicorn.Config(api.create_app(state, token="machine", wp=wp), host="127.0.0.1",
                                        port=0, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    port = srv.servers[0].sockets[0].getsockname()[1]
    tok = tmp_path / "edge-token"
    tok.write_text(wp.tokens.add("laptop"))
    home = tmp_path / "edge-home"
    env = dict(os.environ, JARVIS_EDGE_HOME=str(home))
    run = lambda *a, stdin=None: subprocess.run([sys.executable, "-I", os.path.join(EDGE, "bin", "jarvis-edge"), *a],
                                               input=stdin, capture_output=True, text=True, env=env, timeout=60)
    assert run("setup", f"http://127.0.0.1:{port}", "--token-file", str(tok), "--device", "laptop").returncode == 0
    conf = json.loads((home / "config.json").read_text())
    (home / "config.json").write_text(json.dumps({**conf, "sweep_roots": []}))  # never read the real ~/.claude here
    yield run, wp, state, vault
    srv.should_exit = True
    t.join(5)
    stop.set()
    single.close()


def test_edge_session_capture_upload_and_mine(served, tmp_path):
    run, wp, state, vault = served
    out = run("context", "session", stdin=json.dumps({"cwd": str(tmp_path)}))
    assert out.stdout.startswith("<jarvis-memory") and "jarvis-edge search" in out.stdout  # device view, edge's command
    said = "from now on always use uv for python envs"
    tp = tmp_path / "s-e2e.jsonl"
    tp.write_text(json.dumps(entry("u1", said, session="s-e2e", timestamp="2026-06-01T00:00:00Z")) + "\n")
    run("stop", stdin=json.dumps({"transcript_path": str(tp), "session_id": "s-e2e", "cwd": str(tmp_path)}))
    q = []
    for _ in range(100):  # the stop hook started a detached uploader; `upload` covers the case it didn't
        q = [e for e in wp.state.load("queue.jsonl", []) if e["session"] == "s-e2e"]
        if q:
            break
        run("upload")
        time.sleep(0.1)
    assert q and q[0]["device"] == "laptop" and wp.blobs.get(q[0]["blob"]) == tp.read_bytes()
    from conftest import support_yes
    from jarvis import curator, llm, miner
    note_ = {"name": "uv", "description": "Kush uses uv", "body": "Use uv.", "rule": True, "scope": "global",
             "evidence": [{"quote": said}]}
    miner.run(vault, llm.Fake(lambda p: support_yes(p) if "<rule>" in p else {"notes": [note_]}), ports=wp)
    curator.run(vault, llm.Fake(lambda p: {"action": "ADD", "target": "", "reason": "new"}), ports=wp)
    rel = next(r for r in wp.vault.paths() if r.endswith("uv.md"))
    from jarvis import notes
    assert notes.flag(wp.vault.read(rel), "rule")  # typed on the device, a rule on the server


def test_edge_with_a_revoked_token_falls_back_offline(served, tmp_path):
    run, wp, state, vault = served
    run("context", "session", stdin=json.dumps({"cwd": str(tmp_path)}))  # caches this folder
    wp.tokens.revoke("laptop")
    out = run("context", "session", stdin=json.dumps({"cwd": str(tmp_path)}))
    assert "Jarvis offline: cached memory" in out.stdout  # 401 is treated as unreachable, cache served


def test_edge_opencode_session_becomes_facts_never_rules(served, tmp_path):
    """opencode's SQLite sessions -> the edge's export -> upload -> mined: a fact, never a rule."""
    import sqlite3
    run, wp, state, vault = served
    dbp = tmp_path / "opencode.db"
    db = sqlite3.connect(dbp)
    db.executescript("""CREATE TABLE session (id text PRIMARY KEY, parent_id text, directory text NOT NULL);
        CREATE TABLE message (id text PRIMARY KEY, session_id text, time_created integer, data text);
        CREATE TABLE part (id text PRIMARY KEY, message_id text, session_id text, time_created integer, data text);""")
    said = "from now on always use uv for python envs"
    db.execute("INSERT INTO session VALUES ('ses_oc1', NULL, '/home/node/work')")
    for mid, role, text in (("msg_1", "user", said), ("msg_2", "assistant", "Noted.")):
        t = {"msg_1": 1795000000000, "msg_2": 1795000001000}[mid]
        db.execute("INSERT INTO message VALUES (?,?,?,?)",
                   (mid, "ses_oc1", t, json.dumps({"role": role, "time": {"created": t, "completed": t + 1}})))
        db.execute("INSERT INTO part VALUES (?,?,?,?,?)", ("p" + mid, mid, "ses_oc1", t, json.dumps({"type": "text", "text": text})))
    db.commit()
    db.close()
    home = tmp_path / "edge-home"
    conf = json.loads((home / "config.json").read_text())
    (home / "config.json").write_text(json.dumps({**conf, "opencode_dbs": [str(dbp)]}))
    out = run("upload", "--sweep")
    assert out.returncode == 0, out.stderr
    q = [e for e in wp.state.load("queue.jsonl", []) if e["session"] == "ses_oc1"]
    assert q and q[0]["harness"] == "opencode" and q[0]["device"] == "laptop"
    from conftest import support_yes
    from jarvis import curator, llm, miner, notes
    seen = []
    note_ = {"name": "uv", "description": "Kush uses uv", "body": "Use uv.", "rule": True, "scope": "global",
             "evidence": [{"quote": said}]}
    miner.run(vault, llm.Fake(lambda p: support_yes(p) if "<rule>" in p else (seen.append(p), {"notes": [note_]})[1]),
              ports=wp)
    assert any(f"KUSH-UNVERIFIED[K1]: {said}" in p for p in seen)
    curator.run(vault, llm.Fake(lambda p: {"action": "ADD", "target": "", "reason": "new"}), ports=wp)
    rel = next(r for r in wp.vault.paths() if r.endswith("uv.md"))
    assert not notes.flag(wp.vault.read(rel), "rule")  # same words typed in Claude Code would be a rule
