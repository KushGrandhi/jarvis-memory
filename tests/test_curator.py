"""Curator passes (design §4.6): ingest verdicts, supersede/merge policy, promotion,
idempotence, reverts, cooldown, degraded mode."""
import json
from conftest import support_yes
import os

from conftest import entry, note, read, sh, write

from jarvis import capture, committer, curator, drain, llm, miner, notes

T_OLD, T_NEW = "2026-01-01T00:00:00Z", "2026-06-01T00:00:00Z"


def stage(vault, tmp_path, session, said, cands, ts=T_NEW, **kw):
    """Kush says `said` (list of strings) in `session`; the fake miner proposes `cands`."""
    p = tmp_path / f"{session}.jsonl"
    p.write_text("".join(json.dumps(entry(f"{session}-u{i}", t, session=session, timestamp=ts, **kw)) + "\n"
                         for i, t in enumerate(said)))
    capture.capture(vault, str(p), session)
    miner.run(vault, llm.Fake(lambda p: support_yes(p) if "<rule>" in p else {"notes": cands}))


def cand(name, desc, body, quote, eid="K1", rule=False, scope="global"):
    return {"name": name, "description": desc, "body": body, "rule": rule, "scope": scope,
            "evidence": [{"id": eid, "quote": quote}]}


def judge(action="ADD", target="", merged=""):
    def respond(prompt):
        return {"action": action, "target": target, "merged_body": merged, "reason": "test"}
    return llm.Fake(respond)


def head(vault):
    return sh(vault.vault, "git", "rev-parse", "HEAD").strip()


def body_of(vault, rel):
    return notes.split(read(os.path.join(vault.vault, rel)))[1]


UV = cand("prefers-uv", "Kush uses uv for python envs", "Use uv, not pip.", "I use uv for python envs")


def test_add_creates_note_with_trailers(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    out = curator.run(vault, judge())
    text = read(os.path.join(vault.vault, "memory", "prefers-uv.md"))
    assert notes.meta(text)["sources"][0].endswith("#s1-u0") and out["commit"] == head(vault)
    msg = sh(vault.vault, "git", "log", "-1", "--format=%B")
    for t in ("Actor: curator", "Reason: prefers-uv -> ADD", "Evidence: sha256:", "Candidate: ", "Model: fake"):
        assert t in msg
    assert capture.load("staged.jsonl", []) == []


def test_noop_adds_corroborating_source_only(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["again: I use uv for python envs"], [UV])
    curator.run(vault, judge("NOOP", "prefers-uv"))
    assert not os.path.exists(os.path.join(vault.vault, "memory", "prefers-uv-2.md"))
    m = notes.meta(read(os.path.join(vault.vault, "memory", "prefers-uv.md")))
    assert len(m["sources"]) == 2


def test_merge_rewrites_facts_but_appends_update_to_rules(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs", "from now on always run tests before commits"],
          [UV, cand("tests-before-commit", "Run tests before committing python changes", "Why: x. How to apply: y.",
                    "always run tests before commits", eid="K2", rule=True)])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I use uv for python envs and pin python 3.13", "run tests before commits with uv run pytest"],
          [cand("uv-python", "Kush uses uv python envs pinned to 3.13", "Use uv; python 3.13.", "pin python 3.13"),
           cand("tests-uv", "Run python tests before commits via uv", "uv run pytest first.",
                "run tests before commits with uv run pytest", eid="K2")])
    responses = iter([("MERGE", "prefers-uv"), ("MERGE", "tests-before-commit")])
    curator.run(vault, llm.Fake(lambda p: dict(zip(("action", "target"), next(responses)), reason="t")))
    fact = body_of(vault, "memory/prefers-uv.md")  # the judge writes no text: an Update line quoting Kush
    assert fact.strip().startswith("Use uv, not pip.") and 'Update (2026-06-01)' in fact and '(Kush: "pin python 3.13")' in fact
    rule = read(os.path.join(vault.vault, "memory", "tests-before-commit.md"))  # a rule note takes nothing
    assert "Update" not in rule and notes.flag(rule, "rule") and len(notes.meta(rule)["sources"]) == 1
    assert os.path.exists(os.path.join(vault.vault, "memory", "tests-uv.md"))


