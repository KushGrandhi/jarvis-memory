"""Transcript capture: blob snapshots, the (session, offset) queue, the sweep (design §4.5)."""
import json
from conftest import support_yes
import os
import subprocess
import sys

from conftest import entry

from jarvis import blobs, capture, llm, miner, render, trust

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "stop.py")


def write_tx(path, entries, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        f.writelines(json.dumps(e) + "\n" for e in entries)
    return str(path)


def nothing(prompt):
    return {"notes": []}


def test_capture_snapshots_and_queues(vault, tmp_path):
    tp = write_tx(tmp_path / "p" / "s1.jsonl", [entry("u1", "hello there", cwd="/x")])
    e = capture.capture(vault, tp, "s1")
    assert e["session"] == "s1" and e["offset"] == 0 and e["harness"] == "claude" and e["cwd"] == "/x"
    assert blobs.get(vault.blobs, e["blob"]) == open(tp, "rb").read()
    assert capture.load("queue.jsonl", []) == [e]


def test_pending_session_keeps_one_current_blob(vault, tmp_path):
    tp = write_tx(tmp_path / "p" / "s1.jsonl", [entry("u1", "first")])
    assert capture.capture(vault, tp, "s1")
    write_tx(tp, [entry("u2", "second")], mode="a")
    assert capture.capture(vault, tp, "s1")  # grew while waiting: snapshot refreshed
    assert len(os.listdir(vault.blobs)) == 1  # the superseded copy was never used: dropped
    assert len(capture.load("queue.jsonl", [])) == 1
    seen = []
    miner.run(vault, llm.Fake(lambda p: seen.append(p) or {"notes": []}))
    assert "second" in seen[0]  # the miner re-snapshots the live file


def test_mining_is_incremental_by_offset(vault, tmp_path):
    tp = write_tx(tmp_path / "p" / "s1.jsonl", [entry("u1", "old words alpha")])
    capture.capture(vault, tp, "s1")
    miner.run(vault, llm.Fake(nothing))
    first = capture.mined_offset("s1")
    assert first == os.path.getsize(tp)
    assert capture.capture(vault, tp, "s1") is None  # nothing new
    write_tx(tp, [entry("u2", "new words beta")], mode="a")
    e = capture.capture(vault, tp, "s1")
    assert e["offset"] == first
    seen = []
    miner.run(vault, llm.Fake(lambda p: seen.append(p) or {"notes": []}))
    assert "beta" in seen[0] and "alpha" not in seen[0]
    assert capture.mined_offset("s1") == os.path.getsize(tp)


def test_failed_model_call_keeps_the_entry(vault, tmp_path):
    tp = write_tx(tmp_path / "p" / "s1.jsonl", [entry("u1", "something durable")])
    capture.capture(vault, tp, "s1")

    def boom(prompt):
        raise llm.LLMError("timeout")
    out = miner.run(vault, llm.Fake(boom))
    assert out["errors"] and capture.mined_offset("s1") == 0
    assert len(capture.load("queue.jsonl", [])) == 1


def test_own_claude_p_runs_are_skipped(vault, tmp_path):
    tp = write_tx(tmp_path / "p" / "s9.jsonl", [entry("u1", "extract notes", entrypoint="sdk-cli")])
    assert capture.capture(vault, tp, "s9") is None
    assert capture.load("queue.jsonl", []) == []


def test_sweep_finds_unqueued_and_grown_transcripts(vault, tmp_path):
    cc, cx = tmp_path / "cc", tmp_path / "cx"
    a = write_tx(cc / "proj" / "a.jsonl", [entry("u1", "hi", session="a")])
    write_tx(cc / "proj" / "a" / "subagents" / "agent-1.jsonl", [entry("x", "sub", session="a")])
    codex = write_tx(cx / "2026" / "01" / "rollout-1.jsonl", [
        {"type": "session_meta", "payload": {"id": "cx1", "cwd": "/w", "source": "cli"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "remember I use uv"}}])
    write_tx(cx / "2026" / "01" / "rollout-2.jsonl", [
        {"type": "session_meta", "payload": {"id": "cx2", "source": "exec"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "automation"}}])
    roots = ((str(cc), "claude"), (str(cx), "codex"))
    assert capture.sweep(vault, roots=roots, min_age=3600) == []  # all files are fresh
    got = capture.sweep(vault, roots=roots, min_age=0)
    assert sorted(e["session"] for e in got) == ["a", "cx1"]
    assert next(e for e in got if e["session"] == "cx1")["path"] == os.path.realpath(codex)
    miner.run(vault, llm.Fake(nothing))
    assert capture.sweep(vault, roots=roots, min_age=0) == []  # nothing grew
    write_tx(a, [entry("u2", "more", session="a")], mode="a")
    assert [e["session"] for e in capture.sweep(vault, roots=roots, min_age=0)] == ["a"]


def test_codex_entries_use_line_numbers_and_strip_ide_preamble():
    lines = [json.dumps(x) for x in [
        {"type": "session_meta", "payload": {"id": "cx1", "source": "vscode"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": []}},
        {"type": "event_msg", "timestamp": "2026-01-01T00:00:00Z",
         "payload": {"type": "user_message", "message": "# Context from my IDE setup\nfiles...\n## My request for Codex:\nalways use uv"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "# Context from my IDE setup\nno marker"}}]]
    got = list(render.codex_entries(lines))
    assert got[0] == (trust.TYPED, "L3", "cx1", "always use uv", "2026-01-01T00:00:00Z")
    assert got[1][0] == trust.DROP
    r = render.render(("\n".join(lines) + "\n").encode(), "codex")
    assert r["kush"]["K1"]["entry"] == "L3"


def test_line_ids_ignore_unicode_line_separators():
    data = (json.dumps({"type": "session_meta", "payload": {"id": "c"}}, ensure_ascii=False) + "\n"
            + json.dumps({"type": "x", "t": "a b\x85c"}, ensure_ascii=False) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "hi there"}}) + "\n")
    assert render.render(data.encode(), "codex")["kush"]["K1"]["entry"] == "L3"


