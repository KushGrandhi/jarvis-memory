"""Decision logs (memory-model design B3m: "then vs now"). One consolidation pass reads the
"Decisions and preferences" sections of every episode note, groups them by topic and
writes one note per topic in Claude/decisions/:

    # Memory delivery to Claude Code
    **Current (as of 2026-10-17):** hooks + one CLI; MCP only as an optional extra
    ## History
    - ~~2026-10-17: MCP is the harness-neutral contract~~ → replaced 2026-10-17: ...
    - 2026-10-17: hooks + CLI, because MCP needs the model to call a tool ([[episode]])

The struck-through lines keep what Kush believed *then*; the current line says what holds
*now*; the links to episodes put every decision in the graph. Rebuilt from all episode
notes each run (cheap: it reads only the short decision sections), so it never drifts.
"""
import json
import os
import re

from . import committer, index, llm, notes
from .scrub import scrub

DECISIONS_DIR = "Claude/decisions"
MAX_INPUT = 60000  # chars of decision lines per model call

PROMPT = """Below are decisions and stated preferences from Kush's past working sessions, \
each tagged [E<n>] with its date and episode. Group them into TOPICS (a topic is one \
question that got decided, e.g. "where Jarvis memory lives", "which model mines sessions"). \
Only make a topic when it is about a choice or preference; skip one-off task steps.

For each topic, order its decisions by date and decide which one holds NOW. A later \
decision on the same question replaces an earlier one; mark the earlier one "replaced". \
Keep reasons only when the entry states them; never invent a reason.

Return JSON:
{{"topics": [{{"slug": "kebab-case-topic", "title": "Short topic title",
  "current": "what holds now, one sentence",
  "history": [{{"date": "YYYY-MM-DD", "decision": "...", "reason": "... or empty",
               "status": "current|replaced|still-valid", "entries": ["E3"]}}]}}]}}

ENTRIES:
{entries}"""


def _section(body, title):
    m = re.search(rf"^## {re.escape(title)}\s*$(.*?)(?=^## |\Z)", body, re.M | re.S)
    return m.group(1).strip() if m else ""


def entries(vault, episode_dirs=index.EPISODE_DIRS):
    """[(id, date, episode name, decision text)] from every episode note's decisions."""
    out = []
    for d in episode_dirs:
        base = os.path.join(vault, d)
        if not os.path.isdir(base):
            continue
        for f in sorted(os.listdir(base)):
            if not f.endswith(".md"):
                continue
            text = open(os.path.join(base, f), encoding="utf-8").read()
            body = notes.split(text)[1]
            dec = _section(body, "Decisions and preferences")
            date = (re.search(r"date: (\d{4}-\d{2}-\d{2})", body) or [None, ""])[1]
            if dec and not re.match(r"(?i)^-?\s*(none|no decisions)", dec):
                out.append((f"E{len(out) + 1}", date, f[:-3], dec))
    return out


def topics(backend, ents):
    """Ask the backend to group decision entries into topics with a timeline."""
    blocks, cur = [], ""
    for eid, date, ep, text in ents:
        piece = f"[{eid}] {date} (episode {ep}):\n{text}\n\n"
        if cur and len(cur) + len(piece) > MAX_INPUT:
            blocks.append(cur)
            cur = ""
        cur += piece
    if cur:
        blocks.append(cur)
    out = []
    for b in blocks:
        try:
            obj = llm.parse_json(backend.complete(PROMPT.format(entries=b))) or {}
        except ValueError:  # no JSON in the answer: this block yields no topics
            obj = {}
        out += [t for t in obj.get("topics", []) if isinstance(t, dict) and t.get("slug") and t.get("history")]
    return out


def render(topic, ents_by_id):
    """One decision note: current state, then the dated history, replaced lines struck."""
    hist = sorted((h for h in topic["history"] if isinstance(h, dict)), key=lambda h: str(h.get("date", "")))
    current = scrub(str(topic.get("current", "")).strip())[0]
    as_of = hist[-1].get("date", "") if hist else ""
    lines = [f"# {topic['title']}", "", f"**Current (as of {as_of}):** {current}", "", "## History"]
    for i, h in enumerate(hist):
        eps = sorted({ents_by_id[e][2] for e in h.get("entries", []) if e in ents_by_id})
        link = (" (" + ", ".join(f"[[{e}]]" for e in eps) + ")") if eps else ""
        why = f", because {h['reason'].rstrip('.')}" if h.get("reason") else ""
        text = scrub(f"{h.get('date', '')}: {h.get('decision', '').rstrip('.')}{why}")[0]
        if h.get("status") == "replaced":
            later = next((x for x in hist[i + 1:] if x.get("status") != "replaced"), None)
            nxt = f" → replaced {later.get('date', '')}" if later else " → replaced"
            lines.append(f"- ~~{text}~~{nxt}{link}")
        else:
            lines.append(f"- {text}{link}")
    return "\n".join(lines) + "\n"


def write(vault, tops, ents, out_dir=DECISIONS_DIR):
    """Write one note per topic; drop notes for topics that no longer exist. -> rel paths."""
    by_id = {e[0]: e for e in ents}
    base = os.path.join(vault, out_dir)
    os.makedirs(base, exist_ok=True)
    written = []
    for t in tops:
        slug = re.sub(r"[^a-z0-9-]+", "-", str(t["slug"]).lower()).strip("-")[:60] or "topic"
        body = render(t, by_id)
        desc = json.dumps(f"{t['title']}: {scrub(str(t.get('current', '')))[0]}", ensure_ascii=False)
        text = f"---\nname: decision-{slug}\ndescription: {desc}\n---\n\n{body}"
        rel = os.path.join(out_dir, slug + ".md")
        with open(os.path.join(vault, rel) + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(os.path.join(vault, rel) + ".tmp", os.path.join(vault, rel))
        written.append(rel)
    for f in os.listdir(base):  # topics that disappeared on this rebuild
        rel = os.path.join(out_dir, f)
        if f.endswith(".md") and rel not in written:
            os.remove(os.path.join(vault, rel))
            written.append(rel)
    return written


def run(cfg, backend=None):
    """Rebuild the decision logs from the vault's episode notes and commit them."""
    ents = entries(cfg.vault)
    if not ents:
        return {"topics": 0}
    backend = backend or llm.from_config()
    tops = topics(backend, ents)
    if not tops:  # a failed or empty answer must not wipe the existing logs
        return {"topics": 0, "kept": True}
    with committer.lock(cfg.vault):
        paths = write(cfg.vault, tops, ents)
        committer.commit(cfg, actor="curator", paths=paths, locked=True, model=getattr(backend, "name", "llm"),
                         reason=f"decision logs rebuilt from {len(ents)} episode decision sections")
    return {"topics": len(tops), "entries": len(ents)}