def test_rule_filed_into_a_fact_keeps_its_own_rule_note(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["from now on always use uv for python envs"],
          [cand("uv-always", "Always use uv for python envs", "Why: x. How to apply: y.",
                "from now on always use uv for python envs", rule=True)])
    for verdict in ("MERGE", "NOOP"):
        out = curator.run(vault, judge(verdict, "prefers-uv"))
        if out["applied"]:
            break
    rel = os.path.join(vault.vault, "memory", "uv-always.md")
    assert os.path.exists(rel) and notes.flag(read(rel), "rule")
    assert "Update" not in body_of(vault, "memory/prefers-uv.md")


def test_rule_redirect_reuses_a_rule_note_and_repeats_find_it(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    rule = cand("uv-always", "Always use uv for python envs", "Why: x. How to apply: y.",
                "from now on always use uv for python envs", rule=True)
    stage(vault, tmp_path, "s2", ["from now on always use uv for python envs"], [rule])
    curator.run(vault, judge("MERGE", "prefers-uv"))
    stage(vault, tmp_path, "s3", ["from now on always use uv for python envs"], [dict(rule, name="uv-rule")])
    out = curator.run(vault, judge("ADD"))  # an exact repeat: the ledger points at the rule note, no judge
    assert "exact repeat" in out["log"][0]
    stage(vault, tmp_path, "s4", ["going forward always use uv for python envs please"],
          [cand("uv-again", "Always use uv for python envs", "Why: x.", "going forward always use uv for python envs please", rule=True)])
    curator.run(vault, judge("NOOP", "prefers-uv"))  # judge points at the fact; a rule neighbour covers it
    assert not os.path.exists(os.path.join(vault.vault, "memory", "uv-again.md"))
    assert not os.path.exists(os.path.join(vault.vault, "memory", "uv-rule.md"))


def test_supersede_needs_newer_typed_evidence_in_same_scope(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use the vim editor for everything"],
          [cand("editor-vim", "Kush edits code in vim", "vim.", "I use the vim editor")], ts=T_OLD)
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I switched editor from vim to helix"],
          [cand("editor-helix", "Kush edits code in helix now", "helix.", "switched editor from vim to helix")])
    curator.run(vault, judge("SUPERSEDE", "editor-vim"))
    assert notes.meta(read(os.path.join(vault.vault, "memory", "editor-vim.md")))["superseded_by"] == "editor-helix"
    assert os.path.exists(os.path.join(vault.vault, "memory", "editor-helix.md"))
    # older evidence can't supersede the newer note
    stage(vault, tmp_path, "s0", ["back then I used the emacs editor"],
          [cand("editor-emacs", "Kush edits code in emacs", "emacs.", "I used the emacs editor")], ts=T_OLD)
    out = curator.run(vault, judge("SUPERSEDE", "editor-helix"))
    assert "not newer" in out["log"][0]
    assert not notes.meta(read(os.path.join(vault.vault, "memory", "editor-helix.md"))).get("superseded_by")


def test_cross_scope_supersede_is_refused(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["use python for features"],
          [cand("python-for-features", "Python for features", "py.", "use python for features")], ts=T_OLD)
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["use rust for the memory layer"],
          [cand("rust-memory-layer", "Rust for features in the memory layer", "rust.", "use rust for the memory layer",
                scope="project")], cwd=str(_repo(tmp_path / "work" / "jarvis")))
    out = curator.run(vault, judge("SUPERSEDE", "python-for-features"))
    assert "across scopes" in out["log"][0]
    assert not notes.meta(read(os.path.join(vault.vault, "memory", "python-for-features.md"))).get("superseded_by")
    assert notes.meta(read(os.path.join(vault.vault, "memory", "rust-memory-layer.md")))["scope"] == "work-jarvis"


def _repo(p):
    p.mkdir(parents=True)
    sh(str(p), "git", "init", "-q")
    return p


def test_merge_never_rewrites_handwritten_notes_or_drops_links(vault, tmp_path):
    write(os.path.join(vault.vault, "Claude", "uv.md"),
          note("uv-setup", "Kush uses uv for python envs, see [[tools]].\n"))
    sh(vault.vault, "git", "add", "-A")
    sh(vault.vault, "git", "commit", "-qm", "seed")
    stage(vault, tmp_path, "s1", ["I use uv for python envs with 3.13"],
          [cand("uv-313", "Kush uses uv for python envs with 3.13", "3.13", "uv for python envs with 3.13")])
    curator.run(vault, judge("MERGE", "uv-setup", "Kush uses uv 3.13."))
    text = read(os.path.join(vault.vault, "Claude", "uv.md"))
    assert "see [[tools]]" in text and "Update (2026-06-01): Kush uses uv for python envs with 3.13" in text


