"""The trust boundary: which transcript entries are text Kush actually typed.

Only TYPED entries may be evidence for `rule` or `core`. Picked multiple-choice
answers are PICKED (weak evidence). Tool output, hook-injected context, subagent
traffic and `claude -p` runs are DROPped. Tested on 31 real transcripts: 80
statements accepted, 0 false positives (design §4.2).
"""
import json
import re

TYPED, PICKED, DROP = "typed", "picked", "drop"

HARNESS_TAG = re.compile(
    r"^\s*<(bash-stdout|bash-stderr|local-command-stdout|local-command-stderr|task-notification|"
    r"agent-message|system-reminder|relevant-memories|command-message|user-prompt-submit-hook)\b")
STRIP = [  # spans inside a human message that Kush did not type
    (re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content\b[^>]*>", re.S), "[pasted]"),  # real closing tags carry id="..."
    (re.compile(r"<system-reminder>.*?</system-reminder>", re.S), ""),
    (re.compile(r"<relevant-memories>.*?</relevant-memories>", re.S), ""),
    (re.compile(r"<command-message>.*?</command-message>", re.S), ""),
    (re.compile(r"<command-name>(.*?)</command-name>", re.S), r"\1"),
    (re.compile(r"</?command-args>"), ""),
    (re.compile(r"\[Image[^\]]*\]"), "[image]"),
]
NOISE = re.compile(r"^\s*(\[Request interrupted by user[^\]]*\]|\[pasted\]|\[image\])?\s*$")
HUMAN_ENTRYPOINTS = ("cli", "claude-desktop")


def _text(content):
    if isinstance(content, str):
        return content
    return "\n".join(x.get("text", "") for x in content if x.get("type") == "text")


def entries(lines, subagent=False):
    """Claude Code transcript lines -> (verdict, entry_id, session_id, text)."""
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        sess = d.get("sessionId")
        if d.get("type") == "attachment" and d["attachment"].get("type") == "queued_command":
            a = d["attachment"]
            human = (a.get("origin") or {}).get("kind") == "human" and a.get("commandMode") == "prompt"
            yield (TYPED if human and not subagent else DROP), a.get("source_uuid"), sess, str(a.get("prompt"))
            continue
        if d.get("type") != "user":
            continue
        content = d.get("message", {}).get("content")
        uid = d.get("uuid")
        if isinstance(content, list) and any(x.get("type") == "tool_result" for x in content):
            tr = d.get("toolUseResult")
            if (isinstance(tr, dict) and "answers" in tr and "questions" in tr
                    and not subagent and d.get("entrypoint") in HUMAN_ENTRYPOINTS):
                opts = {o.get("label") for q in tr["questions"] for o in q.get("options", [])}
                for i, (q, a) in enumerate(tr["answers"].items()):
                    picked = a in opts or all(p.strip() in opts for p in a.split(", "))
                    yield (PICKED if picked else TYPED), f"{uid}#{i}", sess, f'(answering "{q}") {a}'
            else:
                yield DROP, uid, sess, ""
            continue
        txt = _text(content)
        origin = d.get("origin") or {}
        # a compaction summary is Claude's own summary of the session, inserted as a user line
        dropped = (subagent or d.get("isSidechain") or d.get("isCompactSummary")
                   or txt.startswith("This session is being continued from a previous conversation")
                   or d.get("entrypoint") not in HUMAN_ENTRYPOINTS
                   or d.get("isMeta") or (origin and origin.get("kind") != "human")
                   or HARNESS_TAG.match(txt) or txt.lstrip().startswith("<bash-input>"))
        if dropped:
            yield DROP, uid, sess, txt
            continue
        for rx, rep in STRIP:
            txt = rx.sub(rep, txt)
        yield (DROP if NOISE.match(txt) else TYPED), uid, sess, txt.strip()


def typed_entry(data, entry_id):
    """(session_id, text) if `entry_id` in transcript bytes `data` is Kush-typed, else None."""
    for verdict, eid, sess, text in entries(data.decode("utf-8", "replace").split("\n")):
        if eid == entry_id:
            return (sess, text) if verdict == TYPED else None
    return None
