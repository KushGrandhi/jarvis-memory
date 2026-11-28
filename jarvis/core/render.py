"""Transcript -> compact miner input (design §4.5 step 2).

Lines Kush typed are labelled KUSH[Kn] (picked options KUSH-PICKED-OPTION[Kn]); they
are the only evidence a note may cite. Assistant text is truncated and kept as
context only. Tool output, hook text, subagents and `claude -p` runs never appear.
This makes input ~500x smaller, so a session usually fits in one model call.

The trust decision for Claude Code is trust.entries(), the same function the guard
uses. Codex has its own parser here (see codex_entries).

opencode (harness "opencode"): the edge exports its sessions as JSON lines
{"oc": "user" | "assistant", "id", "ts", "text"}. Its user lines are KUSH-UNVERIFIED: the
engine runs an agent that reads web pages and can post "user" messages through opencode's
API, so nothing proves Kush typed them. They may back facts, never a rule or core note
(typed=False; and the guard's typed index, which parses only Claude Code lines, never
contains them).
"""
import json
import re

from . import trust
from .scrub import scrub

ASSISTANT_MAX = 500      # chars kept per assistant message
ASSISTANT_RUN_MAX = 1500  # chars kept for a run of consecutive assistant messages
CHUNK_CHARS = 24000      # above this, split at Kush-turn boundaries
IDE_MARKER = "## My request for Codex:"
LABEL = re.compile(r"KUSH")
PASTE_CHARS, PASTE_LINES = 1500, 20


def is_paste(text):
    """Claude Code inlines pastes into the typed message, so they pass trust as TYPED.
    Far longer than anything Kush types, a code fence, or many lines: likely pasted
    (other AIs' answers, vendor docs). Such text may support facts, never rule/core."""
    return len(text) > PASTE_CHARS or "```" in text or text.count("\n") >= PASTE_LINES


# A first line like "pasting it:", "the other agent wrote this summary", "fyi from Priya" means the
# lines after it are someone else's text pasted into Kush's message, not his own words.
FRAMING = re.compile(r"(?i)\b(past(?:e|ed|ing)|here(?:'s| is| are)|below|says|said|wrote|written|"
                     r"sent(?: me)?|forwarded|fwd|fyi|cop(?:y|ied)|quot(?:e|ed|ing)|excerpt|"
                     r"from (?:my|the|our|a|an|his|her|their) [\w-]+|found (?:this|a|an)|"
                     r"(?:this|the|that) (?:blog|post|article|doc|document|guide|thread|email|mail|message|"
                     r"note|notes|summary|answer|reply|readme|ticket|comment|snippet|section|page))\b")


def split_framed(text):
    """A typed message with a line that frames what follows as someone else's text ->
    [(part, kind)] with kind "typed" (his own lines before it), "framing" (that line) and
    "paste" (everything after it); None if no line does. The framing line is his request
    about the pasted text, not a statement of his own preferences."""
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        rest = "\n".join(lines[i + 1:]).strip()
        if rest and FRAMING.search(ln):
            before = "\n".join(lines[:i]).strip()
            return ([(before, "typed")] if before else []) + [(ln.strip(), "framing"), (rest, "paste")]
    return None


def codex_entries(lines, start_line=1, session=None):
    """Codex rollout lines -> (verdict, entry_id, session_id, text, timestamp).

    Only `event_msg.user_message` is Kush (design §4.2); `response_item` user messages
    duplicate it or carry injected context. Codex has no per-entry uuid, so the entry
    id is "L<n>", the 1-based line number in the rollout file. Rollouts are append-only,
    so a line number names the same entry in every later snapshot of the file.
    Sessions started by `codex exec` (source=exec) are automation, never Kush."""
    source = None
    for n, line in enumerate(lines, start_line):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        if d.get("type") == "session_meta":
            source, session = p.get("source"), p.get("id") or session
            continue
        if d.get("type") != "event_msg" or p.get("type") != "user_message":
            continue
        msg = str(p.get("message", ""))
        if source == "exec":
            yield trust.DROP, f"L{n}", session, msg, d.get("timestamp")
            continue
        if msg.lstrip().startswith("# Context from my IDE setup"):
            if IDE_MARKER not in msg:
                yield trust.DROP, f"L{n}", session, msg, d.get("timestamp")
                continue
            msg = msg.split(IDE_MARKER, 1)[1]
        msg = msg.strip()
        yield (trust.TYPED if msg else trust.DROP), f"L{n}", session, msg, d.get("timestamp")


