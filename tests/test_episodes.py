"""Episodes: raw exchanges + one episode note per session, and episodic retrieval."""
import json
import os

import pytest
from conftest import entry, sh

from jarvis import context, episodes, index, llm
from test_context import fake_embed


def transcript(path, session, cwd, turns):
    rows = []
    for i, (who, text) in enumerate(turns):
        ts = f"2026-01-30T10:{i:02d}:00Z"
        if who == "kush":
            rows.append(entry(f"{session}-k{i}", text, session=session, cwd=cwd, timestamp=ts))
        else:
            rows.append({"type": "assistant", "uuid": f"{session}-a{i}", "sessionId": session, "timestamp": ts,
                         "cwd": cwd, "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("\n".join(json.dumps(r) for r in rows) + "\n")


NOTE = """# Port 5000 blocked by AirPlay
- date: 2026-01-30
- project folder: {cwd}
## Goal
Get curl to the Flask backend working.
## What happened
curl hit AirPlay on ::1.
## Decisions and preferences
- Kush kept AirPlay on.
## Outcome
curl -4 to 127.0.0.1:5000 worked.
## Key lines
- Kush: ok, now it works
"""


@pytest.fixture
def setup(vault, monkeypatch, tmp_path):
    monkeypatch.setattr(index, "embed", fake_embed)
    monkeypatch.setattr(index, "model_id", lambda timeout=2: "fake@0:1024")
    proj = tmp_path / "Acme" / "core"
    proj.mkdir(parents=True)
    src = tmp_path / "claude" / "s1.jsonl"
    transcript(str(src), "aaaaaaaa-1111", str(proj), [
        ("kush", "curl to my flask retry endpoint returns 403 forbidden"),
        ("assistant", "localhost resolves to ::1 first, where AirPlay Receiver listens on port 5000"),
        ("kush", "keep airplay on, fix it another way"),
        ("assistant", "use curl -4 http://127.0.0.1:5000 so it hits Flask on IPv4"),
        ("kush", "ok, now it works"),
        ("assistant", "great")])
    monkeypatch.setattr(episodes, "SOURCES", ((str(tmp_path / "claude" / "*.jsonl"), "claude"),))
    os.makedirs(os.path.join(vault.vault, "Claude", "projects"))
    with open(os.path.join(vault.vault, "Claude", "projects", "acme-core.md"), "w") as f:
        f.write(f"---\nname: acme-core\ndescription: Acme\npaths:\n  - {proj}\n---\n\nProject note.\n")
    calls = []
    backend = llm.Fake(lambda prompt: calls.append(prompt) or NOTE.format(cwd=proj))
    return vault, backend, calls, str(proj), str(src)


def test_exchanges_and_episode_note(setup):
    vault, backend, calls, proj, src = setup
    counts = episodes.run(vault, backend, now=os.path.getmtime(src) + 10, idle=0)
    assert counts["summarised"] == 1 and len(calls) == 1
    files = sorted(os.listdir(os.path.join(episodes.derived_dir(), "claude-aaaaaaaa")))
    assert len(files) == 3  # three exchanges, each starting with something Kush typed
    note = open(os.path.join(vault.vault, "Claude", "sessions", "2026-01-30-claude-aaaaaaaa-p1.md")).read()
    assert "AirPlay" in note and "Project: [[acme-core]]" in note
    assert "episodes: Claude/sessions" in sh(vault.vault, "git", "log", "-1", "--format=%s")
    # unchanged transcript: nothing re-summarised
    assert episodes.run(vault, backend, now=os.path.getmtime(src) + 10, idle=0)["summarised"] == 0


def test_live_session_waits_until_idle(setup):
    vault, backend, calls, proj, src = setup
    counts = episodes.run(vault, backend, now=os.path.getmtime(src) + 10, idle=600)
    assert counts["summarised"] == 0 and counts["exchanges"] == 1 and not calls


def _indexed(vault, backend, src, tmp_path):
    episodes.run(vault, backend, now=os.path.getmtime(src) + 10, idle=0)
    db = index.connect(str(tmp_path / "home" / "index.db"))
    index.ensure_model(db)
    index.index(db, vault.vault)
    return db


PROMPT = "start the backend and hit the retry endpoint"


def test_this_projects_session_is_injected_capped(setup, tmp_path, monkeypatch):
    vault, backend, calls, proj, src = setup
    monkeypatch.setattr(context, "NEAR", 1.0)  # bag-of-words test vectors are far apart
    db = _indexed(vault, backend, src, tmp_path)
    text, names, used = context.prompt_block(db, vault.vault, PROMPT, proj)
    assert used and "claude-aaaaaaaa" in text and "curl -4" in text
    assert 0 < len(names) <= context.MAX_UNITS and all(n in text for n in names)  # only what was shown


def test_other_projects_session_needs_shared_words_else_a_pointer(setup, tmp_path, monkeypatch):
    vault, backend, calls, proj, src = setup
    monkeypatch.setattr(context, "NEAR", 1.0)
    monkeypatch.setattr(context, "FAR", 1.0)
    db = _indexed(vault, backend, src, tmp_path)
    other = str(tmp_path / "elsewhere")
    notes_ = {n for n, p in db.execute("SELECT name, path FROM notes")  # plain notes pass at any distance
              if not p.startswith(index.EPISODE_DIRS + (index.TRANSCRIPTS,))}  # here; leave only the session
    shared = "my flask retry endpoint returns 403 forbidden again"  # flask, retry, endpoint, returns, forbidden
    full, _, _ = context.prompt_block(db, vault.vault, shared, other, exclude=notes_)
    assert "claude-aaaaaaaa" in full and "not loaded" not in full
    monkeypatch.setattr(context, "FAR_SHARED_WORDS", 99)
    ptr, names, _ = context.prompt_block(db, vault.vault, shared, other, exclude=notes_)
    assert "Possibly related past session (not loaded)" in ptr and "curl -4" not in ptr
    assert len(names) == 1 and len(ptr) < 700


def test_home_or_parent_folder_is_not_a_project(tmp_path):
    home = os.path.expanduser("~")
    assert not context._in_project(os.path.join(home, "Documents/projects/x"), home)
    assert not context._in_project("/a/b", "/a/b/c")      # a parent of cwd
    assert context._in_project("/a/b/c", "/a/b") and context._in_project("/a/b", "/a/b")


def test_unrelated_prompt_injects_nothing_at_the_real_threshold(setup, tmp_path, monkeypatch):
    """A real negative: default thresholds, a non-empty index with episodes, deterministic
    vectors. The same index does inject for a related prompt once the bag-of-words vectors are
    allowed to match, so the empty answer comes from the bar, not from an empty index."""
    vault, backend, calls, proj, src = setup
    db = _indexed(vault, backend, src, tmp_path)
    assert (context.NEAR, context.FAR) == (0.42, 0.40)
    assert context.prompt_block(db, vault.vault, "which gpu did Kush buy for his pc", "/tmp")[0] == ""
    monkeypatch.setattr(context, "NEAR", 1.0)
    assert "curl -4" in context.prompt_block(db, vault.vault, PROMPT, proj)[0]


def test_long_session_becomes_several_linked_episodes(setup, monkeypatch):
    vault, backend, calls, proj, src = setup
    monkeypatch.setattr(episodes, "SEGMENT_CHARS", 200)  # every exchange its own segment
    episodes.run(vault, backend, now=os.path.getmtime(src) + 10, idle=0)
    names = sorted(os.listdir(os.path.join(vault.vault, "Claude", "sessions")))
    assert names == [f"2026-01-30-claude-aaaaaaaa-p{n}.md" for n in (1, 2, 3)] and len(calls) == 3
    assert "Part 2 of 3 of session claude-aaaaaaaa." in open(os.path.join(vault.vault, "Claude", "sessions", names[1])).read()


def test_json_wrapped_note_is_unwrapped():
    raw = '```json\n{"episode_note": "# Title\\n- date: 2026-01-30\\n## Goal\\nx"}\n```'
    assert episodes._unwrap(raw).startswith("# Title\n- date: 2026-01-30")
    assert episodes._unwrap("# Plain\nbody") == "# Plain\nbody"


def test_excluded_folder_writes_no_exchanges(vault, tmp_path):
    proj = tmp_path / "Acme" / "core"
    src = tmp_path / "claude" / "x.jsonl"
    transcript(str(src), "bbbbbbbb-2222", str(proj), [("kush", "start the backend please"), ("assistant", "ok")])
    os.makedirs(os.environ["JARVIS_HOME"], exist_ok=True)
    with open(os.path.join(os.environ["JARVIS_HOME"], "config.json"), "w") as f:
        json.dump({"vault": vault.vault, "exclude_cwds": [str(tmp_path / "acme")]}, f)
    assert episodes.write_exchanges(str(src), "claude") is None
    assert not os.path.exists(os.path.join(episodes.derived_dir(), "claude-bbbbbbbb"))


def test_session_copied_into_two_projects_is_read_once(tmp_path, monkeypatch):
    for proj, n in (("a", 1), ("b", 3)):
        transcript(str(tmp_path / proj / "same-session.jsonl"), "same", "/x",
                   [("kush", f"message {i}") for i in range(n)])
    monkeypatch.setattr(episodes, "SOURCES", ((str(tmp_path / "*" / "*.jsonl"), "claude"),))
    assert [p for p, _ in episodes.sources()] == [str(tmp_path / "b" / "same-session.jsonl")]


@pytest.mark.xfail(strict=True, reason="known bug, fix in D1: Codex ids are UUIDv7 (timestamp first), so "
                                       "sessions started within ~65 s share their first 8 hex digits "
                                       "(real case: 019c068a-15f8... and 019c068a-1655...)")
def test_codex_sessions_started_a_minute_apart_get_different_keys():
    a = "transcripts/codex-019c068a-15f8-7771-858a-458601f121c5/x.md"
    b = "transcripts/codex-019c068a-1655-74a3-9b18-35b9d90ac49d/x.md"
    assert context._session_key(a) != context._session_key(b)


def test_harness_text_is_not_a_prompt(setup, tmp_path, monkeypatch):
    """Background-task notices reach UserPromptSubmit like typed prompts; seen live 2026-11-07."""
    vault, backend, calls, proj, src = setup
    monkeypatch.setattr(context, "NEAR", 1.0)
    db = _indexed(vault, backend, src, tmp_path)
    for text in ("<task-notification>\n<task-id>b1</task-id> flask retry endpoint returns 403 forbidden",
                 "Another Claude session sent a message:\n<agent-message> flask retry endpoint forbidden",
                 "  [SYSTEM NOTIFICATION - NOT USER INPUT] flask retry endpoint returns 403 forbidden"):
        assert context.prompt_block(db, vault.vault, text, proj) == ("", [], False)
    assert "curl -4" in context.prompt_block(db, vault.vault, PROMPT, proj)[0]
