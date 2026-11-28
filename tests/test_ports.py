"""Port suites: every adapter of a port must pass the same tests (hosted-design AC7).

Each fixture yields one adapter per registered implementation, so adding an adapter to
the registry adds it here. Plus the import lint: core/services never import adapters.
"""
import ast
import json
import os
import threading

import pytest

from conftest import entry, note, write
from jarvis import ports
from jarvis.adapters import fs, git_vault, memory, sqlite_index


# ------------------------------------------------------------------ fixtures

@pytest.fixture(params=["local_fs", "memory"])
def blobs(request, tmp_path):
    return fs.LocalBlobStore(str(tmp_path / "b")) if request.param == "local_fs" else memory.MemoryBlobStore()


@pytest.fixture(params=["local_fs", "memory"])
def derived(request, tmp_path):
    return fs.LocalDerivedStore(str(tmp_path / "d")) if request.param == "local_fs" else memory.MemoryDerivedStore()


@pytest.fixture(params=["json_files", "memory"])
def state(request, tmp_path):
    return fs.JsonStateStore(str(tmp_path / "s")) if request.param == "json_files" else memory.MemoryStateStore()


@pytest.fixture(params=["flock", "memory"])
def lock(request, tmp_path):
    return fs.FlockLock(str(tmp_path / "l")) if request.param == "flock" else memory.ThreadLock()


@pytest.fixture(params=["git_fs", "memory"])
def vaultstore(request, vault):
    if request.param == "git_fs":
        return git_vault.GitFsVault(vault)
    v = memory.MemoryVault()
    v.write("README.md", "seed\n")
    v.commit("import", "seed")
    return v


@pytest.fixture(params=["sqlite_vec", "memory"])
def index_with_vault(request, vault, tmp_path):
    """-> (index, vault store, derived store) wired the way ports.build wires them."""
    if request.param == "sqlite_vec":
        v = git_vault.GitFsVault(vault)
        d = fs.LocalDerivedStore(str(tmp_path / "derived"))
        ix = sqlite_index.SqliteVecIndex(str(tmp_path / "ix.db"), vault.vault, memory.HashEmbedder(1024), d.root)
    else:
        v, d = memory.MemoryVault(), memory.MemoryDerivedStore()
        ix = memory.MemoryIndex(v, d)
    return ix, v, d


# ------------------------------------------------------------------ BlobStore

def test_blobs_are_content_addressed(blobs, tmp_path):
    d = blobs.put_bytes(b"hello")
    assert blobs.get(d) == b"hello" and blobs.exists(d) and blobs.put_bytes(b"hello") == d
    p = tmp_path / "f.jsonl"
    p.write_bytes(b"world")
    assert blobs.get(blobs.put_file(str(p))) == b"world"
    assert blobs.get("0" * 64) is None and not blobs.exists("0" * 64)


def test_blobs_typed_index_runs_the_trust_code(blobs):
    data = ("\n".join(json.dumps(e) for e in [entry("u1", "from now on always use uv"),
                                               entry("a1", "assistant words", type="assistant")]) + "\n").encode()
    idx = blobs.typed_index(blobs.put_bytes(data))
    assert idx == {"u1": ("s1", "from now on always use uv")}
    assert blobs.typed_index("0" * 64) is None


# ------------------------------------------------------------------ DerivedStore

def test_derived_roundtrip(derived):
    derived.write("transcripts/s1/a.md", "x")
    derived.write("transcripts/s2/b.md", "y")
    assert derived.read("transcripts/s1/a.md") == "x" and derived.read("nope.md") is None
    assert derived.paths("transcripts/s1") == ["transcripts/s1/a.md"]
    derived.remove("transcripts/s1/a.md")
    assert derived.paths() == ["transcripts/s2/b.md"]


# ------------------------------------------------------------------ StateStore / Queue / Lock

def test_state_roundtrip_json_and_jsonl(state):
    assert state.load("miner.json", {}) == {}
    state.save("miner.json", {"s1": {"offset": 3}})
    state.save("queue.jsonl", [{"session": "a"}, {"session": "b"}])
    assert state.load("miner.json", {}) == {"s1": {"offset": 3}}
    assert state.load("queue.jsonl", []) == [{"session": "a"}, {"session": "b"}]
    got = state.load("miner.json", {})
    got["s1"]["offset"] = 99
    assert state.load("miner.json", {})["s1"]["offset"] == 3  # a load is a copy


def test_queue_put_replaces_by_session(state, lock):
    q = fs.StateQueue(state, lock)
    q.put({"session": "a", "size": 1})
    q.put({"session": "b", "size": 1})
    q.put({"session": "a", "size": 2})
    assert sorted((e["session"], e["size"]) for e in q.pending()) == [("a", 2), ("b", 1)]
    q.remove("a")
    assert [e["session"] for e in q.pending()] == ["b"]