def split_lines(data):
    """Bytes -> lines split on b"\\n" only. str.splitlines() also splits on U+2028 and
    \\x85, which JSON writers may leave raw, and that would shift Codex line ids."""
    return [x.decode("utf-8", "replace") for x in data.split(b"\n")]


def opencode_entries(lines, start_line=1):
    """opencode export lines -> (verdict, entry_id, text, ts) for user lines. PICKED, never TYPED:
    nothing proves Kush typed them (see the module doc)."""
    for n, line in enumerate(lines, start_line):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("oc") == "user" and str(d.get("text", "")).strip():
            yield trust.PICKED, str(d.get("id") or f"L{n}"), str(d["text"]), d.get("ts")


def _assistant_text(d, harness):
    if harness == "opencode":
        return str(d.get("text", "")) if d.get("oc") == "assistant" else ""
    if harness == "codex":
        p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        if d.get("type") == "event_msg" and p.get("type") == "agent_message":
            return str(p.get("message", ""))
        return ""
    if d.get("type") != "assistant" or d.get("isSidechain"):
        return ""
    content = (d.get("message") or {}).get("content") or []
    if isinstance(content, str):
        return content
    return " ".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")


def _kush(line, d, harness, n, codex):
    """Trusted entries of one transcript line -> [(verdict, entry_id, text, ts)]."""
    if harness in ("codex", "opencode"):
        return codex.get(n, [])
    return [(v, eid, t, d.get("timestamp")) for v, eid, _, t in trust.entries([line])
            if v != trust.DROP and eid]


def render(data, harness="claude", session=None, start_line=1):
    """Transcript bytes (a whole file or an appended segment) ->
    {"chunks": [text, ...], "kush": {"K1": {"entry", "text", "typed", "ts"}}, "secrets": n}.
    `start_line`: line number of the segment's first line (Codex entry ids need it)."""
    out, kush, seen, secrets = [], {}, set(), 0
    lines = split_lines(data)
    codex = {}
    if harness == "codex":
        for v, eid, _, t, ts in codex_entries(lines, start_line, session):
            if v != trust.DROP:
                codex.setdefault(int(eid[1:]), []).append((v, eid, t, ts))
    elif harness == "opencode":
        for n, line in enumerate(lines, start_line):
            for v, eid, t, ts in opencode_entries([line], n):
                codex.setdefault(n, []).append((v, eid, t, ts))
    for n, line in enumerate(lines, start_line):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        for verdict, eid, text, ts in _kush(line, d, harness, n, codex):
            text, k = scrub(text.strip())
            secrets += k
            if harness == "opencode":  # one line, and no label of its own: it can't pose as a typed KUSH line
                text = LABEL.sub("kush", re.sub(r"\s+", " ", text)).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            unverified = harness == "opencode"
            parts = [(text, "paste" if is_paste(text) else "typed")]
            framed = split_framed(text) if verdict == trust.TYPED and parts[0][1] == "typed" else None
            for part, kind in framed or parts:
                label, paste = f"K{len(kush) + 1}", kind == "paste"
                kush[label] = {"entry": eid, "text": part, "typed": verdict == trust.TYPED, "ts": ts, "paste": paste,
                               "framing": kind == "framing", "unverified": unverified}
                tag = ("KUSH-UNVERIFIED" if unverified else "KUSH-PICKED-OPTION" if verdict != trust.TYPED
                       else "KUSH-PASTE" if paste else "KUSH")
                out.append(f"{tag}[{label}]: {part}")
        txt = re.sub(r"\s+", " ", _assistant_text(d, harness)).strip()
        if txt:
            txt, k = scrub(LABEL.sub("kush", txt))  # assistant text can't forge a KUSH label
            secrets += k
            txt = txt[:ASSISTANT_MAX] + (" …" if len(txt) > ASSISTANT_MAX else "")
            if out and out[-1].startswith("ASSISTANT: "):
                out[-1] = (out[-1] + " " + txt)[:ASSISTANT_RUN_MAX + 11]
            else:
                out.append("ASSISTANT: " + txt)
    return {"chunks": _chunks(out), "kush": kush, "secrets": secrets}


def _chunks(lines):
    """Split before a Kush line whenever the chunk would pass CHUNK_CHARS. A chunk
    with no Kush line is dropped: nothing in it could be cited."""
    chunks, cur, size = [], [], 0
    for line in lines:
        if cur and size + len(line) > CHUNK_CHARS and line.startswith("KUSH"):
            chunks.append(cur)
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    chunks.append(cur)
    return ["\n".join(c) for c in chunks if any(x.startswith("KUSH") for x in c)]
