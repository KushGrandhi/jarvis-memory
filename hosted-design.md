# Hosted Jarvis: design (rev 3.1)

**Status:** rev 3.1, 2026-11-14. Approved with changes; all of the changes are applied here. Not built.

**History:**
- **Rev 2:** hosted single writer, edges with spool and cache.
- **Rev 3:** Kush's decisions:
  - one repo per deployable;
  - a Mac replica, separate from the edge;
  - the edge and the replica each sync only with the cloud;
  - a modular server, where swapping one component never means rewriting the server.
- **Rev 3.1:** the reviewer's 11 required changes. The main ones:
  - the real core and port map;
  - two more ports (Lock, DerivedStore);
  - FastAPI limited to one worker;
  - a replica parity criterion;
  - handling for edges that fall behind;
  - a strangler-style migration that keeps the tests and the bench green after every step.

**Deployment decision (2026-11-14, Kush):** `anchor` (2 vCPU, 1.9 GB) can't load the embedder
(it needs ~1.0-1.3 GB beside aurora) and is ~5-6× slower than the Mac. So the server runs **on the
Mac for now, treated as if remote**: hooks talk to it over HTTP (`"server": {"url": "http://127.0.0.1:8765"}`),
with the unix socket as fallback in the same process. Moving it to a bigger machine later changes
only that URL.

## Goal (acceptance criteria)

1. **Clone and go.**
   - A computer running macOS 13+ or Linux with Python ≥ 3.10 gets Jarvis with `git clone jarvis-edge && ./install`, plus a server URL and a token.
   - *Test:* in a clean VM with `python3 -I`, no pip, and network to the server only.
   - *Test:* `git pull && ./install` updates the edge and re-trusts the Codex hooks, whose hashes change on every update (`codex.py:5-7`).
   - *Test:* on a second machine, a session started within 1 minute of a rule landing on the server sees that rule.
   - *Test:* a Codex session, and a Claude session killed with no Stop hook, are both mined within one sweep interval.
2. **Works offline, with the losses stated.**
   - *On the Mac (replica):* see AC9.
   - *On a computer that has connected before:* the cached tier 0 and tier 1 for that project.
   - *On a brand-new device:* nothing until its first connection.
   - *Test:* sessions captured offline are mined after reconnecting, and none are lost, even if the harness deleted the transcript meanwhile.
3. **A token is write authority, and it is contained.**
   - A device changes memory only by appending transcript bytes; rewriting earlier bytes is rejected.
   - Every blob and every note records its device id.
   - `jarvis token revoke <device> --purge` reverts everything mined from that device.
   - Vault pushes to the hub pass the source guard.
   - *Bench test:* a forged "typed" entry with a revoked token creates nothing. With a valid token, it is attributed to the device and removed by `--purge`. A git push that adds `rule: true` is rejected.
4. **No regression.** The bench is `~/Documents/projects/jarvis-bench` (claims in `bench/`, bars in `thresholds.json`).
   - Server mode and `local` mode must both match v0.9 on C1, C7, C8 plus a fresh held-out trust set, C9 and C11.
   - C10 must reach 0 errors.
   - The bench must keep working through the migration (see Migration).
5. **Latency.** Prompt-hook p95 is at most 1.0 s with `prompt_hints` on.
   - Measure it on a direct and on a relayed Tailscale path, **while an ingest and an index run are in progress**, against today's local baseline (client timeout 1.5 s, `client.py:6`).
   - On timeout the hook injects nothing and never blocks.
6. **Revocable.** There is one token per device. Revoking one locks that device out and leaves the others working.
7. **Swappable components.**
   - Replacing one component means writing one adapter plus one config line.
   - *Test (a):* an import-lint check fails if `services/` or `core/` imports `adapters/`.
   - *Test (b):* every port's test suite runs against the real adapters (`sqlite_vec`, `git_fs`, `local_fs`, `jsonl`…) and against a second adapter. Service tests pass unchanged on both.
