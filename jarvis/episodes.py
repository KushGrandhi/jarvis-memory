"""Episodes (memory-model design B1m): every past session becomes
1. raw exchanges, one markdown file per exchange (what Kush typed + the assistant's reply,
   no tool output, secrets scrubbed), in ~/.jarvis/derived/transcripts/: searchable
   word for word, rebuilt from transcripts at any time, never in the vault;
2. one episode note per session in the vault (Claude/sessions/): goal, what happened,
   decisions with reasons, outcome, key lines quoted verbatim. Written by the LLM backend
   once the session has gone quiet. Linked to its project note only when one exists for the
   folder (2 projects today: 30 of 48 episodes carry a link, almost all acme-core).

On the dev benchmark, which retrieval was tuned against, episode notes moved Jarvis from
~46-48% to ~57-58% (eval/RESULTS.md, one run, uncalibrated judge). Not a clean measurement.
"""
import glob
import hashlib
import json
import os
import re
import time

from . import capture, committer, config, llm, render, trust
from .scrub import scrub

SOURCES = (("~/.claude/projects/*/*.jsonl", "claude"), ("~/.codex/sessions/**/*.jsonl", "codex"))
SESSIONS_DIR = "Claude/sessions"
IDLE = 30 * 60            # a session is summarised once it has been quiet this long
MAX_SUMMARIES = 8         # per run, so a backlog never spends a burst of model calls
SEGMENT_CHARS = 25000     # one episode note per ~25k chars of session: a single note for a
                          # long session lost its middle (benchmark: epi-06, epi-08)

PROMPT = """Below is one past working session between Kush and an AI assistant (Kush's \
messages and the assistant's replies; tool output removed). Write an EPISODE NOTE in \
markdown so that, months later, someone can answer "what happened, why, and what was \
decided" without reading the session.

Format exactly:
# <short title>
- date: {date}
- project folder: {cwd}
## Goal
## What happened
<the story in order: problems hit, their root causes, what fixed them>
## Decisions and preferences
<each decision or preference Kush stated, with the reason he gave; mark changes of mind>
## Outcome
## Key lines
<3-8 lines copied VERBATIM from the session (exact wording, no edits), each prefixed with \
"Kush:" or "Assistant:", that carry the cause, fix, decision or preference>

Rules: only what the session shows; no speculation; never copy secrets; keep it under 450 words.

SESSION:
{session}"""


def derived_dir():
    return os.path.join(config.home(), "derived", "transcripts")


# ------------------------------------------------------------------ reading sessions