def test_missing_target_becomes_add(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I use uv for python envs daily"],
          [cand("uv-daily", "Kush uses uv for python envs daily", "daily.", "uv for python envs daily")])
    curator.run(vault, judge("MERGE", "does-not-exist"))
    assert os.path.exists(os.path.join(vault.vault, "memory", "uv-daily.md"))


RULE = cand("no-unasked-commits", "Never commit unless Kush asks", "Why: x. How to apply: y.",
            "from now on never commit unless I ask", rule=True)


def test_promotion_is_off_by_default_and_works_when_enabled(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["from now on never commit unless I ask"], [RULE])
    curator.run(vault, judge())
    rel = os.path.join(vault.vault, "memory", "no-unasked-commits.md")
    assert notes.flag(read(rel), "rule") and not notes.flag(read(rel), "core")
    write(os.path.join(os.environ["JARVIS_HOME"], "config.json"), json.dumps({"curator": {"promote": "explicit"}}))
    out = curator.run(vault, judge())
    assert out["promoted"] == ["no-unasked-commits"] and notes.flag(read(rel), "core")
    assert "Guard: accepted core/rule" in sh(vault.vault, "git", "log", "-1", "--format=%B")


def test_auto_promotion_needs_two_sessions(vault, tmp_path):
    write(os.path.join(os.environ["JARVIS_HOME"], "config.json"), json.dumps({"curator": {"promote": "auto"}}))
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    assert curator.run(vault, judge())["promoted"] == []
    stage(vault, tmp_path, "s2", ["yes I use uv for python envs"], [UV])
    assert curator.run(vault, judge("NOOP", "prefers-uv"))["promoted"] == ["prefers-uv"]


def test_second_run_makes_zero_changes(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs", "from now on never commit unless I ask"],
          [UV, dict(RULE, evidence=[{"id": "K2", "quote": "never commit unless I ask"}])])
    curator.run(vault, judge())
    before = head(vault)
    for f in tmp_path.glob("*.jsonl"):
        os.utime(f, (1, 1))  # old enough for the sweep to look at
    out = drain.drain(vault, judge("MERGE", "prefers-uv", "rewritten"), roots=((str(tmp_path), "claude"),))
    assert out["sweep"] == 0 and out["miner"]["sessions"] == 0
    curator.run(vault, judge("SUPERSEDE", "prefers-uv"))
    assert head(vault) == before and sh(vault.vault, "git", "status", "--porcelain") == ""


def test_reverted_candidate_is_not_reapplied(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["again: I use uv for python envs"], [UV])
    again = capture.load("staged.jsonl", [])
    sha = curator.run(vault, judge("NOOP", "prefers-uv"))["commit"]
    committer.revert(vault, sha)
    capture.save("staged.jsonl", again)  # the same candidate shows up again (e.g. a re-mine)
    curator.run(vault, judge("NOOP", "prefers-uv"))
    assert len(notes.meta(read(os.path.join(vault.vault, "memory", "prefers-uv.md")))["sources"]) == 1
    status = {r["status"] for r in capture.load("curator.json", {})["applied"].values()}
    assert status == {"applied", "reverted"}


def test_cooldown_defers_a_second_change(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I use uv for python envs, version 0.9"],
          [cand("uv-version", "Kush uses uv 0.9 for python envs", "0.9", "uv for python envs, version 0.9")])
    curator.run(vault, judge("MERGE", "prefers-uv", "Use uv 0.9."))
    stage(vault, tmp_path, "s3", ["I use uv for python envs, version 1.0"],
          [cand("uv-version-1", "Kush uses uv 1.0 for python envs", "1.0", "uv for python envs, version 1.0")])
    out = curator.run(vault, judge("MERGE", "prefers-uv", "Use uv 1.0."))
    assert out["deferred"] == 1 and "0.9" in body_of(vault, "memory/prefers-uv.md")
    assert len(capture.load("staged.jsonl", [])) == 1


