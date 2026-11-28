"""Harness adapters (design §4.4): wire Claude Code (and launchd) to Jarvis.

`jarvis install claude-code` backs up ~/.claude/settings.json, then:
- SessionStart -> jarvis-context session; UserPromptSubmit -> jarvis-context prompt
  (replacing the v1 brain.py hook);
- PostToolUse(Write|Edit|MultiEdit) -> commit Claude's vault writes at once;
- Stop -> queue the transcript for mining (if hooks/stop.py exists);
- auto memory off: its MEMORY.md would be an unguarded, uncapped second core;
- deny Write/Edit to ~/.jarvis (ledger, blobs) as a speed bump for agents;
- keep transcripts a year so they're captured before Claude Code prunes them.
`jarvis uninstall claude-code` restores the backup.
"""
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS = os.path.expanduser("~/.claude/settings.json")
MARK = "jarvis"  # every hook command we add contains this, so we can find our own
LAUNCH_AGENTS = os.path.expanduser("~/Library/LaunchAgents")


def _cmd(*parts):
    return " ".join(parts)


def claude_hooks(py):
    hooks = {
        "SessionStart": [{"matcher": "startup|resume|clear|compact", "hooks": [
            {"type": "command", "command": _cmd(os.path.join(ROOT, "bin", "jarvis-context"), "session"), "timeout": 5}]}],
        "UserPromptSubmit": [{"hooks": [
            {"type": "command", "command": _cmd(os.path.join(ROOT, "bin", "jarvis-context"), "prompt"), "timeout": 5}]}],
        "PostToolUse": [{"matcher": "Write|Edit|MultiEdit", "hooks": [
            {"type": "command", "command": _cmd(py, os.path.join(ROOT, "hooks", "post_tool_use.py")), "timeout": 30}]}],
    }
    stop = os.path.join(ROOT, "hooks", "stop.py")
    if os.path.exists(stop):
        hooks["Stop"] = [{"hooks": [{"type": "command", "command": _cmd(py, stop), "timeout": 30}]}]
    return hooks


def _is_old_brain(h):
    return ".brain/brain.py" in h.get("command", "")


def _ours(h):
    return MARK in h.get("command", "").lower()


DENY = ("Write(~/.jarvis/**)", "Edit(~/.jarvis/**)")
OWNED_KEYS = ("autoMemoryEnabled", "autoMemoryDirectory", "cleanupPeriodDays")
STATE = os.path.expanduser("~/.jarvis/install-state.json")


def _strip(hooks, drop):
    for event, groups in list(hooks.items()):
        for g in groups:
            g["hooks"] = [h for h in g.get("hooks", []) if not drop(h)]
        hooks[event] = [g for g in groups if g["hooks"]]
        if not hooks[event]:
            del hooks[event]


def _write(s):
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=2)
        f.write("\n")
    os.replace(tmp, SETTINGS)


def install_claude_code(py=sys.executable):
    s = json.load(open(SETTINGS)) if os.path.exists(SETTINGS) else {}
    if os.path.exists(SETTINGS):
        shutil.copy(SETTINGS, SETTINGS + f".pre-jarvis-{int(time.time())}")  # a dated copy, never overwritten
    if not os.path.exists(STATE):  # remember what we change, so uninstall can put back only that
        old = [h for groups in s.get("hooks", {}).values() for g in groups for h in g.get("hooks", [])
               if _is_old_brain(h)]
        events = {e for e, groups in s.get("hooks", {}).items() for g in groups for h in g.get("hooks", [])
                  if _is_old_brain(h)}
        mcp = subprocess.run(["claude", "mcp", "get", "brain"], capture_output=True, text=True).stdout
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE, "w") as f:
            json.dump({"keys": {k: s[k] for k in OWNED_KEYS if k in s},
                       "brain_hooks": [[e, h] for e in sorted(events) for h in old], "brain_mcp": mcp}, f, indent=2)
    hooks = s.setdefault("hooks", {})
    _strip(hooks, lambda h: _is_old_brain(h) or _ours(h))
    for event, groups in claude_hooks(py).items():
        hooks.setdefault(event, []).extend(groups)
    s["autoMemoryEnabled"] = False
    s.pop("autoMemoryDirectory", None)
    s["cleanupPeriodDays"] = max(int(s.get("cleanupPeriodDays", 30)), 365)
    deny = s.setdefault("permissions", {}).setdefault("deny", [])
    deny += [r for r in DENY if r not in deny]
    _write(s)
    # the v1 `brain` MCP server would be a second, unguarded index
    subprocess.run(["claude", "mcp", "remove", "brain", "-s", "user"], capture_output=True)
    return SETTINGS


def uninstall_claude_code():
    """Remove only what install added and put back what it changed; any other edits
    made since install are kept."""
    s = json.load(open(SETTINGS)) if os.path.exists(SETTINGS) else {}
    state = json.load(open(STATE)) if os.path.exists(STATE) else {"keys": {}, "brain_hooks": []}
    hooks = s.setdefault("hooks", {})
    _strip(hooks, _ours)
    for event, h in state.get("brain_hooks", []):
        hooks.setdefault(event, []).append({"hooks": [h]})
    if not hooks:
        s.pop("hooks")
    for k in OWNED_KEYS:
        s.pop(k, None)
        if k in state["keys"]:
            s[k] = state["keys"][k]
    perms = s.get("permissions", {})
    perms["deny"] = [r for r in perms.get("deny", []) if r not in DENY]
    if not perms["deny"]:
        perms.pop("deny")
    if not perms:
        s.pop("permissions", None)
    _write(s)
    if os.path.exists(STATE):
        os.remove(STATE)
    return SETTINGS, ("re-add the brain MCP server if you want it back:\n" + state["brain_mcp"]) if state.get("brain_mcp") else ""


def launchd_plist(label, args, interval=None, keep_alive=False):
    """A per-user LaunchAgent. launchd gives jobs a bare environment, so PATH and
    HOME are set explicitly (claude, git and ollama must be reachable)."""
    home = os.path.expanduser("~")
    log = os.path.join(home, ".jarvis", "logs", f"{label}.log")
    p = {"Label": label, "ProgramArguments": args, "RunAtLoad": True,
         "EnvironmentVariables": {"HOME": home, "PATH": f"{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
         "StandardOutPath": log, "StandardErrorPath": log}
    if interval:
        p["StartInterval"] = interval
    if keep_alive:
        p["KeepAlive"] = True
    return p


def install_launchd(jobs):
    """jobs: [(label, args, interval, keep_alive)] -> plist paths (loaded)."""
    os.makedirs(LAUNCH_AGENTS, exist_ok=True)
    os.makedirs(os.path.expanduser("~/.jarvis/logs"), exist_ok=True)
    paths = []
    for label, args, interval, keep_alive in jobs:
        path = os.path.join(LAUNCH_AGENTS, f"{label}.plist")
        subprocess.run(["launchctl", "unload", path], capture_output=True)
        with open(path, "wb") as f:
            plistlib.dump(launchd_plist(label, args, interval, keep_alive), f)
        subprocess.run(["launchctl", "load", path], check=True)
        paths.append(path)
    return paths


def uninstall_launchd(labels):
    for label in labels:
        path = os.path.join(LAUNCH_AGENTS, f"{label}.plist")
        subprocess.run(["launchctl", "unload", path], capture_output=True)
        if os.path.exists(path):
            os.remove(path)
