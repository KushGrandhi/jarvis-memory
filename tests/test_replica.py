"""Step 8b: a replica (its own process, synced from the hub + a server snapshot) answers the
same as the server for the same vault commit (AC9). Allowed difference: health lines."""
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request

import pytest

from conftest import entry, note, write

fastapi = pytest.importorskip("fastapi")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _no_health(text):
    return "".join(line for line in text.splitlines(True) if not line.startswith("⚠ Jarvis health"))


@pytest.fixture
def world(vault, tmp_path, monkeypatch):
    import uvicorn
    from jarvis import api, blobs, committer, daemon, hub, index, remote
    monkeypatch.setattr(index, "embed", lambda *a, **k: (_ for _ in ()).throw(OSError("no embedder in this test")))
    sock = f"/tmp/jr-{os.getpid()}.sock"
    monkeypatch.setenv("JARVIS_SOCKET", sock)
    # the server's memory: a verified rule, a fact, a project note with a device path, one raw exchange
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps(entry("u1", "from now on always use uv for python envs", session="s1")) + "\n")
    digest = blobs.put(vault.blobs, str(t))
    write(os.path.join(vault.vault, "Claude", "home", "uv.md"),
          note("prefers-uv", "Use uv for python envs.\n", f"rule: true\nsources:\n  - sha256:{digest}#u1\n"))
    write(os.path.join(vault.vault, "Claude", "home", "deploy.md"),
          note("deploy-days", "Kush deploys only on tuesdays and thursdays.\n"))
    write(os.path.join(vault.vault, "Claude", "projects", "rea.md"),
          note("rea", "Project rea.\n", "paths:\n  - laptop:/home/k/code/rea\n"))
    committer.commit(vault, actor="curator", reason="seed memory")
    derived = os.path.join(os.environ["JARVIS_HOME"], "derived", "transcripts", "claude-0000aaaa")
    write(os.path.join(derived, "2026-06-01-claude-0000aaaa-001.md"),
          "# Session\n\n## Kush 2026-06-01\nthe deploy freeze for thursdays tuesdays release\n")
    state, stop, single = daemon.start(vault)
    threading.Thread(target=daemon.serve_socket, args=(state,), daemon=True).start()
    with state.index_lock:  # the watcher indexes too; settle the model id first so it doesn't reset
        index.ensure_model(state.db)
        index.index(state.db, vault.vault, use_vectors=False)
    hub_path = str(tmp_path / "hub.git")
    for _ in range(50):
        if os.path.exists(sock):
            break
        time.sleep(0.05)
    hub.init(hub_path, sock)
    monkeypatch.setattr(remote, "url", lambda: hub_path)
    remote.push(vault)  # the server's vault -> the hub (through the guard: the rule verifies)
    srv = uvicorn.Server(uvicorn.Config(api.create_app(state, token="machine"), host="127.0.0.1", port=0,
                                        log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    port = srv.servers[0].sockets[0].getsockname()[1]
    # the replica: its own home, vault and process
    rhome, rvault = tmp_path / "rhome", tmp_path / "rvault"
    rhome.mkdir()
    (rhome / "machine-token").write_text("machine")
    (rhome / "api-token").write_text("rtok")
    (rhome / "config.json").write_text(json.dumps({"vault": str(rvault), "prompt_hints": True, "replica": {
        "hub": hub_path, "server": f"http://127.0.0.1:{port}", "token_file": str(rhome / "machine-token")}}))
    rport = port + 1
    env = dict(os.environ, JARVIS_HOME=str(rhome), JARVIS_SOCKET=f"/tmp/jrr-{os.getpid()}.sock",
               JARVIS_OLLAMA="http://127.0.0.1:9")
    env.pop("JARVIS_VAULT", None)
    log = open(tmp_path / "replica.log", "w")
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "bin", "jarvis"), "serve-http", "--mode", "replica",
                             "--port", str(rport)], env=env, stdout=log, stderr=log)
    base = f"http://127.0.0.1:{rport}"

    def ask(path, body=None, token="rtok"):
        req = urllib.request.Request(base + path, json.dumps(body).encode() if body else None,
                                     {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=10).read())
    for _ in range(200):  # up, synced, and its watcher has indexed the pulled vault
        try:
            if ask("/v1/search?q=tuesdays%20thursdays%20deploy"):
                break
        except OSError:
            pass
        time.sleep(0.1)
    yield state, ask, base, (tmp_path / "replica.log")
    proc.terminate()
    proc.wait(10)
    srv.should_exit = True
    th.join(5)
    stop.set()
    single.close()


def test_replica_matches_the_server(world):
    from jarvis import daemon
    state, ask, base, log = world
    for req in ({"cwd": "/home/k/code/rea/src", "git_root": "/home/k/code/rea", "home": "/home/k", "device": "laptop"},
                {"cwd": "/tmp/elsewhere", "git_root": None, "home": "/home/k", "device": "laptop"}):
        server = daemon.handle(state, {"op": "session", **req})
        replica = ask("/v1/context", {"kind": "session", **req})["block"]
        assert _no_health(replica) == _no_health(server), log.read_text()[-2000:]
        assert "prefers-uv" in replica and 'Kush said: "from now on always use uv' in replica  # quote from the snapshot
    preq = {"cwd": "/tmp/x", "home": "/home/k", "device": "laptop", "hints": True,
            "prompt": "which days does kush deploy, tuesdays or thursdays?"}
    assert ask("/v1/context", {"kind": "prompt", **preq})["block"] == daemon.handle(state, {"op": "prompt", **preq})


def test_replica_is_read_only(world):
    state, ask, base, log = world
    req = urllib.request.Request(base + "/v1/capture", b"x", {"Authorization": "Bearer rtok", "X-Jarvis-Session": "s",
                                                               "X-Jarvis-Offset": "0", "X-Jarvis-Prefix-Sha256": "0"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=10)
    assert e.value.code == 503


def test_replica_refuses_newer_data(tmp_path):
    from jarvis import replica
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in (("snapshot.json", b'{"format_version": 99}'), ("typed_index.json", b"{}")):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
    with pytest.raises(replica.TooNew):
        replica.apply_snapshot(str(tmp_path), buf.getvalue(), 1)
