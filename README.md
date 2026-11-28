# Jarvis (server)

Kush's personal memory layer: it learns from Claude Code and Codex sessions, keeps what it learns
as markdown notes in a git vault, and hands each new session the memory that matters. This repo
is the server; devices run [jarvis-edge](https://github.com/KushGrandhi/jarvis-edge).

## How it works

One Jarvis server holds the memory. Every harness reads from it before the model answers and
writes its sessions back so the miner can learn from them. Today the server runs on a Mac, and
opencode runs on a second machine reached over Tailscale.

**[Interactive version](https://aurora.kgai.pro/v/2gwotucik8qoakzc_ae342ada31805de4041906e63522f34d)**: pick a loop and point at a step to see which parts it uses.

```mermaid
flowchart LR
  subgraph MAC["Mac (Jarvis server)"]
    CC["Claude Code"] --> HOOKS["Session hooks<br/>(jarvis-edge)"]
    SERVER["Jarvis server :8765<br/>/v1/context · /v1/search · /mcp · upload"]
    VAULT[("Memory vault<br/>markdown notes + index")]
    MINER["Miner<br/>sessions → notes"]
    SERVER <--> VAULT
    SERVER -- queued sessions --> MINER
    MINER -- new notes --> VAULT
  end
  subgraph ANCHOR["Second machine"]
    OC["opencode"] --> PLUGIN["jarvis-memory plugin"]
    OC -- saves chats --> OCDB[("opencode.db")]
    OCDB -- read-only, every 5 min --> EDGE["jarvis-edge"]
    GW["LLM gateway"]
  end
  HOOKS -- "context in, transcript out" --> SERVER
  PLUGIN -- "/v1/context" --> SERVER
  OC -. "MCP search_memory" .-> SERVER
  EDGE -- upload --> SERVER
  SERVER -. "rerank explicit searches" .-> GW
```

**Read: memory into every chat**
1. A session starts. The Claude Code hook or the opencode plugin asks the server for context: your
   rules, core notes and the project's notes.
2. On every message the server runs a fast search and sends only relevant hits (often none).
3. If the server doesn't answer within 2.5 to 4 seconds, the chat goes on without memory.
4. Explicit searches (`search_memory`, `/v1/search`, `jarvis search`) get an LLM rerank when
   `config.json` has a `rerank` section.

**Write: chats back into memory**
1. Claude Code uploads each transcript when the session ends. For opencode, jarvis-edge reads
   `opencode.db` every 5 minutes and uploads new messages.
2. Uploads wait in the edge's spool while the server is unreachable.
3. The miner turns each session into notes. Claude Code and Codex sessions can produce facts and
   rules. opencode can't prove the user typed a message, so its sessions only produce facts, marked
   "Unverified (opencode)".

## Run a server

```
git clone https://github.com/KushGrandhi/jarvis-memory && cd jarvis-memory
./setup-server --vault ~/vault --host <this machine's tailnet IP> --hub
```

It builds a virtualenv in `~/.jarvis`, writes the config (Haiku through the `claude` CLI, local
`qwen3:8b` as a facts-only fallback), makes the vault a git repo, creates the guarded hub, and
installs a launchd job (macOS) or systemd user unit (Linux) that keeps `jarvis serve-http` running.
`jarvis service status` shows whether it's up. On macOS, a vault under ~/Documents needs Full Disk
Access for the venv's Python (status tells you which binary).

Then for each device:

```
~/.jarvis/venv/bin/python bin/jarvis token add <device-name>      # printed once
# on the device:
git clone https://github.com/KushGrandhi/jarvis-edge && cd jarvis-edge
./install http://<server>:8765 <token-file> <device-name>
```

`jarvis token revoke <device> [--purge]` locks a device out (and undoes what it contributed).

## Run a replica (offline copy, read-only)

```
./setup-server --replica --vault ~/jarvis-replica --hub-url <hub git url> \
               --server-url http://<server>:8765 --server-token-file <server's machine token>
```

Point the device's edge at it with `"replica": "http://127.0.0.1:8766"` in `~/.jarvis-edge/config.json`.

## Design and tests

- `hosted-design.md`: the architecture (ports and adapters, edge API v1, trust rules, hub, replica).
- `spec/openapi-v1.json`: the edge API contract; `spec/privacy-fixtures.json`: the privacy filter's golden cases.
- `.venv/bin/python -m pytest` (server deps installed).