def _claude_rows(path):
    raw = open(path, "rb").read()
    rows, cwd, sess = [], None, None
    for line in render.split_lines(raw):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        ts = d.get("timestamp") or ""
        cwd = cwd or d.get("cwd")
        sess = sess or d.get("sessionId")
        for v, eid, _sess, t in trust.entries([line]):
            if v != trust.DROP and eid:
                rows.append(dict(entry=eid, ts=ts, kush=True, text=t))
        if d.get("type") == "assistant" and not d.get("isSidechain"):
            c = (d.get("message") or {}).get("content") or []
            t = c if isinstance(c, str) else "\n".join(
                x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
            if t.strip():
                rows.append(dict(entry=d.get("uuid"), ts=ts, kush=False, text=t))
    return rows, cwd, sess or os.path.basename(path)[:-6]


def _codex_rows(path):
    lines = render.split_lines(open(path, "rb").read())
    rows, cwd, sess = [], None, None
    for v, eid, s, t, ts in render.codex_entries(lines):
        sess = sess or s
        if v != trust.DROP:
            rows.append(dict(entry=eid, ts=ts or "", kush=True, text=t))
    for n, line in enumerate(lines, 1):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        if d.get("type") == "session_meta":
            cwd, sess = p.get("cwd"), p.get("id") or sess
        if d.get("type") == "event_msg" and p.get("type") == "agent_message":
            rows.append(dict(entry=f"L{n}", ts=d.get("timestamp") or "", kush=False, text=str(p.get("message", ""))))
    rows.sort(key=lambda r: int(r["entry"][1:]))
    return rows, cwd, sess or os.path.basename(path)[:-6]


def exchanges(rows):
    """Group turns into exchanges: Kush's message(s) then the assistant's reply."""
    out, cur = [], []
    for r in rows:
        if r["kush"] and cur and any(not x["kush"] for x in cur):
            out.append(cur)
            cur = []
        cur.append(r)
    if cur:
        out.append(cur)
    return [ex for ex in out if any(x["kush"] for x in ex)]  # nothing Kush said: not memory


def sources():
    """(path, harness) for every transcript of a real session. Subagent and automation
    runs (`claude -p` from tests, scratchpads) are not Kush's sessions."""
    best = {}  # one file per session: a session copied into a second project folder
    for pattern, harness in SOURCES:  # (`claude --resume` ported) is read once, largest copy
        for p in sorted(glob.glob(os.path.expanduser(pattern), recursive=True)):
            if "/subagents/" in p or "-scratchpad" in p or "-private-tmp" in p:
                continue
            k = (harness, os.path.basename(p))
            if k not in best or os.path.getsize(p) > os.path.getsize(best[k][0]):
                best[k] = (p, harness)
    yield from sorted(best.values())


# ------------------------------------------------------------------ writing

def _key(harness, sess):
    return f"{harness}-{sess[:8]}"


def segments(parts, size=None):
    """Split a session's exchange texts into consecutive segments of about `size` chars,
    never splitting an exchange. -> [(n, [texts])]. Earlier segments stay stable as a
    live session grows; only the last one changes."""
    size = size or SEGMENT_CHARS
    out, cur, used = [], [], 0
    for t in parts:
        if cur and used + len(t) > size:
            out.append(cur)
            cur, used = [], 0
        cur.append(t)
        used += len(t)
    if cur:
        out.append(cur)
    return list(enumerate(out, 1))


def write_exchanges(path, harness):
    """Render one transcript into derived exchange files.
    -> (key, cwd, [(date, text)] per exchange) or None."""
    rows, cwd, sess = (_claude_rows if harness == "claude" else _codex_rows)(path)
    if capture.excluded_session(path, cwd):
        return None
    exs = exchanges(rows)
    if not exs:
        return None
    key = _key(harness, sess)
    d = os.path.join(derived_dir(), key)
    os.makedirs(d, exist_ok=True)
    parts = []
    for i, ex in enumerate(exs, 1):
        date = (ex[0]["ts"] or "0000-00-00")[:10]
        body = [f"# Session {sess} ({harness}, cwd {cwd})\n"]
        for x in ex:
            text, _ = scrub(x["text"].strip())
            body.append(f"\n## {'Kush' if x['kush'] else 'Assistant'} {x['ts'][:16]} [{x['entry']}]\n{text}\n")
        text = "".join(body)
        name = os.path.join(d, f"{date}-{key}-{i:03d}.md")
        if not os.path.exists(name) or open(name, encoding="utf-8").read() != text:
            with open(name + ".tmp", "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(name + ".tmp", name)
        parts.append((date, text))
    return key, cwd or "", parts


def _project_link(cfg, cwd):
    """[[project]] for the project note whose paths contain cwd, so the episode joins the graph."""
    best, best_len = None, -1
    for f in glob.glob(os.path.join(cfg.vault, "Claude", "projects", "*.md")):
        text = open(f, encoding="utf-8").read()
        for p in re.findall(r"^\s*-\s*(\S+)\s*$", text.split("\n---\n", 1)[0], re.M):
            p = os.path.realpath(os.path.expanduser(p))
            if cwd and (cwd == p or cwd.startswith(p.rstrip("/") + "/")) and len(p) > best_len:
                best, best_len = os.path.basename(f)[:-3], len(p)
    return best


def note_name(date, key, n):
    return f"{date}-{key}-p{n}"


def _unwrap(text):
    """The markdown note itself. The configured backend's system prompt asks for JSON, so
    the note may arrive fenced and wrapped as {"<key>": "<markdown>"}."""
    t = re.sub(r"^```(?:json|markdown)?\s*|\s*```$", "", text.strip())
    if t.startswith("{"):
        try:
            obj = json.loads(t)
        except ValueError:
            obj = llm.parse_json(t)
        vals = [v for v in (obj or {}).values() if isinstance(v, str)]
        if vals:
            t = max(vals, key=len)
    return t.strip()


def episode_note(backend, date, cwd, text):
    """The model's episode note for one segment of a session (scrubbed)."""
    note, _ = scrub(_unwrap(backend.complete(PROMPT.format(date=date, cwd=cwd, session=text))))
    if not note.startswith("# "):
        raise llm.LLMError(f"episode note is not markdown: {note[:80]!r}")
    return note


def summarise(cfg, backend, key, cwd, n, seg, total):
    """Write (or rewrite) one segment's episode note in the vault. It links its project note
    when one exists; sibling segments are only named in a "Part n of m" line, not linked."""
    date = seg[0][0]
    note = episode_note(backend, date, cwd, "".join(t for _, t in seg))
    title = (re.search(r"^# (.+)$", note, re.M) or [None, key])[1].strip()
    proj = _project_link(cfg, cwd)
    name = note_name(date, key, n)
    rel = os.path.join(SESSIONS_DIR, name + ".md")
    links = [f"Project: [[{proj}]]"] if proj else []
    if total > 1:
        links.append(f"Part {n} of {total} of session {key}.")
    body = (f"---\nname: {name}\ndescription: {json.dumps(title, ensure_ascii=False)}\n---\n\n{note}\n\n"
            + "\n".join(links) + ("\n" if links else ""))
    full = os.path.join(cfg.vault, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with committer.lock(cfg.vault):
        with open(full + ".tmp", "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(full + ".tmp", full)
        committer.commit(cfg, actor="episodes", paths=[rel], locked=True, model=getattr(backend, "name", "llm"),
                         reason=f"episode note for session {key}")
    return rel


# ------------------------------------------------------------------ the job

def _state_path():
    return os.path.join(config.home(), "episodes.json")


def run(cfg, backend=None, now=None, max_summaries=MAX_SUMMARIES, idle=IDLE):
    """Refresh exchanges for every grown transcript; summarise sessions that went quiet
    since they last changed. Safe to call every 15 minutes. -> counts."""
    now = time.time() if now is None else now
    state = json.load(open(_state_path())) if os.path.exists(_state_path()) else {}
    counts = {"exchanges": 0, "summarised": 0, "deferred": 0, "errors": 0}
    for path, harness in sources():
        st = os.stat(path)
        s = state.setdefault(path, {})
        if s.get("size") != st.st_size:
            got = write_exchanges(path, harness)
            s.update(size=st.st_size, key=got and got[0])
            counts["exchanges"] += bool(got)
        if not s.get("key") or s.get("summarised_size") == st.st_size or now - st.st_mtime < idle:
            continue
        try:
            got = write_exchanges(path, harness)
            if not got:  # excluded since it was last seen
                s["key"] = None
                continue
            key, cwd, parts = got
            segs = segments([t for _, t in parts])
            done = s.setdefault("segments", {})  # segment n -> hash of its text when summarised
            dated, i = [], 0
            for n, texts in segs:
                dated.append((n, parts[i:i + len(texts)]))
                i += len(texts)
            for n, seg in dated:
                h = hashlib.sha256("".join(t for _, t in seg).encode()).hexdigest()[:16]
                if done.get(str(n)) == h:
                    continue
                if counts["summarised"] >= max_summaries:
                    counts["deferred"] += 1
                    break
                backend = backend or llm.from_config()
                summarise(cfg, backend, key, cwd, n, seg, len(dated))
                done[str(n)] = h
                counts["summarised"] += 1
            else:
                s["summarised_size"] = st.st_size
        except Exception as e:  # one bad session must not stop the rest
            s["error"] = str(e)[:300]
            counts["errors"] += 1
        with open(_state_path() + ".tmp", "w") as f:
            json.dump(state, f, indent=1)
        os.replace(_state_path() + ".tmp", _state_path())
    with open(_state_path() + ".tmp", "w") as f:
        json.dump(state, f, indent=1)
    os.replace(_state_path() + ".tmp", _state_path())
    return counts
