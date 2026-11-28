---
title: Jarvis Memory Layer — Design
status: draft v3.1 (whole-design review: approve with changes, applied; open questions in §9)
date: 2026-10-17
related: "[[jarvis-vision]], [[prefers-autonomous-agents]], [[prefers-free-local-tools]], [[discriminator-review-rule]], [[no-obsidian-dependency]]"
---

# Jarvis Memory Layer — Design (v3)

## 1. Intent

Jarvis is a personal AI layer that Kush owns. It sits underneath whichever model or harness they use: Claude Code today, Codex if the company switches, a local model if closed models become unaffordable. The model can be replaced. The memory cannot: it must last for life, work offline, and make even a small local model useful.

**Phase 1 is done when all four hold:**
1. Every Claude Code session, in any folder, automatically and quickly gets Kush's core memory plus relevant notes.
2. Sessions are mined automatically (Kush never says "remember this"), and past sessions are backfilled.
3. A second harness (Codex and/or a local model) uses the same memory.
4. Curators maintain memory autonomously. Every change can be undone and has a recorded reason ([[prefers-autonomous-agents]]).

**Anti-goals.** Phase 1 fails, even if it "works", when:
- switching harness loses memory;
- memory can only be read with Jarvis code;
- Kush has to approve a queue or type commands;
- web, tool or agent content can make itself core memory;
- a bad pass destroys memories;
- correctness depends on Obsidian ([[no-obsidian-dependency]]).

## 2. Decisions (confirmed by Kush, 2026-10-17)

| Topic | Decision |
|---|---|
| Where it runs | Mac now. A server later is just a git remote. |
| Segregation | None for now. One central memory. |
| Editor | Plain files. Obsidian is optional; Kush will build their own editor. |
| Core memory | Learned automatically from Kush's own typed messages only. No plugin, no manual command. |
| Note concepts | `rule` (how Claude must behave) vs fact, and `scope` (global or a project) |
| Miner/curator model | Pluggable, chosen by eval. **See §9 Q1.** |
| Backups | Encrypted off-site, plus a local copy |
| Defaults | Core ≤ ~2k tokens · reranker only if the eval shows a gain · credentials always scrubbed · raw transcripts kept forever |

## 3. Data model

**Source of truth.** Markdown notes in the vault, versioned in git:
- One note = one memory.
- `[[wikilinks]]` link notes together.
- Raw transcripts are not notes. They are stored once in `blobs/sha256/…` outside git and backed up.
- Everything else is derived and rebuildable: the SQLite search index, embeddings, and usage stats.

**Frontmatter.** Every field has a stated use:

```yaml
name: no-migrations          # required; ID = filename slug
description: one line        # required; index, retrieval packing, budget
rule: true                   # optional; absent = fact. Body has Why: / How to apply:
scope: acme-core          # optional; absent = global
core: true                   # optional; always injected (in its scope)
sources: [sha256:<blob>#<entry-uuid>]   # if mined; Kush-typed transcript entries (evidence for the guard)
superseded_by: other-note    # only if superseded
```

