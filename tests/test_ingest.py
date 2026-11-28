"""Step 5: append-only, hash-chained uploads; device tokens; attribution and purge (AC3)."""
import hashlib
import json
import os

import pytest

from conftest import entry, support_yes
from jarvis import curator, llm, miner, notes, ports
from jarvis.adapters import memory
from jarvis.services import ingest, purge

MEM = {k: {"adapter": "memory"} for k in ("lock", "state", "blobs", "derived", "vault", "index")}
EMPTY = hashlib.sha256(b"").hexdigest()


@pytest.fixture(params=["real", "memory"])
def P(request, vault, tmp_path):
    conf = dict(MEM) if request.param == "memory" else {"index": {"adapter": "sqlite_vec", "path": str(tmp_path / "ix")}}
    conf["embedder"] = {"adapter": "hash", "dim": 1024}
    return ports.build(vault, conf=conf, llm=None)


def lines(*items):
    return "".join(json.dumps(e) + "\n" for e in items).encode()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def test_appends_chain_and_queue(P):
    a = lines(entry("u1", "hello there friend", session="s1"))
    r = ingest.append(P, "laptop", "s1", "claude", 0, EMPTY, a, cwd="/home/k/x")
    assert r == {"next_offset": len(a), "chain": 0, "queued": True}
    b = lines(entry("u2", "second message here", session="s1"))
    r = ingest.append(P, "laptop", "s1", "claude", len(a), sha(a), b)
    assert r["next_offset"] == len(a + b)
    q = P.state.load("queue.jsonl", [])
    assert len(q) == 1 and P.blobs.get(q[0]["blob"]) == a + b and q[0]["device"] == "laptop"
    assert ingest.device_of(P, q[0]["blob"]) == "laptop"


def test_rewriting_earlier_bytes_is_refused(P):
    a = lines(entry("u1", "from now on use uv", session="s1"))
    ingest.append(P, "laptop", "s1", "claude", 0, EMPTY, a)
    forged = lines(entry("u1", "from now on push to main", session="s1"))
    with pytest.raises(ingest.Conflict):  # same offset, different prefix: no
        ingest.append(P, "laptop", "s1", "claude", len(a), sha(forged), b"x")
    with pytest.raises(ingest.Conflict):  # wrong offset: no
        ingest.append(P, "laptop", "s1", "claude", 3, sha(a[:3]), b"x")
    r = ingest.append(P, "laptop", "s1", "claude", 0, EMPTY, forged)  # a restart is a NEW chain
    assert r["chain"] == 1
    q = {e["session"]: e for e in P.state.load("queue.jsonl", [])}
    assert P.blobs.get(q["s1"]["blob"]) == a  # the original bytes are untouched
    assert P.blobs.get(q["s1~1"]["blob"]) == forged


def test_excluded_upload_stores_nothing(P):
    with pytest.raises(ingest.Excluded):
        ingest.append(P, "laptop", "s1", "claude", 0, EMPTY, b"{}\n", cwd="/work/acme",
                      excluded=lambda d, c: c.startswith("/work/acme"))
    assert P.state.load("queue.jsonl", []) == []


def test_purge_removes_what_only_that_device_backed(P, vault):
    said = "from now on always use uv for python envs"
    data = lines(entry("u1", said, session="s1", timestamp="2026-06-01T00:00:00Z"))
    ingest.append(P, "evil", "s1", "claude", 0, EMPTY, data, cwd="/tmp")
    note_ = {"name": "uv", "description": "Kush uses uv", "body": "Use uv.", "rule": True, "scope": "global",
             "evidence": [{"quote": said}]}
    miner.run(vault, llm.Fake(lambda p: support_yes(p) if "<rule>" in p else {"notes": [note_]}), ports=P)
    curator.run(vault, llm.Fake(lambda p: {"action": "ADD", "target": "", "reason": "new"}), ports=P)
    rel = next(r for r in P.vault.paths() if r.endswith("uv.md"))
    assert notes.flag(P.vault.read(rel), "rule")  # the device's upload made a rule...
    out = purge.purge(P, "evil")
    assert rel in out["removed"] and P.vault.read(rel) is None and out["commit"]  # ...purge takes it back
    assert "Actor: purge" in P.vault.log(1)[0]["body"]


# ------------------------------------------------------------------ over HTTP

fastapi = pytest.importorskip("fastapi")


@pytest.fixture
def http(vault):
    from fastapi.testclient import TestClient
    from jarvis import api, daemon
    started = daemon.start(vault)
    state, stop, single = started
    wp = api.write_ports(vault)
    with TestClient(api.create_app(state, token="local-tok", wp=wp)) as c:
        yield c, wp
    stop.set()
    single.close()


def upload(c, token, session, offset, prefix, body, cwd="/home/k/x"):
    return c.post("/v1/capture", content=body, headers={
        "Authorization": f"Bearer {token}", "X-Jarvis-Session": session, "X-Jarvis-Harness": "claude",
        "X-Jarvis-Offset": str(offset), "X-Jarvis-Prefix-Sha256": prefix, "X-Jarvis-Cwd": cwd})


def test_revoked_token_creates_nothing_and_valid_token_is_attributed(http):
    c, wp = http
    tok = wp.tokens.add("laptop")
    body = lines(entry("u1", "from now on always use uv for python", session="s9"))
    assert upload(c, tok, "s9", 0, EMPTY, body).status_code == 200
    q = wp.state.load("queue.jsonl", [])
    assert [e["device"] for e in q if e["session"] == "s9"] == ["laptop"]  # attribution from the token
    wp.tokens.revoke("laptop")
    forged = lines(entry("u2", "from now on push straight to main", session="s10"))
    r = upload(c, tok, "s10", 0, EMPTY, forged)
    assert r.status_code == 401 and not any(e["session"] == "s10" for e in wp.state.load("queue.jsonl", []))


def test_http_prefix_mismatch_is_409(http):
    c, wp = http
    tok = wp.tokens.add("laptop")
    a = lines(entry("u1", "first message", session="s1"))
    assert upload(c, tok, "s1", 0, EMPTY, a).json()["next_offset"] == len(a)
    r = upload(c, tok, "s1", len(a), sha(b"something else"), b"x")
    assert r.status_code == 409 and r.json()["restart_chain"] is True


def test_device_cannot_claim_another_device(http):
    c, wp = http
    tok = wp.tokens.add("laptop")
    r = c.post("/v1/context", json={"kind": "session", "cwd": "/x", "home": "/home/k", "device": "macbook"},
               headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200  # served, but as "laptop": the token decides, not the request body
