"""Decision logs: then vs now, as plain notes linked to their episodes."""
import json
import os

from conftest import write

from jarvis import decisions, llm

EP = """---
name: {name}
description: x
---

# {title}
- date: {date}
## Decisions and preferences
- {dec}
## Outcome
done
"""


def test_decision_log_from_episodes(vault):
    write(os.path.join(vault.vault, "Claude/sessions/a.md"),
          EP.format(name="a", title="t1", date="2026-10-17", dec="Memory goes to Claude Code through MCP."))
    write(os.path.join(vault.vault, "Claude/sessions/b.md"),
          EP.format(name="b", title="t2", date="2026-10-18", dec="Switch to hooks + CLI, because MCP needs a tool call."))
    ents = decisions.entries(vault.vault)
    assert [e[1] for e in ents] == ["2026-10-17", "2026-10-18"]
    answer = {"topics": [{"slug": "memory-delivery", "title": "Memory delivery", "current": "hooks + CLI",
                          "history": [{"date": "2026-10-17", "decision": "MCP", "reason": "", "status": "replaced", "entries": ["E1"]},
                                      {"date": "2026-10-18", "decision": "hooks + CLI", "reason": "MCP needs a tool call",
                                       "status": "current", "entries": ["E2"]}]}]}
    seen = []
    backend = llm.Fake(lambda p: seen.append(p) or json.dumps(answer))
    assert decisions.run(vault, backend)["topics"] == 1 and "[E2] 2026-10-18 (episode b)" in seen[0]
    text = open(os.path.join(vault.vault, "Claude/decisions/memory-delivery.md")).read()
    assert "**Current (as of 2026-10-18):** hooks + CLI" in text
    assert "- ~~2026-10-17: MCP~~ → replaced 2026-10-18 ([[a]])" in text
    assert "because MCP needs a tool call ([[b]])" in text


def test_empty_answer_keeps_existing_logs(vault):
    write(os.path.join(vault.vault, "Claude/sessions/a.md"),
          EP.format(name="a", title="t", date="2026-10-17", dec="Use restic."))
    write(os.path.join(vault.vault, "Claude/decisions/backups.md"), "---\nname: decision-backups\ndescription: x\n---\n\nkeep\n")
    assert decisions.run(vault, llm.Fake(lambda p: "not json"))["kept"]
    assert os.path.exists(os.path.join(vault.vault, "Claude/decisions/backups.md"))
