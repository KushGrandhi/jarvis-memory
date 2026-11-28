"""Codex adapter and the minimal local runner (design §4.4, build step B7).

Codex has the same SessionStart/UserPromptSubmit events as Claude Code and adds
hook stdout as developer context, so the same `jarvis-context` command serves
both. Two Codex specifics, both proven in P4:
- hooks Codex hasn't trusted are skipped *silently*, so install also records each
  hook's current hash as trusted (it changes whenever the hook changes);
- the hook text is capped at ~2.5k tokens, which the context budget respects.
Codex sessions are mined by the transcript sweep, so no Stop hook is needed.
Needs a Codex with hooks (0.163 works; the 0.25 install does not).
"""
import json
import os
import re
import subprocess
import urllib.request

from . import client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTEXT = os.path.join(ROOT, "bin", "jarvis-context")


def _home(codex_home=None):
    return os.path.expanduser(codex_home or os.environ.get("CODEX_HOME") or "~/.codex")


def install(codex_bin="codex", codex_home=None, local_model=False):
    """Add Jarvis hooks to <codex_home>/hooks.json and trust them. -> trusted keys.
    local_model: paste full note text into prompts (8B models don't follow links)."""
    home = _home(codex_home)
    path = os.path.join(home, "hooks.json")
    data = json.load(open(path)) if os.path.exists(path) else {}
    hooks = data.setdefault("hooks", {})
    prompt_cmd = f"{CONTEXT} prompt" + (" --full-text" if local_model else "")
    ours = {"SessionStart": {"matcher": "startup|resume", "hooks": [{"type": "command", "command": f"{CONTEXT} session"}]},
            "UserPromptSubmit": {"hooks": [{"type": "command", "command": prompt_cmd}]}}
    for event, group in ours.items():
        groups = [g for g in hooks.get(event, []) if not any(CONTEXT in h.get("command", "") for h in g.get("hooks", []))]
        hooks[event] = groups + [group]
    os.makedirs(home, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=1)
    return trust(codex_bin, home)


def list_hooks(codex_bin, home):
    """Ask `codex app-server` (JSON-RPC over stdio) for hooks and their hashes."""
    p = subprocess.Popen([codex_bin, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, env=dict(os.environ, CODEX_HOME=home))
    try:
        for msg in ({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"clientInfo": {"name": "jarvis", "version": "0.1"}}},
                    {"jsonrpc": "2.0", "method": "initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "hooks/list", "params": {}}):
            p.stdin.write(json.dumps(msg) + "\n")
        p.stdin.flush()
        for line in p.stdout:
            o = json.loads(line)
            if o.get("id") == 2:
                return [h for d in o["result"]["data"] for h in d["hooks"]]
    finally:
        p.kill()
    return []


def trust(codex_bin, home):
    """Record the current hash of each Jarvis hook as trusted in config.toml."""
    mine = [h for h in list_hooks(codex_bin, home) if CONTEXT in (h.get("command") or "")]
    cfg = os.path.join(home, "config.toml")
    text = open(cfg).read() if os.path.exists(cfg) else ""
    for h in mine:
        header = f'[hooks.state."{h["key"]}"]'
        entry = f'{header}\ntrusted_hash = "{h["currentHash"]}"\n'
        if header in text:
            text = re.sub(re.escape(header) + r'\ntrusted_hash = "[^"]*"\n', lambda _: entry, text)
        else:
            text += ("" if text.endswith("\n") or not text else "\n") + "\n" + entry
    with open(cfg, "w") as f:
        f.write(text)
    return [h["key"] for h in mine]


def ask(question, model="gemma3:1b", cwd=None, ollama="http://localhost:11434"):
    """The minimal runner: any local model, no tools needed. Jarvis context goes
    in front of the question (proven with gemma3:1b, which has no tool calling)."""
    try:
        ctx = client.request("session", cwd=cwd) + client.request("prompt", cwd=cwd, prompt=question, full_text=True)
    except OSError:
        ctx = ""
    prompt = f"{ctx}\nUsing the background above where relevant, answer:\n{question}"
    body = json.dumps({"model": model, "prompt": prompt, "stream": False, "keep_alive": "10m"}).encode()
    req = urllib.request.Request(f"{ollama}/api/generate", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.load(resp)["response"]
