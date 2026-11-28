"""The HTTP edge API returns exactly what the unix socket returns, behind a token."""
import json
import os

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from conftest import note, write  # noqa: E402
from jarvis import api, daemon  # noqa: E402

TOKEN = "t0k"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(vault):
    write(os.path.join(vault.vault, "Claude", "home", "uv.md"),
          note("prefers-uv", "Kush uses uv for python envs, not pip.\n", "rule: true\n"))
    started = daemon.start(vault)
    assert started, "single-writer lock should be free in a test home"
    state, stop, single = started
    from jarvis import index
    with state.index_lock:  # the watcher thread indexes too: one writer at a time
        index.ensure_model(state.db)
        index.index(state.db, vault.vault, use_vectors=False)
    with TestClient(api.create_app(state, token=TOKEN)) as c:
        yield c, state
    stop.set()
    single.close()


def test_token_required_everywhere(client):
    c, _ = client
    assert c.get("/v1/status").status_code == 401
    assert c.post("/v1/context", json={"kind": "session"}).status_code == 401
    assert c.post("/mcp/", json={}).status_code == 401
    assert c.get("/v1/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/v1/status", headers=AUTH).json()["api_versions"] == ["1"]


def test_context_matches_the_socket_protocol(client):
    c, state = client
    want = daemon.handle(state, {"op": "session", "cwd": "/tmp"})
    got = c.post("/v1/context", json={"kind": "session", "cwd": "/tmp"}, headers=AUTH).json()["block"]
    assert got == want and got.startswith("<jarvis-memory")


def test_search_returns_hits(client):
    c, _ = client
    hits = c.get("/v1/search", params={"q": "uv python envs"}, headers=AUTH).json()
    assert hits and hits[0]["path"].endswith("uv.md")


def test_second_writer_is_refused(client):
    assert daemon.start() is None  # the HTTP front end holds the single-writer lock


def test_openapi_contract_is_generated(client):
    c, _ = client
    spec = c.get("/openapi.json").json()
    assert {"/v1/context", "/v1/search", "/v1/status"} <= set(spec["paths"])


def test_client_uses_the_server_then_falls_back_to_the_socket(vault, monkeypatch):
    """Hooks call the configured server over HTTP; if it is unreachable they use the socket."""
    import threading
    from jarvis import client
    home = os.environ["JARVIS_HOME"]
    calls = []
    monkeypatch.setattr(client, "_socket", lambda *a, **k: calls.append("socket") or "from socket")
    # no server configured: socket
    assert client.request("prompt", prompt="x") == "from socket"
    # server configured and up: HTTP
    started = daemon.start(vault)
    state, stop, single = started
    import uvicorn
    app = api.create_app(state, token=TOKEN)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8799, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    import time
    for _ in range(50):
        if srv.started:
            break
        time.sleep(0.1)
    open(os.path.join(home, "api-token"), "w").write(TOKEN)
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump({"vault": vault.vault, "server": {"url": "http://127.0.0.1:8799"}}, f)
    calls.clear()
    out = client.request("session", cwd="/tmp")
    assert out.startswith("<jarvis-memory") and calls == []
    # server down: falls back to the socket
    srv.should_exit = True
    t.join(5)
    stop.set()
    single.close()
    assert client.request("session", cwd="/tmp") == "from socket" and calls == ["socket"]


def test_admin_calls_need_the_machines_own_token(client):
    c, state = client
    from jarvis import api
    wp = api.write_ports(state.cfg)
    dev = wp.tokens.add("laptop")
    assert c.post("/v1/admin/reindex", headers={"Authorization": f"Bearer {dev}"}).status_code == 403
    r = c.post("/v1/admin/reindex", headers=AUTH)
    assert r.status_code == 200 and "indexed" in r.json()


def test_ledger_attributes_an_agents_vault_write(client):
    import hashlib
    from conftest import sh
    c, state = client
    rel = "Claude/home/agent-note.md"
    p = os.path.join(state.cfg.vault, rel)
    write(p, note("agent-note", "Written by Claude.\n"))
    sha = hashlib.sha256(open(p, "rb").read()).hexdigest()
    r = c.post("/v1/ledger", json={"rel": rel, "sha256": sha, "session_id": "sess-1", "tool": "Write"}, headers=AUTH)
    assert r.json() == {"recorded": True, "committed": True}
    msg = sh(state.cfg.vault, "git", "log", "-1", "--format=%B")
    assert "Actor: claude-code" in msg and "Session: sess-1" in msg
    assert c.post("/v1/ledger", json={"rel": "../etc/passwd", "sha256": "x"}, headers=AUTH).status_code == 400