def test_lock_excludes_concurrent_holders(lock):
    inside, overlap = [], []

    def work():
        with lock.hold("state"):
            inside.append(1)
            overlap.append(len(inside))
            threading.Event().wait(0.02)
            inside.pop()

    ts = [threading.Thread(target=work) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert max(overlap) == 1


# ------------------------------------------------------------------ VaultStore

def test_vault_commit_read_and_committed_ids(vaultstore):
    text = note("uv", "Kush uses uv.\n")
    vaultstore.write("Claude/home/uv.md", text)
    assert vaultstore.content_id(text) not in vaultstore.committed_ids()  # not through a commit yet
    made = vaultstore.commit("curator", "add uv")
    assert len(made) == 1 and vaultstore.read("Claude/home/uv.md") == text
    assert vaultstore.content_id(text) in vaultstore.committed_ids()
    assert "Claude/home/uv.md" in vaultstore.paths("Claude/")
    assert vaultstore.note_time("Claude/home/uv.md")
    assert vaultstore.log(1)[0]["id"] == made[0] and "Reason: add uv" in vaultstore.log(1)[0]["body"]
    assert vaultstore.commit("curator", "nothing to do") == []


def test_vault_revert_restores_the_previous_content(vaultstore):
    vaultstore.write("Claude/home/a.md", note("a", "one\n"))
    vaultstore.commit("curator", "one")
    vaultstore.write("Claude/home/a.md", note("a", "two\n"))
    bad = vaultstore.commit("curator", "two")[0]
    vaultstore.revert(bad, actor="kush", reason="undo two")
    assert "one" in vaultstore.read("Claude/home/a.md")
    assert vaultstore.content_id(vaultstore.read("Claude/home/a.md")) in vaultstore.committed_ids()


def test_vault_refuses_paths_outside_it(vaultstore):
    if isinstance(vaultstore, memory.MemoryVault):
        pytest.skip("no filesystem to escape")
    with pytest.raises(ValueError):
        vaultstore.write("../escape.md", "x")


# ------------------------------------------------------------------ Index

def test_index_finds_notes_and_hides_superseded_and_other_projects(index_with_vault):
    ix, v, d = index_with_vault
    v.write("Claude/home/uv.md", note("prefers-uv", "Kush manages python environments with uv.\n"))
    v.write("Claude/home/old.md", note("old-pip", "Kush manages python environments with pip.\n",
                                       "superseded_by: prefers-uv\n"))
    v.write("Claude/home/acme.md", note("acme-env", "python environments in acme use poetry.\n",
                                           "scope: acme\n"))
    v.commit("curator", "seed notes")
    d.write("transcripts/claude-s1/x.md", "# Session\n\n## Kush\nthe deploy script for python environments\n")
    assert ix.update()["indexed"] >= 3
    paths = [h["path"] for h in ix.search("python environments", k=10)]
    assert "Claude/home/uv.md" in paths and "Claude/home/old.md" not in paths
    assert "Claude/home/acme.md" not in paths  # another project's note stays out
    assert "Claude/home/acme.md" in [h["path"] for h in ix.search("python environments poetry", k=10, scope="acme")]
    assert "transcripts/claude-s1/x.md" in [h["path"] for h in ix.search("deploy script", k=10, kinds=None)]
    assert "Claude/home/uv.md" not in [h["path"] for h in ix.search("python environments", k=10,
                                                                     exclude=("prefers-uv",))]


def test_index_update_is_incremental_and_rebuild_is_complete(index_with_vault):
    ix, v, _ = index_with_vault
    v.write("Claude/home/uv.md", note("prefers-uv", "uv for python.\n"))
    ix.update()
    assert ix.update()["indexed"] == 0
    v.delete("Claude/home/uv.md")
    assert ix.update()["removed"] == 1
    assert "Claude/home/uv.md" not in [h["path"] for h in ix.search("python")]
    v.write("Claude/home/b.md", note("b", "rebuild check words\n"))
    ix.rebuild()
    assert ix.search("rebuild check words")[0]["path"] == "Claude/home/b.md"


# ------------------------------------------------------------------ registry + lint

def test_build_picks_adapters_from_config(vault):
    p = ports.build(vault, conf={k: {"adapter": "memory"} for k in ("lock", "state", "blobs", "derived", "vault", "index")}
                    | {"embedder": {"adapter": "hash"}}, llm=object())
    assert isinstance(p.index, memory.MemoryIndex) and isinstance(p.vault, memory.MemoryVault)
    real = ports.build(vault, conf={"embedder": {"adapter": "hash", "dim": 1024}}, llm=object())
    assert isinstance(real.index, sqlite_index.SqliteVecIndex) and isinstance(real.vault, git_vault.GitFsVault)
    with pytest.raises(ValueError, match="unknown index adapter"):
        ports.build(vault, conf={"index": {"adapter": "nope"}}, llm=object())


def test_core_and_services_never_import_adapters():
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "jarvis")
    bad = []
    for pkg in ("core", "services"):
        for dirpath, _d, files in os.walk(os.path.join(root, pkg)):
            for f in files:
                if f.endswith(".py"):
                    tree = ast.parse(open(os.path.join(dirpath, f)).read())
                    for n in ast.walk(tree):
                        mod = (n.module or "") if isinstance(n, ast.ImportFrom) else ""
                        names = [a.name for a in n.names] if isinstance(n, (ast.Import, ast.ImportFrom)) else []
                        if "adapters" in mod or any("adapters" in x for x in names):
                            bad.append(f"{pkg}/{f}")
    assert not bad, f"core/services import adapters: {bad}"


# ------------------------------------------------------------------ TokenStore

def test_tokens_are_hashed_per_device_and_revocable(state, lock):
    t = fs.HashedFileTokens(state, lock)
    a, b = t.add("laptop"), t.add("macbook")
    assert t.device_for(a) == "laptop" and t.device_for(b) == "macbook" and t.device_for("nope") is None
    assert a not in json.dumps(state.load("tokens.json", {}))  # never stored in the clear
    assert t.revoke("laptop") and t.device_for(a) is None and t.device_for(b) == "macbook"
    a2 = t.add("laptop")  # re-issue after revoke: a new token works, the old one stays dead
    assert t.device_for(a2) == "laptop" and t.device_for(a) is None
    assert [d["device"] for d in t.devices()] == ["laptop", "macbook"]
    with pytest.raises(ValueError):
        t.add("bad device/../x")