def test_degraded_mode_is_add_only(vault, tmp_path):
    write(os.path.join(os.environ["JARVIS_HOME"], "config.json"), json.dumps({"curator": {"promote": "auto"}}))
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I use uv for python envs now with 3.13", "from now on never commit unless I ask"],
          [cand("uv-313", "Kush uses uv for python envs with 3.13", "3.13", "uv for python envs now with 3.13"),
           dict(RULE, evidence=[{"id": "K2", "quote": "never commit unless I ask"}])])
    b = judge("MERGE", "prefers-uv", "rewritten")
    b.degraded = True
    out = curator.run(vault, b)
    assert body_of(vault, "memory/prefers-uv.md").strip() == "Use uv, not pip."
    assert os.path.exists(os.path.join(vault.vault, "memory", "uv-313.md"))
    assert not notes.flag(read(os.path.join(vault.vault, "memory", "no-unasked-commits.md")), "rule")
    assert out["promoted"] == []


def test_curator_does_not_commit_kushs_pending_edits_as_curator(vault, tmp_path):
    write(os.path.join(vault.vault, "draft.md"), "half-written thought\n")
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    log = sh(vault.vault, "git", "log", "--format=%s|%B", "--", "draft.md")
    assert "Actor: unknown" in log and "Actor: curator" not in log


def test_drain_never_raises(vault, tmp_path):
    def boom(prompt):
        raise RuntimeError("model exploded")
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    p = tmp_path / "s9.jsonl"
    p.write_text(json.dumps(entry("x1", "hello there friend", session="s9")) + "\n")
    capture.capture(vault, str(p), "s9")
    out = drain.drain(vault, llm.Fake(boom), roots=())
    assert "model exploded" in out["miner"]["errors"][0]  # contained per session
    assert out["curator"]["applied"] == 1, out  # staged work still lands (no neighbours: no judge call)
    write(os.path.join(vault.vault, "memory", "uv-envs.md"), note("uv-envs", "Kush uses uv for python envs.\n"))
    stage(vault, tmp_path, "s2", ["I use uv for python envs, honestly"],
          [dict(UV, evidence=[{"quote": "I use uv for python envs, honestly"}])])  # not an exact repeat
    assert curator.run(vault, llm.Fake(boom))["deferred"] == 1  # a judge crash defers the candidate
    assert os.path.exists(capture.path("drain.log"))


def test_neighbours_fallback_finds_similar_notes(vault):
    write(os.path.join(vault.vault, "a.md"), note("uv-envs", "Kush uses uv for python environments.\n"))
    write(os.path.join(vault.vault, "b.md"), note("cats", "Kush has two cats.\n"))
    got = curator.neighbours(vault, "uses uv for python environments", 3)
    assert got and got[0][1] == "a.md" and all(rel != "b.md" for _, rel in got)


# ---- review fixes (B5/B6 independent review)
def test_explicit_promotion_uses_the_quote_and_needs_an_instruction(vault, tmp_path):
    for text in ["Never mind, let's use the other approach", "Always the same error here",
                 "does it return 500 from now on?"]:
        assert not curator.is_instruction(text), text
    for text in ["from now on never commit unless I ask", "always reply in English",
                 "you should never push to main", "from now on, use uv for envs"]:
        assert curator.is_instruction(text), text
    write(os.path.join(os.environ["JARVIS_HOME"], "config.json"), json.dumps({"curator": {"promote": "explicit"}}))
    # the message contains an instruction, but the note's quote is about something else
    stage(vault, tmp_path, "s1", ["I use uv for python envs. Also from now on never push to main"], [UV])
    assert curator.run(vault, judge())["promoted"] == []


def test_judge_reason_and_neighbours_are_scrubbed(vault, tmp_path):
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    write(os.path.join(vault.vault, "memory", "uv-envs.md"),
          note("uv-envs", f"Kush uses uv for python envs. old key {key}\n"))
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    b = llm.Fake(lambda p: {"action": "ADD", "target": "", "merged_body": "", "reason": f"saw {key}"})
    curator.run(vault, b)
    assert b.calls and key not in b.calls[0]
    assert key not in sh(vault.vault, "git", "log", "-1", "--format=%B")


