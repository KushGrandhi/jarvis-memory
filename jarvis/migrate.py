"""One-off migration of v1 notes (Claude Code auto-memory format) to the Jarvis format.

A spec names, per note, whether it is a rule or core and which Kush-typed transcript
entries back it. Transcripts are copied into blobs and cited by digest, so the guard
verifies every flag the same way it verifies the curator's. Notes not in the spec
keep their content and become plain facts.
"""
import json
import os

from . import blobs, committer, notes


def _transcript(session_id):
    root = os.path.expanduser("~/.claude/projects")
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d, f"{session_id}.jsonl")
        if os.path.exists(p):
            return p
    raise FileNotFoundError(f"no transcript for session {session_id}")


def run(cfg, spec_path, notes_dir="Claude/home"):
    spec = json.load(open(spec_path))
    digests = {}  # session -> blob digest (one snapshot per session)
    with committer.lock(cfg.vault):
        folder = os.path.join(cfg.vault, notes_dir)
        for fname in sorted(os.listdir(folder)):
            if not fname.endswith(".md") or fname == "MEMORY.md":
                continue
            path = os.path.join(folder, fname)
            text = open(path, encoding="utf-8").read()
            m = notes.meta(text)
            if not m or "name" not in m:
                continue
            entry = spec.get(m["name"], {})
            sources = []
            for sess, eid in entry.get("sources", []):
                if sess not in digests:
                    digests[sess] = blobs.put(cfg.blobs, _transcript(sess))
                sources.append(f"sha256:{digests[sess]}#{eid}")
            _, body, _ = notes.split(text)
            new = notes.render(m["name"], m.get("description", ""), body,
                               rule=entry.get("rule", False), core=entry.get("core", False),
                               scope=entry.get("scope"), sources=sources)
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
        return committer.commit(cfg, actor="migrate", locked=True,
                                reason=f"v1 notes to Jarvis format ({os.path.basename(spec_path)})")