def test_stop_hook_queues_and_never_fails(vault, tmp_path):
    tp = write_tx(tmp_path / "p" / "s1.jsonl", [entry("u1", "hello")])
    env = dict(os.environ)
    r = subprocess.run([sys.executable, HOOK], input=json.dumps({"session_id": "s1", "transcript_path": tp}),
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0 and capture.load("queue.jsonl", [])[0]["session"] == "s1"
    r = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True, env=env)
    assert r.returncode == 0 and os.path.exists(capture.path("hook-errors.log"))



def test_excluded_folder_is_not_captured(vault, tmp_path):
    from jarvis import config
    tp = str(tmp_path / "t.jsonl")
    write_tx(tp, [entry("u1", "hello there", cwd="/Users/x/Acme/core")])
    os.makedirs(config.home(), exist_ok=True)
    with open(os.path.join(config.home(), "config.json"), "w") as f:
        json.dump({"vault": vault.vault, "exclude_cwds": ["/Users/x/acme"]}, f)
    assert capture.capture(vault, tp) is None
    assert not os.path.isdir(vault.blobs) or not os.listdir(vault.blobs)


def test_session_that_moves_into_excluded_folder_is_not_captured(vault, tmp_path):
    from jarvis import config
    tp = str(tmp_path / "t.jsonl")
    write_tx(tp, [entry("u1", "hello there", cwd="/Users/x"),
                  {"type": "assistant", "uuid": "a1", "sessionId": "s1", "cwd": "/Users/x",
                   "message": {"role": "assistant", "content": [
                       {"type": "tool_use", "name": "Read", "input": {"file_path": "/Users/x/Acme/core/app.py"}}]}},
                  entry("u2", "thanks", cwd="/Users/x")])
    os.makedirs(config.home(), exist_ok=True)
    with open(os.path.join(config.home(), "config.json"), "w") as f:
        json.dump({"vault": vault.vault, "exclude_cwds": ["/Users/x/acme"]}, f)
    assert capture.capture(vault, tp, cwd="/Users/x") is None
    write_tx(tp, [entry("u1", "hello", cwd="/Users/x"), entry("u2", "go on", cwd="/Users/x/Acme/core"),
                  entry("u3", "back", cwd="/Users/x")])
    assert capture.excluded_session(tp, "/Users/x")
    write_tx(tp, [entry("u1", "the acme folder at /Users/x/Acme is off limits", cwd="/Users/x")])
    assert not capture.excluded_session(tp, "/Users/x")  # a path in prose is not work there


