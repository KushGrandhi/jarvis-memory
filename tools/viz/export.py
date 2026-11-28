"""Read-only export of Jarvis state for the aurora visualizer.

Reads the live index (read-only), the vault, its git history and Claude Code transcripts
(for what the prompt hook injected). Writes ndjson files to OUT. Changes nothing in Jarvis.
Run: ~/.jarvis/venv/bin/python tools/viz/export.py && python3 tools/viz/build.py [--hosted]
"""
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # the Jarvis repo
sys.path.insert(0, REPO)
from jarvis import config, notes  # noqa: E402
from jarvis.adapters.fs import LocalBlobStore  # noqa: E402
from jarvis.core import sources as source_rules  # noqa: E402

OUT = os.environ.get("JARVIS_VIZ_OUT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(OUT, exist_ok=True)
cfg = config.load()
vault = cfg.vault
db = sqlite3.connect("file:" + os.path.join(config.home(), "index.db") + "?mode=ro", uri=True)


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def dump(name, rows):
    with open(os.path.join(OUT, name + ".ndjson"), "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(name, len(rows))


# ---- notes: one row per indexed file
rows = []
chunk_text = {}
for path, text in db.execute("SELECT path, group_concat(text, '\n\n') FROM "
                             "(SELECT path, text FROM chunks ORDER BY path, ord) GROUP BY path"):
    chunk_text[path] = text or ""
for path, name, kind, scope, rule, core, active, desc, mtime in db.execute(
        "SELECT path, name, kind, scope, rule, core, active, description, mtime FROM notes"):
    is_tx = path.startswith("transcripts/")
    meta, body, quote, sources, superseded = {}, chunk_text.get(path, ""), "", 0, None
    if not is_tx:
        try:
            raw = open(os.path.join(vault, path), encoding="utf-8", errors="replace").read()
            meta = notes.meta(raw) or {}
            body = raw.split("\n---", 2)[-1].strip() if raw.startswith("---") else raw
            sources = len(meta.get("sources") or [])
            superseded = meta.get("superseded_by")
            quote = source_rules.quote(raw, LocalBlobStore(cfg.blobs).typed_index, limit=400) if sources else ""
        except OSError:
            pass
    role = ("core rule" if rule else "core") if core else "rule" if rule else (
        "fact" if kind == "note" else kind)
    rows.append({"path": path, "name": name or os.path.basename(path)[:-3], "kind": kind, "role": role,
                 "scope": scope or "global", "active": bool(active), "description": desc or "",
                 "body": body[:6000], "quote": quote, "sources": sources, "superseded_by": superseded,
                 "folder": os.path.dirname(path), "updated": iso(mtime),
                 "chars": len(body)})
dump("notes", rows)
names = {r["name"]: r["path"] for r in rows}

# ---- links between notes ([[name]] resolved to a path where possible)
links = []
for src, dst in db.execute("SELECT src, dst FROM links"):
    d = dst.strip().strip('"')
    links.append({"src": src, "dst_name": d, "dst": names.get(d) or names.get(os.path.basename(d).removesuffix(".md"))})
dump("links", [l for l in links if l["dst"]])

# ---- chunks: the searchable pieces (for the search playground)
dump("chunks", [{"path": p, "ord": o, "heading": h or "", "text": t or ""}
                for p, o, h, t in db.execute("SELECT path, ord, heading, text FROM chunks")])

# ---- injections: what the hooks put into Claude's context, from Claude Code transcripts
def resolve(header):
    """A hit header -> the note path it names, or None for headings inside a hit's text."""
    m = re.search(r"((?:/|transcripts/|Claude/)[^\s>]*?\.md)", header)
    if m:
        p = m.group(1)
        p = os.path.relpath(p, vault) if p.startswith(vault) else re.sub(r"^.*/\.jarvis/derived/", "", p)
        return p
    m = re.match(r"^([\w-]+) \((?:core rule|core|rule)[^)]*\)$", header.strip())
    return names.get(m.group(1)) if m else None


inj = []
HDR = re.compile(r"^#{2,3} (.+?)(?: > .*)?$", re.M)
for f in glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl")):
    project = os.path.basename(os.path.dirname(f))
    last_prompt = {}
    lines = open(f, errors="replace").read().splitlines()
    for line in lines:
        if '"user"' in line and '"type"' in line:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") == "user" and isinstance(d.get("message", {}).get("content"), str):
                last_prompt[d.get("sessionId")] = d["message"]["content"]
            continue
        if "jarvis-memory" not in line or "hook_success" not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        a = d.get("attachment") or {}
        content = a.get("content") or ""
        if "<jarvis-memory" not in content:
            continue
        event = a.get("hookEvent") or a.get("hookName")
        hits = [t for t in (resolve(h) for h in HDR.findall(content)) if t]
        hits = list(dict.fromkeys(hits))
        inj.append({"session": d.get("sessionId"), "project": project.replace("-Users-kush-", "~/").replace("-", "/"),
                    "ts": d.get("timestamp"), "event": event,
                    "prompt": "" if event == "SessionStart" else (last_prompt.get(d.get("sessionId")) or "")[:400],
                    "chars": len(content), "n_hits": len(hits), "hits": hits[:20]})
# the prompt a UserPromptSubmit hook answers is the user line logged right after it: pair by order
inj.sort(key=lambda r: (r["session"] or "", r["ts"] or ""))
for i, r in enumerate(inj):
    r["inj"] = i
dump("injections", inj)
hits = []
for i, r in enumerate(inj):
    for rank, h in enumerate(r["hits"], 1):
        hits.append({"inj": i, "session": r["session"], "ts": r["ts"], "event": r["event"],
                     "rank": rank, "target": h})
dump("injection_hits", hits)

# ---- history: the vault's git log (every Jarvis write is a commit with Actor/Reason/Guard)
log = subprocess.run(["git", "-C", vault, "log", "--format=\x1e%H\x1f%aI\x1f%s\x1f%b", "--name-status"],
                     capture_output=True, text=True).stdout
hist, changes = [], []
for rec in log.split("\x1e")[1:]:
    head, _, files = rec.partition("\n\n") if "\x1f" in rec else (rec, "", "")
    parts = rec.split("\x1f")
    if len(parts) < 4:
        continue
    sha, when, subject, rest = parts[0], parts[1], parts[2], parts[3]
    body, _, names_status = rest.partition("\n\n\n") if "\n\n\n" in rest else (rest, "", "")
    fields = dict(re.findall(r"^(Actor|Session|Model|Reason|Guard): (.*)$", body, re.M))
    fs = [ln.split("\t") for ln in (names_status or rest).splitlines() if re.match(r"^[AMDR]\d*\t", ln)]
    hist.append({"sha": sha[:8], "ts": when, "subject": subject, "actor": fields.get("Actor", "?"),
                 "reason": fields.get("Reason", ""), "guard": fields.get("Guard", ""),
                 "session": fields.get("Session", ""), "n_files": len(fs)})
    for f in fs:
        changes.append({"sha": sha[:8], "ts": when, "status": f[0][0], "path": f[-1],
                        "actor": fields.get("Actor", "?")})
dump("history", hist)
dump("changes", changes)
