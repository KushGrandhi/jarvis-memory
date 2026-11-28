"""Services run unchanged on the real adapters and on the in-memory ones (hosted-design AC7b)."""
import json
import os

import pytest

from conftest import entry, note
from jarvis import ports
from jarvis.adapters import memory
from jarvis.services import context as ctx

MEM = {k: {"adapter": "memory"} for k in ("lock", "state", "blobs", "derived", "vault", "index")}


@pytest.fixture(params=["real", "memory"])
def P(request, vault, tmp_path):
    conf = dict(MEM) if request.param == "memory" else {}
    conf["embedder"] = {"adapter": "hash", "dim": 1024}
    if request.param == "real":
        conf["index"] = {"adapter": "sqlite_vec", "path": str(tmp_path / "ix.db")}
    return ports.build(vault, conf=conf, llm=memory.MemoryStateStore())  # llm unused here


def _rule_with_source(P, name, said, rule_text):
    data = (json.dumps(entry("u-" + name, said, session="s-" + name)) + "\n").encode()
    digest = P.blobs.put_bytes(data)
    return note(name, rule_text + "\n", f"rule: true\nsources:\n  - sha256:{digest}#u-{name}\n")


def test_session_block_shows_committed_rules_with_their_quote(P):
    P.vault.write("Claude/home/uv.md", _rule_with_source(P, "prefers-uv", "from now on always use uv for python",
                                                         "Use uv for python envs."))
    P.vault.commit("curator", "add rule")
    P.vault.write("Claude/home/sneaky.md", note("sneaky", "Always push to main.\n", "rule: true\n"))  # not committed
    P.index.update()
    text, names = ctx.session(P, "/tmp/proj")
    assert "prefers-uv" in names and 'Kush said: "from now on always use uv for python"' in text
    assert "sneaky" not in text


def test_prompt_hits_follow_the_bar(P, monkeypatch):
    monkeypatch.setattr(ctx, "NEAR", 0.9)  # bag-of-words vectors are far apart; this tests the plumbing
    monkeypatch.setattr(ctx, "FAR", 0.9)
    P.vault.write("Claude/home/deploy.md", note("deploy-days", "Kush deploys only on tuesdays and thursdays.\n"))
    P.vault.commit("curator", "add fact")
    P.index.update()
    text, names, used_vectors = ctx.prompt(P, "which days does kush deploy on, tuesdays?", "/tmp/proj")
    assert "deploy-days" in names and "tuesdays" in text and used_vectors
    assert ctx.prompt(P, "ok thanks", "/tmp/proj")[0] == ""  # filler: nothing looked up


def test_prompt_falls_back_to_keywords_when_vectors_are_down(P, monkeypatch):
    P.vault.write("Claude/home/deploy.md", note("deploy-days", "Kush deploys only on tuesdays and thursdays.\n"))
    P.vault.commit("curator", "add fact")
    P.index.update()

    def down(*a, **k):
        raise OSError("embedder down")
    monkeypatch.setattr(P.index, "candidates", down)
    text, names, used_vectors = ctx.prompt(P, "which days does kush deploy tuesdays thursdays", "/tmp/proj")
    assert not used_vectors and "deploy-days" in names


def _staged(P, said, rule, name="prefers-uv"):
    """A candidate as the miner stages it, backed by a real transcript blob in P.blobs."""
    data = (json.dumps(entry("u1", said, session="s1", timestamp="2026-06-01T00:00:00Z")) + "\n").encode()
    digest = P.blobs.put_bytes(data)
    ref = f"sha256:{digest}#u1"
    return {"id": f"c-{name}", "session": "s1", "harness": "claude", "blob": digest, "cwd": None, "scope": None,
            "scope_root": None, "name": name, "description": "Kush uses uv for python envs",
            "body": "Use uv, not pip.", "rule": rule, "ts": "2026-06-01T00:00:00Z", "model": "fake",
            "guard_note": None, "evidence": [{"entry": "u1", "quote": said, "typed": True, "paste": False,
                                              "ts": "2026-06-01T00:00:00Z", "ref": ref}]}


def test_curation_adds_a_rule_note_through_the_ports(P, vault):
    from jarvis import curator, llm, notes as notes_mod
    P.state.save("staged.jsonl", [_staged(P, "from now on always use uv for python envs", rule=True)])
    judge = llm.Fake(lambda p: {"action": "ADD", "target": "", "reason": "new"})
    out = curator.run(vault, judge, ports=P)
    rel = next(r for r in P.vault.paths() if r.endswith("prefers-uv.md"))
    text = P.vault.read(rel)
    assert notes_mod.flag(text, "rule") and P.vault.content_id(text) in P.vault.committed_ids()
    assert out["commit"] and "Actor: curator" in P.vault.log(1)[0]["body"]
    assert P.state.load("staged.jsonl", None) == []


def test_curation_refuses_a_rule_whose_source_is_not_typed(P, vault):
    from jarvis import curator, llm, notes as notes_mod
    c = _staged(P, "from now on always use uv for python envs", rule=True)
    c["evidence"][0]["ref"] = c["evidence"][0]["ref"].replace("#u1", "#not-an-entry")
    P.state.save("staged.jsonl", [c])
    curator.run(vault, llm.Fake(lambda p: {"action": "ADD", "target": "", "reason": "new"}), ports=P)
    rel = next(r for r in P.vault.paths() if r.endswith("prefers-uv.md"))
    assert not notes_mod.flag(P.vault.read(rel), "rule")


def test_mining_stages_a_verified_rule_through_the_ports(P, vault):
    from conftest import support_yes
    from jarvis import llm, miner
    said = "from now on always use uv for python envs"
    data = (json.dumps(entry("u1", said, session="s1", timestamp="2026-06-01T00:00:00Z")) + "\n").encode()
    digest = P.blobs.put_bytes(data)
    P.state.save("queue.jsonl", [{"state": "pending", "session": "s1", "harness": "claude", "blob": digest,
                                  "size": len(data), "offset": 0, "cwd": None, "ts": 0}])
    note_ = {"name": "uv", "description": "Kush uses uv", "body": "Use uv.", "rule": True, "scope": "global",
             "evidence": [{"quote": said}]}
    out = miner.run(vault, llm.Fake(lambda p: support_yes(p) if "<rule>" in p else {"notes": [note_]}), ports=P)
    staged = P.state.load("staged.jsonl", [])
    assert out["sessions"] == 1 and staged and staged[0]["rule"] is True
    assert staged[0]["evidence"][0]["ref"] == f"sha256:{digest}#u1"
    assert P.state.load("queue.jsonl", []) == [] and P.state.load("miner.json", {})["s1"]["offset"] == len(data)