def test_codex_tool_workdir_in_excluded_folder(vault, tmp_path):
    from jarvis import config
    tp = str(tmp_path / "rollout.jsonl")
    write_tx(tp, [{"type": "session_meta", "payload": {"id": "c1", "cwd": "/Users/x"}},
                  {"type": "response_item", "payload": {"type": "function_call", "name": "shell",
                   "arguments": json.dumps({"command": ["ls"], "workdir": "/Users/x/Acme/core"})}}])
    os.makedirs(config.home(), exist_ok=True)
    with open(os.path.join(config.home(), "config.json"), "w") as f:
        json.dump({"vault": vault.vault, "exclude_cwds": ["/Users/x/acme"]}, f)
    assert capture.excluded_session(tp)


def test_codex_apply_patch_into_excluded_folder(vault, tmp_path):
    from jarvis import config
    tp = str(tmp_path / "rollout.jsonl")
    write_tx(tp, [{"type": "session_meta", "payload": {"id": "c1", "cwd": "/Users/x"}},
                  {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch",
                   "input": "*** Begin Patch\n*** Update File: /Users/x/Acme/core/a.py\n@@\n-a\n+b\n*** End Patch"}}])
    os.makedirs(config.home(), exist_ok=True)
    with open(os.path.join(config.home(), "config.json"), "w") as f:
        json.dump({"vault": vault.vault, "exclude_cwds": ["/Users/x/acme"]}, f)
    assert capture.excluded_session(tp)


def test_queued_session_that_grows_is_resnapshotted(vault, tmp_path):
    tp = str(tmp_path / "t.jsonl")
    write_tx(tp, [entry("u1", "first message here")])
    e1 = capture.capture(vault, tp)
    write_tx(tp, [entry("u2", "second message here")], mode="a")
    e2 = capture.capture(vault, tp)
    assert e2 and e2["blob"] != e1["blob"] and e2["ts"] == e1["ts"]
    assert [x["blob"] for x in capture.load("queue.jsonl", [])] == [e2["blob"]]
    assert not os.path.exists(os.path.join(vault.blobs, e1["blob"]))  # unreferenced: dropped
    assert capture.capture(vault, tp) is None  # unchanged: nothing to do


def test_superseded_snapshot_cited_by_a_note_is_kept(vault, tmp_path):  # incl. only in history
    tp = str(tmp_path / "t.jsonl")
    write_tx(tp, [entry("u1", "first message here")])
    e1 = capture.capture(vault, tp)
    with open(os.path.join(vault.vault, "n.md"), "w") as f:
        f.write(f"---\nname: n\nsources:\n  - sha256:{e1['blob']}#u1\n---\nx\n")
    from conftest import sh
    sh(vault.vault, "git", "add", "n.md")
    sh(vault.vault, "git", "commit", "-qm", "cite")
    os.remove(os.path.join(vault.vault, "n.md"))  # reverted later: cited only in history
    write_tx(tp, [entry("u2", "second message here")], mode="a")
    capture.capture(vault, tp)
    assert os.path.exists(os.path.join(vault.blobs, e1["blob"]))
    assert capture.load("gc.json", []) == []  # cited in history forever: no longer a candidate


def test_capture_during_mining_keeps_the_blob_being_mined(vault, tmp_path):
    tp = write_tx(tmp_path / "p" / "s1.jsonl", [entry("u1", "I always want tabs not spaces in this repo please")])
    capture.capture(vault, tp, "s1")

    def model(prompt):  # the Stop hook fires while the model call is in flight
        if "<rule>" in prompt:  # the rule support check
            return support_yes(prompt)
        write_tx(tp, [entry("u2", "next turn text here")], mode="a")
        capture.capture(vault, tp, "s1")
        return {"notes": [{"name": "tabs", "description": "tabs", "body": "use tabs", "rule": True,
                           "evidence": [{"id": "K1", "quote": "I always want tabs not spaces in this repo please"}]}]}
    miner.run(vault, llm.Fake(model))
    st = capture.load("miner.json", {})["s1"]
    staged = capture.load("staged.jsonl", [])
    assert os.path.exists(os.path.join(vault.blobs, st["blob"]))
    assert all(os.path.exists(os.path.join(vault.blobs, c["evidence"][0]["ref"][7:71])) for c in staged)
    assert [c["rule"] for c in staged] == [True]  # still verifiable, not demoted
    assert capture.load("mining.json", {}) == {}
    q = capture.load("queue.jsonl", [])
    assert len(q) == 1 and os.path.exists(os.path.join(vault.blobs, q[0]["blob"]))  # newer turn waits