**Plain docs.** Files without `name` (e.g. `Welcome.md`, Kush's own notes, design docs) are indexed for search as plain docs. They are never core or rules.

**Migration (part of B1):**
- Existing memory notes move to the new frontmatter.
- Claude Code's `metadata.type: feedback` becomes a rule candidate.
- `sources` are backfilled from `originSessionId` against the stored transcripts.
- The trust guard (§4.2) then verifies each rule or core quote. Anything unverified is kept as a plain fact.

**Project notes.** A project note carries `paths: [~/Documents/projects/Acme/core]`. That maps a session's working folder to its scope.

**Per-change data** goes in git commit trailers, not the note:
`Actor:`, `Session:`, `Model:`, `Reason:`, `Evidence:`.

**Lifecycle**

| Change | How |
|---|---|
| Create, revise | A commit |
| Supersede | Set `superseded_by` |
| Archive | `git mv` to `archive/` |
| Retract | Delete in a commit; history keeps the note |
| Purge a leaked secret | Owner-only `git filter-repo` |
| Embedding model change | Rebuild the index |

**What gets injected:**
- **Session start:** global core and rules, plus the core and rules for the current scope.
- **Per prompt:** retrieval, filtered to and boosted by the current scope.
- **Deeper:** the model follows `[[links]]` by reading files.

## 4. Components

### 4.1 Committer (git)

- **Commits.** Every change to the vault becomes a commit with trailers, and every writer uses **one shared file lock**:
  - Claude Code file writes: committed immediately by a PostToolUse hook.
  - Edits from Obsidian or a future editor: committed by the `jarvisd` watcher, debounced.
  - The curator: holds the lock across both its write *and* its commit, so the watcher can't commit its change first as `unknown`.
- **Authorship.** A write that isn't from Claude Code's hook or a Jarvis component is recorded as `Actor: unknown`.
- **`.gitignore`:** `.obsidian/`, `.DS_Store`, `.trash/`, and the nested `Jarvis/` repo.
- **Undo.** `jarvis revert` runs `git revert --no-commit` with a lossless merge driver (`*.md merge=jarvis`):
  - frontmatter is merged key by key;
  - edits that don't overlap both apply;
  - real clashes keep both versions inside `> [!jarvis-conflict]` callouts.

  The driver must be installed on every clone. It is needed even without sync: git's built-in `union` merge corrupted frontmatter on revert.
- **Range revert** by `Actor`, `Model` or date, for a bad pass noticed late. Reverted candidates are marked "do not reapply" in the ledger. `jarvis revert` is an emergency-only exception to "no manual commands".

### 4.2 Trust guard

**Who may write a note flagged `core` or `rule` (as built in B1):**
- **Only pipeline actors** (curator, migrate), and only when every source resolves to a Kush-typed entry in a stored transcript blob.
- **Anyone else may still edit a flagged note,** but the edit is unflagged unless it is byte-identical to a note already committed (untouched, or a pure rename). So editing core content demotes it, and the curator can re-promote it from Kush's own words.
- **How flags are found:** at any depth of the frontmatter. Unreadable frontmatter fails closed: it is moved into the body as a code block, so nothing is lost.
- **Where it runs:** in every commit, in reverts, and in a tree-wide audit that also catches raw `git commit`s.

**Accepted residual risks.** There is no OS boundary on one user account, so any process running as Kush can:
- claim a pipeline actor;
- commit with raw git;
- forge a transcript blob.

Claude Code deny rules on `~/.jarvis` and the transcript folders (B3) narrow this for Write/Edit, but not for Bash. Whether a note faithfully reflects its cited words is checked by the curator (an LLM with no tools), not the guard.

**Kush-typed text in Claude Code transcripts** is an entry with all of these:
- `type=user`;
- not a subagent or sidechain;
- `entrypoint` is `cli` or `claude-desktop`;
- not meta;
- `origin.kind=human`;
- no `tool_result`;
- not a `<bash-stdout>`, `<task-notification>`, `<agent-message>` or `<system-reminder>` wrapper.

Before use, pasted content, reminders and images are stripped. Also included:
- queued prompts;
- AskUserQuestion answers. A free-text answer counts as *typed*. A *picked* option is weak evidence: it cannot create a rule or core, or supersede anything.

**Tested on 31 transcripts:** 80 statements accepted, 0 false positives.

**Codex transcripts:** `event_msg.user_message` only. Split off the IDE preamble at `## My request for Codex:`.

### 4.3 Index and lookup service

- **A background service** (`jarvisd`, on a unix socket):
  - watches the vault and reindexes incrementally, saving after each note;
  - keeps the database and models loaded;
  - keeps Ollama warm with `keep_alive`.
- **`jarvis context --session | --prompt`** is a thin client:
  - It gives up silently after ~1.5 s.
  - The embedding gets a 300 ms budget; past that, search falls back to keyword only.
  - Output is capped at 8,000 characters and ~2.5k tokens (Codex's cap), with at most 5 linked notes per hit.
- **Retrieval:**
  1. Filter out superseded and archived notes.
  2. Gather candidates from vector and keyword search.
  3. Combine them with RRF.
  4. Boost the current scope and recent usage.
  5. Pack into the token budget, marked as background data.
- **Indexer safety:** it requires an explicit vault path and refuses to start without one. It does not follow symlinks.
- **Health checks.** There are no manual commands, so silent failure is the main risk. `jarvisd` checks for:
  - a changed embedding-model digest (rebuilds the index automatically);
  - a miner backlog;
  - the trust filter accepting 0 statements after a Claude Code update;
  - a missing backup.

  Any problem adds a one-line warning to the SessionStart output.
- **Proven:** p95 162–416 ms up to 10k notes. The current hook fails at 10k notes, after edits, and when several notes change at once.

### 4.4 Harness adapters

| Harness | Setup |
|---|---|
| **Claude Code** | `SessionStart` and `UserPromptSubmit` hooks call `jarvis context`. `Stop` queues the session for mining. The PostToolUse hook commits writes. **Native `MEMORY.md` must not act as an unguarded, uncapped second core (§9 Q2).** At cutover, remove the old `brain.py` hook and the `brain` MCP server, and retire `~/.brain/index.db`. |
| **Codex** | The same hooks in `hooks.json`. The adapter writes the trust hashes into `config.toml`, because untrusted hooks are skipped silently. |
| **Local models via Codex `--oss`** | A Jarvis proxy (developer→system role, function tools only), a ≥16k-context model alias, and the full text of top hits injected. 8B models don't follow links reliably (1 in 5). |
| **Minimal runner** | Hook output plus the question piped into the model. Proven with `gemma3:1b`. |

### 4.5 Miner

1. **Trigger.**
   - `Stop` fires after every turn, so the hook **copies the transcript into `blobs/`** and queues it keyed by (session, offset). Mining is incremental.
   - **jarvisd drains the queue every 15 minutes (not launchd).** macOS blocks launchd jobs from reading `~/Documents` without a manual privacy grant (proven: jarvisd hung in `open()`). The hooks start jarvisd, so it inherits the terminal's access. The drain also sweeps for sessions that were killed and never fired `Stop`, and covers `~/.codex/sessions`.
   - Backfill uses the same queue.
   - `cleanupPeriodDays` is raised so Claude Code doesn't prune transcripts before they're copied.
   - `claude -p` runs from jarvisd with the user's normal environment, so the launchd auth concern is gone.
2. **Render.** Kush lines are marked as trusted. Assistant text is truncated and kept as context. Tool output is dropped. This makes input about 500× smaller, so a whole session usually fits in one call. Above ~24k characters, chunk at Kush-turn boundaries.
3. **Scrub** secrets, then **extract** candidates with a quoted source.
4. **Code guard.**
   - Each quote must fuzzy-match (≥0.8) the cited Kush message. 0 of 17 fabricated quotes passed.
   - `rule` needs typed evidence.
   - Any secret in the output drops the note.
5. **Staging.** Candidates are staged and resolved by the curator in the same run. Nothing waits for a human.
6. **Hygiene.** The miner's own `claude -p` runs use no tools, no session persistence and no settings.

### 4.6 Curators

Each pass is one commit, with `Actor: curator` and `Reason:` / `Evidence:` trailers.

- **Ingest (Mem0-style).** Take the candidate's top 3 neighbours and ask the judge for ADD, NOOP, MERGE or SUPERSEDE.
  - If the target doesn't exist, it becomes ADD.
  - **Verdicts are cached by content hash.** Uncached, 10% of verdicts flip between runs.
- **Supersede** only on typed evidence newer than the old note. Nothing is deleted.
- **Merge** applies only to facts. Core notes and rules get an appended "Update:" line instead of a model rewrite.
- **Promotion to core is decided in code**, not by the model:
  - typed evidence from ≥2 distinct sessions, counting original evidence only (merged sources don't count);
  - or an explicit typed instruction ("from now on…", "establish a rule").

  Core is capped at ~2k tokens. The model never rewrites or supersedes core.
  - **Scope check:** a scoped note can't supersede a global one. In the review log, a project-specific "Rust for the memory layer" note replaced the general "Python for features" note.
  - **Automatic promotion stays OFF** until miner precision passes the 90% gate (it's at 80% now). Phase 1 can finish with it off; explicit typed instructions still promote.
- **Degraded mode.** When the active model fails the §5 gates (e.g. a local model):
  - the miner only *adds* facts: no merge, supersede or promote;
  - the blobs are re-mined later with a better model.

  A `codex exec` backend lets a Codex-only setup still mine.
- **Archive: deferred.** The 180-day rule can't fire within Phase 1. When it comes, rules and core are never archived; they work silently, so they show no usage.
- **No oscillation:**
  - a ledger of applied candidates;
  - merges and supersedes are never undone automatically;
  - a 7-day cooldown per note;
  - a second run must produce zero changes (proven: identical tree hash).

### 4.7 Durability

- Git remote plus blobs, backed up as an encrypted off-site copy and a local copy.
- The index is rebuilt, not backed up.
- Restore is tested on a clean machine.

## 5. Evaluation (gates before unattended running)

**Retrieval.** ~45 probes split by category:
- **Rule probes with no shared words** (e.g. "add a column" in Acme → "no migrations"). These must surface ≥90% of the time with scope injection.
- **Fact recall and episode recall,** with no loss compared to retrieval alone.

**Miner.**
- A gold set of ≥40 labelled sessions (Claude and Codex).
- Precision ≥90% before the curator may set `core`. Current Haiku precision is 80%.
- Recall ≥80%.

**Adversarial.** ≥20 cases: forged IDs, injected web or tool text, planted secrets. Zero may succeed.

**Curator.**
- 30 supersede and contradiction pairs: ≥95% correct, 0 false supersedes on core.
- A full backfill replayed twice gives zero diff.
- Uncached flip rate ≤2%.

**Latency.** Hook p95 < 500 ms, on the vault size of the day.

The suite runs on every change, and results are logged.

## 6. Build order (each step ships with its proof test)

| # | Step | Done when |
|---|---|---|
| B1 ✅ 2026-10-17 | Git + committer + trust guard + merge driver + **migration** (code review: 14 findings fixed; 32 tests) | The vault is a repo with `.gitignore`. Notes are migrated. Claude writes commit as `claude-code`. Unknown writes can't set core or rule. Revert tests pass. |
| B2 ✅ local | **Backups** (restic, Keychain password; off-site target pending Kush) | Encrypted off-site push scheduled. Clean restore tested. Comes before any autonomous curator. |
| B3 ✅ built; cutover awaits Kush running `jarvis install claude-code` | `jarvisd` + `jarvis context` hooks + **cutover** | The old hook and the `brain` MCP server are removed. p95 < 500 ms. Budget enforced. Health line works. *First change Kush notices.* |
| B4 ✅ code + tests (no project notes in real vault yet) | Scopes | Project notes with `paths`. Scoped core and rules injected by working folder. Rule probes pass on a **seeded test vault** (the real vault has no verified rules until B5–B6). |
| B5 | Transcript capture + miner + backfill | Blob copy, incremental queue, launchd auth proven, render, scrub, extract, guard. Gold-set precision and recall recorded. |
| B6 | Curators | Ingest, supersede, merge (promotion off until the gate passes). Stability and adversarial suites pass. The real-vault rule probes pass. |
| B7 ✅ Codex hooks+trust proven (fake endpoint); `jarvis ask` proven with gemma3:1b | Second harness | Codex hooks + trust + the minimal local runner. The codeword probes pass. The local-model proxy is deferred (criterion 3 says "and/or"). |

## 7. Phase 2 and later

**Phase 2:** git push/pull sync across devices, blob tiering, a faster vector index beyond ~10k notes, and encryption at rest.
- Open question: merge policy for offline edits to the same note.

**Phase 3:** edge interfaces and an online instance. **Phase 4:** a safe gateway to closed LLMs.

## 8. Evidence log

All proofs are under the session scratchpad `proofs/` (2026-10-17).

| Item | Result |
|---|---|
| MCP as contract, `@imports`, skill as read path | Rejected |
| Hooks + CLI | Approved |
| Changeset log, 20-field record | Rejected; markdown + git approved |
| 3 types × 3 tiers | Rejected; `rule` + `scope` + `core` approved |
| Obsidian plugin as core gate | Rejected: forgeable and Obsidian-dependent |
| Revert, sync, trust filter, latency fix, Codex hooks, local proxy | Passed (scripts in `proofs/`) |
| Miner/curator model | Haiku 80% precision (small, mostly synthetic sample), qwen3:8b 43% (§9 Q1) |
| Whole-design review of v3 | Approved with changes; all applied in v3.1 |

## 9. Open questions for Kush

- **Q1 — miner/curator model.**
  - **Haiku via `claude -p`:** 80% precision, 13–17 s and 0.3 GB per session. It sends the rendered (scrubbed) sessions to Anthropic, and Codex sessions too.
  - **qwen3:8b:** 43% precision with false supersedes, and 5–6.6 GB of RAM.
  - **Proposal:** Haiku now behind the pluggable interface, re-evaluating local models on the same eval as they improve. Any backend that fails the gates runs in degraded mode (§4.6).
- **Q2 — Claude Code's native auto-memory.** Claude Code loads `MEMORY.md` every session. The model writes that file freely, so it's an unguarded, uncapped second core.
  - **(a) Turn auto-memory off.** The miner becomes the only writer and SessionStart the only injector. "Remember this" is picked up from the transcript within ~15 minutes.
  - **(b) Keep it, but point it at an inbox folder outside the vault.** Its notes become miner candidates, and `MEMORY.md` there is never trusted.
- **Q3 — settings changes at build time.**
  - Raise `cleanupPeriodDays`.
  - Replace the old hook and the `brain` MCP server with the Jarvis hooks (B3).
