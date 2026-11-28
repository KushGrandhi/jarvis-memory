"""Pure text rules for what the model sees: filler and system-text detection, titles,
episode keys. No I/O (hosted-design step 3)."""
import os
import re

from . import notes


def in_project(folder, cwd, home):
    """The memory's project folder is cwd or below it. A parent folder or the home folder
    is not a project: everything sits under it. `home` is the requesting device's home."""
    if not folder or not cwd or (home and cwd.rstrip("/") == home.rstrip("/")):
        return False
    return (folder.rstrip("/") + "/").startswith(cwd.rstrip("/") + "/")


def _safe(text):
    """Note text must not be able to close the wrapper it is shown in."""
    return re.sub(r"</?\s*jarvis-memory", lambda m: m.group(0).replace("<", "‹"), text)


def _project_of(text):
    m = re.search(r"project folder: (\S+)", text[:600]) or re.search(r"cwd (.+?)\)\n", text[:600])
    return m.group(1).strip() if m else ""


def _session_key(rel):
    """Episode notes and raw exchanges of one session share a key, e.g. codex-019c0ff6."""
    m = re.search(r"((?:claude|codex)-[0-9a-f]{8})", rel)
    return m.group(1) if m else rel


def _date_of(rel):
    m = re.search(r"(\d{4}-\d{2}-\d{2})", os.path.basename(rel))
    return m.group(1) if m else ""


# Conversational filler: "ok makes sense, lets do the next steps" carries nothing to look
# up, but vector search always finds *something* (0.48 distance, as close as real hits).
FILLER = set("""ok okay yes yeah yep no nope sure cool fine great good nice thanks thank please pls
lets let's go do done it its this that these those the a an and or but so then now next step steps
makes make sense sounds right alright continue proceed start stop wait hmm hey hi hello bro buss
what whats how why when where which who can could would should will just also too more again
me my you your we our us them they he him his she her i im i'm ill i'll dont don't do does did
is are was were be been am have has had get got go going gonna want need think know see look
with for from about into onto over under of to in on at by as up down out off""".split())


# Text the harness submits on its own (background-task notices, agent hand-backs, shell
# echoes) reaches UserPromptSubmit like a typed prompt. Kush didn't type it: look nothing up.
SYSTEM_PREFIXES = ("<task-notification", "<system-reminder", "[SYSTEM NOTIFICATION", "<agent-message",
                   "Another Claude session sent a message", "<bash-input", "<bash-stdout", "<bash-stderr",
                   "<local-command", "<command-name", "<command-message", "<user-prompt-submit-hook")


def is_system_text(prompt):
    return prompt.lstrip().startswith(SYSTEM_PREFIXES)


def content_words(prompt):
    return [w for w in re.findall(r"[a-z0-9][a-z0-9_.-]{2,}", prompt.lower()) if w not in FILLER]


def _words5(text):
    return {w for w in re.findall(r"[a-z0-9][a-z0-9_.-]{4,}", text.lower()) if w not in FILLER}


def _title(text):
    """Episode: its title line. Raw exchange: the start of what Kush typed."""
    for line in notes.split(text)[1].splitlines() if text.startswith("---") else text.splitlines():
        if line.startswith("# ") and not line.startswith("# Session "):
            return line[2:].strip()
    m = re.search(r"^## Kush [^\n]*\n(.+)", text, re.M)
    return (m.group(1).strip()[:100] if m else "")