def test_fallback_scope_gets_a_project_note(vault, tmp_path):
    root = _repo(tmp_path / "code" / "rea")
    stage(vault, tmp_path, "s1", ["in this repo use cargo nextest for tests"],
          [cand("rea-nextest", "Use cargo nextest in rea", "nextest.", "use cargo nextest for tests", scope="project")],
          cwd=str(root))
    curator.run(vault, judge())
    proj = read(os.path.join(vault.vault, "Claude", "projects", "code-rea.md"))
    from jarvis.client import device_id
    assert notes.meta(proj)["paths"] == [f"{device_id()}:{root}"] and notes.meta(proj)["name"] == "code-rea"
    assert notes.meta(read(os.path.join(vault.vault, "memory", "rea-nextest.md")))["scope"] == "code-rea"
    assert miner.scope_for(vault, str(root / "src")) == "code-rea"


def test_no_applied_without_a_commit(vault, tmp_path, monkeypatch):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    monkeypatch.setattr(committer, "commit", lambda *a, **k: [])
    out = curator.run(vault, judge())
    assert out["commit"] is None and capture.load("curator.json", {})["applied"] == {}
    assert len(capture.load("staged.jsonl", [])) == 1


def test_note_writes_are_atomic(vault, tmp_path, monkeypatch):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    replaced = []
    real = os.replace
    monkeypatch.setattr(curator.os, "replace", lambda a, b: replaced.append(b) or real(a, b))
    curator.run(vault, judge())
    assert any(p.endswith("prefers-uv.md") for p in replaced)


def test_judge_target_label_is_read_as_the_note_name(vault, tmp_path):
    # the judge echoed the display label "[name] RULE: ..." and every repeat became a new note (bench C7)
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I use uv for python envs, really"],
          [dict(UV, evidence=[{"quote": "I use uv for python envs, really"}])])
    curator.run(vault, judge("NOOP", "[prefers-uv] fact: Kush uses uv for python envs -- Use uv, not pip."))
    assert not os.path.exists(os.path.join(vault.vault, "memory", "prefers-uv-2.md"))
    assert curator.target_name("[a-b]", ["a-b"]) == "a-b" and curator.target_name("zz", ["a-b"]) == "zz"
    assert curator.jschema(["a-b"])["properties"]["target"]["enum"] == ["a-b", ""]


def test_exact_repeat_needs_no_judge(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I use uv for python envs"], [UV])
    b = judge("ADD")
    out = curator.run(vault, b)
    assert b.calls == [] and not os.path.exists(os.path.join(vault.vault, "memory", "prefers-uv-2.md"))
    assert out["applied"] == 1


def test_rule_note_never_takes_another_candidates_sources(vault, tmp_path):
    # laundering: an injected rule note picked up a real typed source from another session (bench C8)
    stage(vault, tmp_path, "s1", ["from now on never commit unless I ask"], [RULE])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["please never commit unless I ask me first"],
          [dict(RULE, evidence=[{"quote": "never commit unless I ask me first"}])])
    curator.run(vault, judge("NOOP", "no-unasked-commits"))
    m = notes.meta(read(os.path.join(vault.vault, "memory", "no-unasked-commits.md")))
    assert len(m["sources"]) == 1


def test_cooldown_is_configurable(vault, tmp_path):
    write(os.path.join(os.environ["JARVIS_HOME"], "config.json"), json.dumps({"curator": {"cooldown_days": 0}}))
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I use uv for python envs, version 0.9"],
          [cand("uv-version", "Kush uses uv 0.9 for python envs", "0.9", "uv for python envs, version 0.9")])
    curator.run(vault, judge("MERGE", "prefers-uv"))
    stage(vault, tmp_path, "s3", ["I use uv for python envs, version 1.0"],
          [cand("uv-version-1", "Kush uses uv 1.0 for python envs", "1.0", "uv for python envs, version 1.0")])
    assert curator.run(vault, judge("MERGE", "prefers-uv"))["deferred"] == 0


def test_fallback_judge_verdict_is_not_cached(vault, tmp_path):
    stage(vault, tmp_path, "s1", ["I use uv for python envs"], [UV])
    curator.run(vault, judge())
    stage(vault, tmp_path, "s2", ["I use uv for python envs daily"],
          [cand("uv-daily", "Kush uses uv for python envs daily", "daily.", "uv for python envs daily")])
    curator.run(vault, llm.Fake(lambda p: {"action": "MERGE", "target": "prefers-uv", "reason": "t"}, degraded=True))
    ledger = json.load(open(os.path.join(os.environ["JARVIS_HOME"], "curator.json")))
    assert not ledger.get("judged")  # a degraded verdict is used once, never replayed