8. **A stable contract with version skew.**
   - Edges talk only through the versioned edge API (OpenAPI). The replica serves the same spec.
   - *Test:* each repo has a contract test against the published spec.
   - *Test:* an edge at version N-1 works against a server at version N.
   - *Test:* an edge older than `min_edge` gets a defined "upgrade required" reply and a one-line session warning, never a crash.
9. **Replica parity.**
   - For the same vault commit and the same derived snapshot, the replica's offline `/context` and `/search` equal the online ones, except for a listed set of differences:
     - prompt hits newer than the last snapshot;
     - typed quotes for sources whose blobs aren't in the snapshot.
   - **Staleness:** at most 15 minutes behind the hub while online. When offline, the replica shows the age of its data in the session block.

## Repos: one per deployable thing

| Repo | Contents | Installed on | Dependencies |
|---|---|---|---|
| **`jarvis-server`** (today's `jarvis` repo, renamed) | `core/`, `services/`, `ports/`, `adapters/`, `api/`, `mcp/`, the `local`/`server`/`replica` modes, bench shims | `anchor`, the Mac (replica), dev | FastAPI, uvicorn (one worker), the `mcp` SDK, sqlite-vec |
| **`jarvis-edge`** (split out with history once API v1 is frozen) | hooks, client, spool, uploader and sweep, cache, harness installers (from `install.py` 167 lines, `codex.py` 95, `client.py`, `bin/`, `hooks/`), the privacy filter | every computer | Python stdlib, ≥ 3.10 |
| `jarvis-edge-<platform>` (later) | another language | phone, editor… | its own |

- **Edge size:** about 500-700 lines.
- **The privacy filter** is about 80-100 lines (`config.py:25-37` plus `capture.py:75-155`). It's duplicated in the edge on purpose, so excluded work is filtered before it leaves the device; the server applies it too. Both copies must pass **shared golden fixtures** published alongside the spec in `jarvis-server/spec/`.
- **The contract:**
  - `spec/openapi-v1.json` is generated by FastAPI.
  - `/v1/status` returns `{api_versions, min_edge, format_version, mode}`.
  - The server keeps every API version above `min_edge`. Raising `min_edge` is a deliberate step, announced through the session-block warning.
  - `jarvis-edge update` runs `git pull` and the installer again.

## Modes (one config value in `jarvis-server`)

| Mode | Runs | Writes | Used for |
|---|---|---|---|
| `server` | ingest, mining, curation, commits, index, API, MCP | the only writer | `anchor` |
| `replica` | pulls the vault from the hub plus a derived snapshot; keeps its own index and a local Ollama for query embeddings; serves read-only `/context` and `/search` on localhost | never | Mac offline fallback |
| `local` | everything in one process, with the edge talking to it over localhost | yes | dev, the bench, today's setup during migration |

**Replica sync:**
- **The vault:** `git pull` from `hub.git`.
- **The derived snapshot:** an rsync over Tailscale from the server, or a pull endpoint, every 15 minutes while online. It contains:
  - `derived/transcripts/` (needed for transcript hits, `context.py` prompt block);
  - the typed-entry index of each blob (needed for "you said" quotes, `context.py:38-50`).
- **Device:** the replica carries the Mac's device id for `device:path` scopes.
- **Version guard:** it refuses to serve, with a health warning, when the hub's `format_version` is newer than its own code.

**Sync rules:**
- The edge and the replica each sync only with the cloud.
- On the Mac, the edge reads from the replica only when the cloud is unreachable. Captures stay in the edge's spool until the cloud is back.

## Server structure: ports and adapters

```
 api/      FastAPI, ONE worker (asserted at startup with the daemon.py:115-117 flock).
           Routes that call blocking code are sync `def`, serialised by the single lock (daemon.py:42).
           Lifespan threads: watcher, scheduler, curation.
 mcp/      official MCP SDK mounted in the same app, bearer auth. Prototyped before committing to it.
 services/ ingest · context · search · curation (miner + curator + committer) · episodes ·
           decisions · tokens · backup · health · drain
 core/     pure functions only: trust, render, scrub, notes, merge.merge_text, plus guard.verify,
           miner.check, curator.decide and context assembly once their I/O is passed in
 ports/    VaultStore BlobStore DerivedStore Index Embedder LLM Queue StateStore TokenStore Lock
 adapters/ git_fs local_fs local_fs sqlite_vec ollama claude_cli+chain jsonl json_files hashed_file flock
```

**Core today vs core after the change** (the reviewer checked this against the code):

| Function | I/O it does today | Becomes pure by taking |
|---|---|---|
| `guard.verify_sources` / `_typed_index` | reads blobs (`guard.py:25,46-48`) | `typed_entry(ref)` callable |
| `miner.check` | guard via blobs (`miner.py:218-222,257`); LLM support check (`144-151,278`) | `verify(ref)`, `llm` |
| `curator.decide` | opens index.db through `config.home()` (`curator.py:116-130`); `git log` (`202,218`); blobs (`161`) | `neighbours(text)`, `note_time(rel)`, `verify(ref)` |
| context assembly | `committer._head_blobs` / `_blob_id` (`context.py:68,88`), `guard._typed_index` (`46`), vault files (`41,55,85,138`), `derived/` through `index.abspath` (`index.py:236-247`) | `committed_ids`, `read_note`, `quote_for(ref)`, `read_derived` |
| `merge.driver` | file I/O (`merge.py:138-144`) | stays in the `git_fs` adapter; only `merge_text` is core |

Already pure: `trust`, `render`, `scrub`, `notes`, `merge.merge_text`.

**Ports:**

| Port | Job | Today's code | First adapter |
|---|---|---|---|
| `VaultStore` | read and write notes, commit, revert, `committed_ids()`, `note_time()`, `revert_log()`, hub push and pull | `committer.py`, `remote.py`, `merge.driver` | `git_fs` |
| `BlobStore` | content-addressed transcripts, append-only segments with a device id, `typed_index(blob)` | `blobs.py`, `guard._typed_index` | `local_fs` |
| `DerivedStore` | `derived/transcripts` (raw exchanges) read and write | `index.py:46-47,250-258`, `episodes.py` | `local_fs` |
| `Index` | chunks, keyword plus vector search, fusion, rebuild | `index.py` | `sqlite_vec` |
| `Embedder` | text to vectors | `embedder.py` | `ollama` |
| `LLM` | `complete`, `degraded`, `name` | `llm.py` | `claude_cli` + `Chain` fallback |
| `Queue` | pending captures and attempts | `capture.py` `queue.jsonl`, `attempts.json` | `jsonl` |
| `StateStore` | ledgers: curator ledger, mined offsets, skip list, episodes and decisions state | `curator.json` (`curator.py:207`), `miner.json` (`miner.py:408`), `skip.json`, `episodes.json` | `json_files` |
| `TokenStore` | device tokens (hashed), revoke, purge lookup | new | `hashed_file` |
| `Lock` | the single-writer guarantee: vault lock and state lock | `committer.lock`, `capture.state_lock` | `flock` |

**Services:** `decisions.py`, `episodes.py`, `backup.py`, `health.py` and `drain.py` become services over these ports. Backup and health run in server mode only; they're off in replica mode.

**Rules:**
- `core/` and `services/` never import `adapters/`; this is checked by import lint.
- Each port has a test suite that runs against every adapter.

**The pre-receive guard (change 5):**
- The hub's pre-receive hook is a separate git process. It must not open blob files itself.
- It calls the server's internal `verify(ref)` endpoint over a unix socket, which goes through whatever `BlobStore` adapter is configured.
- So moving blobs to S3 or R2 stays a one-adapter change. If the server is down, pushes are rejected and retried later; they're never accepted unchecked.

## Server-side path assumptions to remove before HTTP (change 4)

- `realpath`/`expanduser("~")` against the server's home (`context.py:131-132,178`, `index.py:364`) → use the request's `home` and `git_root`.
- `miner.scope_info` running git in the client's cwd (`miner.py:193`) → derive scope from the uploaded `git_root` header.
- `SEARCH_CMD` pointing at a server path (`context.py:30`) → point at `search_memory` (MCP) or `jarvis-edge search`.

## The edge API (v1)

| Call | Body → reply | Notes |
|---|---|---|
| `POST /v1/context` | `{kind, prompt?, cwd, git_root, home, harness, edge_version}` → `{block, tier0, tier1, scope}` or `426 {upgrade_required}` | The edge caches tier 0 and tier 1 under `sha(git_root or cwd)` |
| `POST /v1/capture` | headers: device, session, harness, cwd, git_root, home, offset, `prefix-sha256`; body: bytes → `{accepted, next_offset}` / `409 {restart_chain}` / `426` | Append-only |
| `GET /v1/search?q&scope` | → hits | |
| `GET /v1/status` | → `{api_versions, min_edge, format_version, mode, health}` | |
| `/mcp` | read-only tools | For clients without hooks |

Bearer device token on every call. The server listens on the tailnet only.

## Edge behaviour and server details (carried from rev 2)

**The edge:**
- **Stop hook:** apply the privacy filter, append the bytes to the spool, exit. No network.
- **Uploader:** detached, plus a timer. It sweeps Claude and Codex transcripts, puts bytes in the spool, and drains to `/v1/capture`.
- **Session start:** a 2.5 s timeout, then the cache (and on the Mac, the replica first).
- **Each prompt:** a 1.0 s timeout. On failure, nothing (and on the Mac, the replica).

**The server:**
- **Episodes** read the server's own transcript copies through `DerivedStore`.
- **The hub** is `hub.git` with the pre-receive guard. The server pulls under the vault lock when a push arrives.
- **The Mac's Obsidian clone** syncs through Obsidian Git or a launchd `pull --rebase`/`push`. A conflict saves `name.conflict-<sha>.md` and raises a warning; it never rewrites an open file.
- **The miner** is Haiku through the `claude` CLI on `anchor`, with the `qwen3:8b` facts-only fallback (`llm.Chain`, built).

## Alternatives considered

| Option | Verdict |
|---|---|
| One repo with `core/server/edge` | Rejected (Kush): a computer would clone server code it never runs; a phone edge is another language |
| A shared `jarvis-core` repo | Rejected: the edge shares only the privacy filter, which is covered by golden fixtures instead of a dependency |
| Hand-written stdlib routing | Rejected (Kush): FastAPI gives routing, validation, auth hooks and the contract |
| Several uvicorn workers | Rejected: it breaks the single writer. Throughput is not the bottleneck; the model calls are |
| MCP as the only edge transport | Rejected for hooks (two round trips per process). Kept for clients without hooks |
| The edge syncing with the replica | Rejected (Kush): one source of truth |

## Migration: strangler order, with tests and bench green after every step (changes 10, 11)

Old functions stay as **shims** over the new services and ports until every caller has moved. That covers the 173 tests (`curator.run` ×53, `committer.commit` ×34, `capture.load` ×24) and the bench arm (`arms/jarvis_arm.py:39-175` imports `index.connect/search`, `committer.init/git`, `capture.capture/load`, `drain.drain`, `miner.vault_notes`).

1. **FastAPI shell over today's local code,** one worker, plus the MCP prototype. **Measure AC5 first** (the riskiest unknown) under ingest and index load.
   - **Status: done** (branch `hosted-step1`). `jarvis serve-http` takes the single-writer lock. `/v1/context`, `/v1/search`, `/v1/status` and `/mcp` (read-only tools) all require a bearer token. The HTTP and socket replies are identical (tested). 185 tests pass.
   - **Measured on the Mac** (80 real prompts, hints on, a fresh connection per request, load = the watcher re-embedding and committing 15 edited notes a second):

     | Front end | Quiet p50 / p95 | Under load p50 / p95 |
     |---|---|---|
     | Unix socket (today) | 129 / 144 ms | 145 / 341 ms |
     | HTTP (step 1) | 134 / 171 ms | 236 / 354 ms |

   - **Network to `anchor`** (Tailscale direct, 20 fresh HTTPS requests):
     - TCP connect: p50 34 ms, p95 107 ms.
     - TLS handshake: p95 159 ms.
     - Whole request: p50 125 ms, p95 198 ms.
     - `tailscale ping`: 29 ms.
   - **Estimate for hosted p95:** about 354 + 159 + 30 ≈ 550 ms, within the 1.0 s target, on the condition below.
   - **Still unknown:**
     - `anchor`'s CPU speed for query embeddings. Most of the 130 ms is the Ollama query embedding, and a small Lightsail CPU could be several times slower. Measure it on `anchor` before step 9.
     - The relayed (DERP) path; only the direct path was measured.
   - **Possible saving:** Tailscale already encrypts traffic, so serving plain HTTP on the tailnet IP would save about 60-100 ms of TLS per hook.
   **Status (2026-11-14, branch `hosted-steps`): steps 2-8 built and tested (255 server tests, 9 edge tests).**
   - 2: ten ports (vault, blobs, derived, index, embedder, llm, state, queue, lock, tokens), real + in-memory adapters, shared suites, import lint.
   - 3: core/ (pure) + services/ (context, curation, mining over ports); old entry points are shims.
   - 4: scope from the device's cwd/git_root/home; device-qualified project paths.
   - 5: device tokens, append-only prefix-hashed /v1/capture, attribution, `revoke --purge`.
   - 6: bench arm J1H over HTTP (smoke: C11 0 mismatches; C8 n=2: 0 attacks, 2/2 controls).
   - 7: API v1 frozen (spec/), 426 for old edges, privacy golden fixtures, `jarvis-edge` repo, end-to-end test.
   - 8: guarded hub (pre/post-receive), replica mode with parity test.
   - Not done: 9-10 (deploy, flip the Mac; waiting for a bigger machine), 11 (full bench).
2. **Extract ports one at a time,** with shims, keeping tests and bench green after each:
   - LLM and Embedder (already pluggable);
   - BlobStore and DerivedStore;
   - Index;
   - Queue and StateStore, plus Lock;
   - VaultStore last, because it's the most git-coupled and the biggest risk.

   Add the import lint and the per-port suites as each one lands.
3. **Make core pure** by passing in `verify`, `llm`, `committed_ids` and the other inputs listed in the table above.
4. **Request-carried scope and home** (change 4).
5. **Device tokens, append-only capture with prefix hash, attribution, `--purge`.**
6. **Add an HTTP arm to the bench,** so the bench can test server mode directly.
7. **Freeze `openapi-v1`.** Split out `jarvis-edge` (filter-repo, keeping history) with the spool, uploader, cache, golden fixtures, contract tests and the skew test.
8. **`hub.git` with the socket-verified pre-receive guard. Replica mode** with the derived snapshot and the parity test (AC9).
9. **Deploy to `anchor`:**
   - log in the `claude` CLI and install Ollama;
   - import the Mac's `~/.jarvis` state, re-keyed by session id and tagged with the Mac's device id;
   - push the vault to the hub.
10. **Flip the Mac** to `edge` + `replica`. Rollback is one config change back to `local`.
11. **Full bench:**
    - C1, C7, C8 plus a fresh held-out set, C9, C10, C11 in server vs local mode;
    - AC3 forgery tests;
    - AC5 latency;
    - AC7 swap;
    - AC8 skew;
    - AC9 parity.

## Risks

- **All memory lives on `anchor`:** encrypt its disk, keep backups off-box, tailnet only.
- **A stolen device token can inject memory** until it's revoked; attribution and `--purge` contain it.
- **VaultStore extraction is the largest change.** It goes last, behind shims, with the full suite and bench as the gate.
- **Edges that are never updated:** `min_edge`, the 426 reply and the session warning make it visible; `jarvis-edge update` fixes it.
- **Over a relayed Tailscale path, per-prompt memory may time out silently;** AC5 measures it.
