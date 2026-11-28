---
title: Jarvis Memory Model — Design
status: draft v1 (discriminator-architect output; prototype evidence in §3)
date: 2026-10-17
related: "[[jarvis-superior-memory-goal]], [[jarvis-vision]], [[discriminator-review-rule]], [[prefers-free-local-tools]], memory-layer-design.md (v3.1, the plumbing)"
---

# Jarvis Memory Model

This document covers the memory itself: what a memory is, how it gets structured, and how it is recalled. The plumbing (git, guard, hooks, jarvisd, miner and curator scaffolding) is in `memory-layer-design.md` v3.1 and is not repeated here.

## 0. Bottom line

1. **Retrieval is not the bottleneck today. Capture is.** Everything Jarvis knows about Kush is about 22k characters (~5.5k tokens): 15 vault notes plus 69 claims mined from 12 sessions. Plain hybrid search found the answer for **16–18 of the 19 answerable questions** with a ~1.5k-token budget. All 3 remaining failures were facts that were never captured.
2. **Graph spreading (HippoRAG-style PPR) showed no measurable gain, at either scale tested.**
   - **My 22 questions:** 16–18/22 for PPR against hybrid's 16–18/22, with ±2 noise between runs. It fixed one rule-application question by reaching it through a topic hub, but pushed direct hits out of the budget.
   - **The eval dev split** (~144k-token corpus): 40–43% evidence recall against hybrid's 39%.
   - **What helped more:** the always-on scoped rules and project block that Jarvis already has, at 44%.

   Build spreading last, behind the benchmark gate.
3. **Haiku-extracted triples are a star, not a graph.** In 68 of 69 claims the subject was `kush`, and no object entity appeared twice. A knowledge graph of triples about one person has nothing to spread over. The structure has to come from **hubs** (projects, topics, devices) plus **reasons and time on each claim**, not from triples.
4. **What actually beats Obsidian and vector search for Kush:**
   - each memory carries *why* and *since/until*, so "believed then vs now" is answerable;
   - memories are grouped into hub notes that are injected as a connected unit;
   - an episode index covers the one-off "what worked last time" questions that fact extraction drops;
   - temporal supersede.

   All of it stays plain markdown.

## 1. Goal → testable criteria

The targets come from [[jarvis-superior-memory-goal]]. On the benchmark (eval/, dev split), Jarvis must beat these three baselines **per category**:
- (a) vector search over the vault;
- (b) plain files plus `[[links]]` (the model reads notes);
- (c) Claude's built-in memory (`MEMORY.md` plus notes).

The categories are single-fact, multi-hop/"why", rule-application (no shared words), temporal (then vs now), proactive (no question yet) and episodic ("what worked last time").

Constraints:
- per-prompt path under 500 ms p95, with no LLM call;
- session context ≤ ~2k tokens and prompt context ≤ ~2.5k tokens;
- M1 Pro with 16 GB;
- Haiku now, local later;
- everything readable as markdown.

## 2. State of the art: what was actually measured

| System | Idea | What was measured (source) | What it means for Jarvis |
|---|---|---|---|
| **A-MEM** (Xu et al. 2025, arXiv 2502.12110) | Zettelkasten notes (keywords, tags, context). The LLM picks links among the top-k embedding neighbours. "Memory evolution" rewrites neighbours' context. | LoCoMo, GPT-4o-mini, F1: multi-hop 27.0 vs MemGPT 26.7; temporal 45.9 vs 25.5. Ablation: removing link generation and evolution drops multi-hop to 9.7. **But** Mem0's independent re-run gave A-Mem an overall J of 48.4, the lowest of the memory systems. Retrieval is plain cosine top-k (k=10–50). | The gains come from richer *write-time* notes and links, not from graph search. Results don't reproduce well across groups. |
| **HippoRAG 2** (Gutiérrez et al., ICML 2025, arXiv 2502.14802) | OpenIE triples, then a phrase+passage graph with synonym edges. Query→triple linking with an LLM filter seeds personalized PageRank (damping 0.5). | Recall@5 averaged over 5 sets: 78.2 vs NV-Embed-v2 73.4. Biggest gain on 2Wiki (90.4 vs 76.5); NQ +2.6. QA F1 59.8 vs 57.0. GraphRAG scored 49.6 and LightRAG 6.6 in the same table. Ablation: without passage nodes, MuSiQue recall drops 74.7→63.7. Graph for MuSiQue: 97k nodes, 1.4M edges. | PPR helps on **encyclopedic multi-hop over many shared entities**. Kush's memory has neither. Keep the *passage nodes* lesson: raw text units must stay in the graph. |
| **Zep / Graphiti** (Rasmussen et al. 2025, arXiv 2501.13956) | Bi-temporal KG: `t_valid/t_invalid` (world time) plus `t'_created/t'_expired` (ingest time). The LLM invalidates contradicted edges and never deletes. Search is cosine + BM25 + BFS with rerankers. | LongMemEval_S, gpt-4o: 71.2% vs full-context 60.2%, using 1.6k vs 115k context tokens. Temporal 62.4 vs 45.1; preference 56.7 vs 20.0; **single-session-assistant 80.4 vs 94.6 (worse)**. DMR 94.8 vs MemGPT 93.4. | The **validity time + invalidate-not-delete** idea is the most transferable, and it is cheap in markdown. Extraction loses detail (the assistant-turn regression). Keep raw episodes searchable. |
| **Mem0 / Mem0g** (Chhikara et al. 2025, arXiv 2504.19413) | Extract facts, then judge ADD/UPDATE/DELETE/NOOP against the top neighbours. Mem0g adds entity/relation triples and marks obsolete edges invalid. | LoCoMo J: Mem0 66.9, Mem0g 68.4, Zep 66.0, OpenAI 52.9, full-context **72.9**, best RAG 61.0. The graph helped temporal (58.1 vs 55.5) and **hurt multi-hop** (47.2 vs 51.2) and single-hop. p95 search: 0.20 s for Mem0 vs 0.66 s for Mem0g. | A graph adds latency and helps mostly with time. Full context still won. Vendor numbers are disputed: Zep re-ran and claims 75.1; Mem0 claims Zep's 84% excluded the adversarial category (secondary sources, unverified). |
| **Letta / MemGPT** (+ sleep-time compute, arXiv 2504.13171) | The agent edits its own memory blocks. Sleep-time agents precompute offline. | Sleep-time: ~5× less test-time compute for equal accuracy, +13% / +18% accuracy (Stateful GSM-Symbolic / AIME), 2.5× lower cost per query when queries share context. Letta's blog: a **plain filesystem agent (grep + semantic search over files) scored 74.0% on LoCoMo** with gpt-4o-mini, vs Mem0's reported 68.5%. | Do consolidation in the background ("sleep"). Plain files plus search are a strong baseline. Jarvis's markdown is on the right side of this. |
| **Generative Agents** (Park et al. 2023, arXiv 2304.03442) | Score = recency (0.995 decay per game-hour) + importance (LLM 1–10) + relevance (cosine), equal weights. Reflection fires when summed importance exceeds 150. | Human-judged believability (TrueSkill μ): full 29.9; no reflection 26.9; observations only 25.6; no memory 21.2. | Salience scoring and reflection help *believability*. There is no QA accuracy evidence. Use them for ranking and hubs, not as truth. |
| **GraphRAG** (Edge et al. 2024, arXiv 2404.16130) | Leiden communities with LLM summaries; global map-reduce. | 1M-token and 1.7M-token corpora: comprehensiveness win rate 72–83% vs vector RAG (LLM judge). C0 summaries use 97% fewer tokens than source map-reduce. **Vector RAG won on directness everywhere.** | Built for "sensemaking over a whole corpus" at 1M+ tokens. Kush has 5.5k. Defer. |
| **LightRAG** (Guo et al. 2024, arXiv 2410.05779) | Entity/relation graph plus vectors with dual-level keywords; incremental updates. | LLM-judged win rates vs NaiveRAG: 60–85%. Vs GraphRAG: about 50/50 overall. Measured on answer-preference judging, not accuracy. HippoRAG 2 measured it at F1 6.6. | Weak evidence; skip. |
| **Cognee** | Pipelines from documents to a graph. | Self-reported: 24 HotPotQA questions × 45 runs; default 0.48 correctness, tuned 0.82. No independent replication. | Marketing-grade; skip. |
| **LongMemEval** (Wu et al., ICLR 2025, arXiv 2410.10813) | 500 questions across 5 abilities (extraction, multi-session, temporal, knowledge update, abstention); S ≈ 115k tokens, M ≈ 1.5M. | ChatGPT memory 57.7% vs 91.8% offline reading (−37%). Long-context models drop 30–60%. **Round-level values beat session values; fact-only values hurt, except on multi-session.** Fact-augmented *keys*: +9.4% recall, +5.4% accuracy. Time-aware query expansion: +6.8–11.3% temporal recall. It needs a strong LLM (Llama-8B failed). Chain-of-note reading: up to +10 pts. | This is the design brief for Jarvis: index raw rounds, add extracted facts as keys, filter by time, and present structured notes to the reader. |
| **LoCoMo** (Maharana et al. 2024, arXiv 2402.17753) | ~300 turns and ~9k tokens per conversation, up to 35 sessions. Categories: single-hop, multi-hop, temporal, open-domain, adversarial. | Long-context models and RAG lag humans, worst on temporal and causal. **It does not test knowledge updates.** Third-party audits question the answer key and judge (unverified). | Treat vendor LoCoMo claims as marketing-adjacent. |

**Pattern across the evidence:**
- Gains that replicate come from **write-time structure** (facts as keys, time stamps, invalidation) and **keeping raw episodes**.
- Graph *traversal* wins only on entity-dense multi-hop corpora.
- Full context or a filesystem agent is a stubborn baseline whenever memory is small.

## 3. Prototype evidence (this session)

Everything is in `scratchpad/memmodel/`: `extract.py`, `consolidate.py`, `retrieve.py`, `questions.jsonl` and `grades.json`.
- **Inputs:** copies of 4 Claude Code and 8 Codex transcripts, plus the vault.
- **Model calls:** 18 Haiku calls. No real data was touched.

**3.1 Typed-claim extraction (Haiku, 12 sessions, 1 call each, ~17 s per session)**

| Metric | Result |
|---|---|
| Claims | 69 (0–12 per session) |
| Quote verified against Kush's typed line (code guard) | 69/69 |
| Precision: correct and durable (hand-graded) | **71% strict, 83% lenient** (12 wrong or one-off, 8 partial) |
| Typical errors | One-off task steps turned into "rules" ("are you sure?" → rule "verify claims"); a hedged question turned into a preference |
| Claims with a reason | 17/69 (25%). 2 reasons were fabricated or circular, and at least 3 reasons Kush did state were missed (e.g. *paid embeddings make every search paid*). |
| Stability over 3 sessions × 2 runs | 26/31 claims reproduced (cosine ≥ 0.7), but **relation type agreed on only 18/26 (69%)** |
| Graph shape | Subject `kush` in 68/69. **0 object entities shared** between any two claims. |
| Picked-option decisions captured | 1 of ~10 (e.g. "Haiku now, local later" was missed) |

**3.2 Consolidation ("sleep" pass: 1 call over all 69 claims plus 12 notes, run twice)**

| Output | Result |
|---|---|
| Topics (hubs) | 12 and 11 per run. Sensible (projects, mac setup, Jarvis, code standards), and the same hubs in both runs. |
| Cross-claim links with a reason | About 16/23 good. **Only 10 links overlap between runs (~42%).** |
| Supersedes | Both runs found "Obsidian second brain → build an Obsidian replacement". Both missed the in-session plugin→self-learning change, and labelled one real supersede only as "contradicts". |
| Patterns ("how Kush thinks") | 2 of 6 were well grounded *and* recurred in both runs ("insists on grounding in real data", "anti-overengineering/scope discipline"). The rest cited wrong evidence. |

**3.3 Retrieval: 22 questions written *before* extraction, scored by gold keywords in the packed context**

| Budget | A: hybrid BM25+vector (RRF) | B: + topic/pattern units | C: hybrid → PPR (α 0.5, 8 seeds) | D: dump, newest first |
|---|---|---|---|---|
| ~1.5k tok | 16–18 | 17–18 | 16–17 | 6–13 |
| ~750 tok | 13 | 13 | 13–14 | 3–9 |
| ~375 tok | 9 | 10 | 10 | 5 |

- 3/22 questions are **not answerable from the stored memory at all**:
  - a one-off procedure (VoiceOver → forget the device);
  - a picked-option decision;
  - a gold-keyword artefact.
- "Hybrid first, graph fills ⅓ of the budget" gained +2 / 0 / −1 / +1 across the 4 runs. That is noise level.
- **Latency:** hybrid p50 is 100–220 ms (embedding dominates); PPR over 100 nodes takes 1.7 ms.
- **Caveats:** n=22 and author-written questions, so this cannot detect gains under ~10 pts. The eval agent's dev split did not exist yet; re-run on it.

**3.4 Retrieval on the eval agent's dev split** (`devsplit.py`, `devsplit2.py`; no LLM calls)

- **Corpus:** the eval snapshot (vault, legacy memory, and Kush and assistant turns from 42 sessions): 577k characters (~144k tokens) in 563 units.
- **Questions:** the 36 dev questions that have evidence. The held-out file was not opened.
- **Metric:** the share of reference evidence quotes that appear in the packed context.
- **Graph for PPR:** built without an LLM, from session contiguity, note wikilinks and turn→note mentions.

| Method | Budget | Fact | Episodic | Multi-hop | Temporal | Rule-app | Proactive | Synthesis | **All** |
|---|---|---|---|---|---|---|---|---|---|
| A hybrid | ~1.5k tok | 40 | 50 | 60 | 21 | 0 | 40 | 0 | **31** |
| C hybrid→PPR | ~1.5k tok | 20 | 50 | 60 | 24 | 0 | 60 | 8 | **32** |
| A hybrid | ~2.5k tok | 40 | 60 | 60 | 37 | 0 | 60 | 8 | **39** |
| C hybrid→PPR | ~2.5k tok | 40 | 60 | 60 | 36 | 10 | 60 | 13 | **40** |
| E hybrid, graph fills ⅓ | ~2.5k tok | 40 | 60 | 80 | 36 | 10 | 60 | 13 | **43** |
| A + always-on scoped rules/project block (~975 tok) | ~2.5k tok | 40 | 60 | 70 | 37 | **20** | 60 | 17 | **44** |

**Reading.**
- At 30× more memory than the claim prototype, graph spreading is still within noise: +1 to +4 points overall and −5 at the small budget (n≈5 per category).
- The scoped always-on block, which is what Jarvis B4 already does, gives the same or a larger gain for free.
- The weakest categories are **rule-application (0–20%), synthesis (≤17%) and temporal (≤37%)**. Raw-text retrieval can't fix these. They need write-time structure: rules and hubs, time-stamped claims, and consolidation. That is where this design spends its effort.

**3.5 Untested:** the self-check (§4.6), because the hooks aren't live yet so there are no injection logs, and local-model extraction.

## 4. The memory model

### 4.1 Units (all markdown)

| Unit | What | Where | Why it exists |
|---|---|---|---|
| **Episode** | One raw session. | Transcript blob (already stored). The *index* holds its Kush rounds plus the adjacent assistant text. No note. | LongMemEval: round-level values beat facts. Covers "what worked last time" (q09). |
| **Claim** | One atomic statement with type, reason, validity and evidence. | **A line inside a hub note** | The unit of change, supersede and retrieval. |
| **Hub note** | One person, project, topic or device. A 2–4 line summary on top, then claim lines. | `Claude/hubs/<name>.md` (existing project notes become hubs) | Supplies the shared nodes that triples lack. It is injected as a connected unit. |
| **Rule / core note** | As in v3.1, unchanged. | `Claude/home/*.md` | The guard works per note. A rule-type claim still becomes a rule note through the existing pipeline. |
| **Pattern note** | A higher-level insight about Kush, backed by ≥2 claims from ≥2 sessions. | `Claude/patterns/<name>.md` | Consolidation output. It is background, never a rule. |

**Claim line format.** It is plain markdown, Dataview-compatible, and readable without Jarvis:

```markdown
## Claims
- prefers:: [[free-local-tools]] for embeddings and models — because paid embeddings make every search paid (since 2026-10-17) ^c-7f3a [^c-7f3a]
- ~~uses:: [[obsidian]] as the second-brain store~~ (2026-10-17 → 2026-10-17, replaced by ^c-91ab) ^c-12de [^c-12de]
- decided:: build an Obsidian replacement; Jarvis must not depend on [[obsidian]] — because Kush will build his own editor (since 2026-10-17) ^c-91ab [^c-91ab]

[^c-7f3a]: sha256:7bdf…#7c3d… "so if its a paid embedding model then the search will also have to be paid right?"
```

- The type is a small fixed set: `prefers | rejects | uses | owns | works_on | decided | believes | goal | replaces`.
  - **The type is for display and temporal logic only. Retrieval never depends on it**, because it flipped in 31% of re-runs.
- The reason is optional. When present, it must be supported by a verified quote.
- The validity window is `(since X)` or a strikethrough with `(X → Y, replaced by ^id)`. Superseded lines stay in the note, so "then vs now" can be read in the file itself (Graphiti's invalidate-not-delete, in text).
- The footnote holds the provenance (blob#entry plus a short quote), which the existing guard can verify.
- **The derived index** (SQLite, rebuildable) adds:
  - `claims(id, hub, type, since, until, superseded_by, src)`;
  - edges (claim↔hub, hub↔hub through `[[links]]` in claim lines, note wikilinks);
  - the existing `usage` table.

  It adds nothing that can't be regenerated from the files.

This changes v3.1's "one note = one memory" for **facts only**: facts become claim lines in hubs. Rules and core stay one note each, so the guard is unchanged.

### 4.2 Write path (the background miner and curator, Haiku)

1. **Extract claims** with the prototype prompt (`extract.py`), plus these fixes:
   - include picked options as weak `decided` claims;
   - "a question is not a preference";
   - "one-off task step → drop".

   The code guard runs as in v3.1. Target precision is ≥85% strict before claims auto-apply; it is 71% now, so prompt work goes first.
2. **Place each claim in hubs** (entity resolution):
   - embed the claim and compare it with the hub names, aliases and summaries;
   - cosine ≥ 0.6 and a margin over the runner-up → attach, in code;
   - an ambiguous match, or no hub → one Haiku call that picks or creates a hub (at most 3 hubs per claim).
   - A new hub needs ≥2 claims or an existing project note. That stops hub sprawl.
3. **Same-hub curation** (the existing Mem0-style judge, now scoped to one hub's claims):
   - NOOP or duplicate → add the evidence to the existing claim's footnote (frequency +1);
   - SUPERSEDE → strike through the old claim, add `until` and `replaced by`. This requires newer typed evidence and the same scope (v3.1 rules);
   - ADD → append the line.
4. **No free-form link creation per write.** A-MEM-style links were unstable (42% overlap between runs). The *reason* inside the claim line is the typed "because" link. Cross-claim links come only from consolidation and only when two runs agree.

### 4.3 Consolidation ("sleep", nightly in jarvisd, or after ~20 new claims)

Per changed hub, one Haiku call:
- (a) rewrite the 2–4 line hub summary;
- (b) find supersedes or contradictions the per-claim judge missed (it receives all claims *with dates*);
- (c) propose cross-hub links with a reason.

Weekly, a pattern pass (all hubs → `patterns/`):
- a pattern is written only if **two independent runs agree** (cosine ≥ 0.75) and its evidence spans ≥2 sessions;
- each pattern lists `derived_from: [^c-ids]`.

Each pass is one commit with `Actor: consolidator`. It is revertible, and summaries carry no authority.

**Cost:** ~1 call per changed hub plus 2 calls a week. That is under 10 Haiku calls a day at Kush's volume (~4 sessions a day).

### 4.4 Retrieval (per prompt: no LLM, under 500 ms)

1. **Seeds.** Hybrid BM25 + vector (RRF) over three kinds of unit: hub summaries, claim lines (with the reason and quote as extra key text, per LongMemEval's fact-augmented keys) and episode rounds. Fetch the top 30. This is the existing `index.search`, with more unit types.
2. **Temporal filter.**
   - By default, superseded claims are dropped. A superseded claim is shown only next to its successor, as "(previously: X, until Y)" when it is a top hit.
   - If the prompt has time cues ("earlier", "before", "used to", "in Feb", "when did"), include all versions with their dates.
   - The cue detection is a regex. No LLM is needed on this path; LongMemEval's LLM time-range extraction is deferred.
3. **Salience rerank.** `score = rrf × scope_boost × (1 + 0.2·ln(1+uses_confirmed)) × recency`.
   - Recency is a half-life of 120 days on `max(since, last_used)`.
   - Rules and core never decay.
   - Fading is ranking only; nothing is deleted.
4. **Pack the connected subgraph.** Group hits by hub. Emit each hub as `### hub — summary` followed by its hit claims (with reason and date), then its rule notes. Cap the hubs.
5. **(Gated, step B6) graph fill.** Run PPR (α 0.5) from the seeds over the claim↔hub↔note edges. It may use only the *last ⅓* of the budget, for items not already present. It ships only if the benchmark shows a gain.

### 4.5 Proactive recall (before any question)

At SessionStart:
- map cwd to a project scope (existing B4), then to that project's hub;
- inject its summary, current claims and rules, plus a 3-line "last time in this project" digest. The digest is the newest episode's Kush rounds, compressed by the consolidator (written at sleep time, not per prompt).

All of this fits within the existing ~2k-token session block.

### 4.6 Self-check (Stop hook: no LLM, async)

For each unit injected in the turn:
- **used** if the assistant's reply shares ≥2 of the unit's distinctive terms (IDF-weighted, not in the prompt) **or** any reply sentence has cosine ≥ 0.75 to the unit;
- **contradicted** if Kush's next message negates it ("no", "that's wrong", "not anymore") within one turn;
- otherwise **ignored**.

Effects:
- `used` increments `uses_confirmed` (the salience in §4.4);
- `contradicted` queues the claim for the curator as a supersede candidate;
- a claim `ignored` ≥5 times while ranked top-3 lowers its prompt prior. Its session prior is unchanged.

**Unvalidated.** Before it influences ranking, measure its precision on 30 hand-labelled turns from the live logs (target ≥80%).

### 4.7 Cost and latency

| Path | Work | Budget |
|---|---|---|
| Per prompt | Embed the query (~100–200 ms warm), FTS, rerank, pack. PPR when enabled: ~2 ms at 100 nodes, est. <30 ms at 10k with sparse matrices. | Under 500 ms p95, no LLM |
| Stop hook | Copy the blob (exists), lexical/embedding use check. | Async, under 1 s |
| Background (jarvisd, 15 min) | Extraction: ~17–30 s and 1 call per session. Hub placement: 0–1 calls. | ~5–10 Haiku calls/day |
| Nightly / weekly | Consolidation per changed hub; pattern pass ×2. | ~5–10 calls/day |

RAM: no new resident models (qwen3-embedding 0.6b only). Local chat models stay off the default path. A local backend runs in degraded mode (add only), as in v3.1.

## 5. Cut or defer, with reasons

| Item | Decision | Why |
|---|---|---|
| Full triple KG (Mem0g/Graphiti-style entity graph, Neo4j) | **Cut** | The prototype produced a star graph (0 shared objects). Mem0g's graph *hurt* multi-hop (47.2 vs 51.2). A server DB breaks the markdown-first principle. |
| GraphRAG communities / LightRAG / Cognee | **Defer / cut** | Measured on 1M-token corpora or by LLM preference judging. Kush has ~5.5k tokens. |
| PPR graph spreading | **Defer to B6, gated** | No gain at n=22 at this scale. Cheap to add later on the same edges. |
| A-MEM per-write link creation and "memory evolution" rewrites | **Cut** | Links were 42% stable. Rewriting neighbours is what makes notes drift. Hub summaries do the useful part. |
| Fine-grained relation types driving logic | **Cut** | 31% flip rate. Keep types for display and supersede only. |
| LLM time-range query expansion | **Defer** | Needs an LLM on the prompt path. Regex cues first. |
| Patterns as rules or core | **Never** | Only 2/6 were well grounded. Patterns are background only. |
| MemGPT-style self-editing by the chat model | **Cut** | Conflicts with the trust guard; the miner is the writer. |

## 6. Build order (each step: the benchmark category it should move, with my prediction to check)

Predictions are evidence recall in points on the eval dev split (§3.4, ~2.5k tokens). The starting point is "hybrid over vault + turns + always-on block", at 44% overall. Each step ships only if its category moves and none drops by more than 2 points.

| # | Step | Moves | Predicted |
|---|---|---|---|
| B0 | Benchmark + 3 baselines (eval agent). Point `devsplit.py` at the same scorer, plus answer accuracy. | n/a | Gate for everything below |
| B1m | **Episode index**: the real Jarvis indexes Kush rounds plus adjacent assistant text from blobs (no LLM). Today it indexes the vault only. | episodic, fact, proactive | Episodic from ~0 to **60%** in real Jarvis (the dev corpus already includes turns). Fact +20. |
| B2m | **Claim extraction v2 → hub notes** (fixed prompt; picked options; reasons; precision gate ≥85%) | multi-hop "why", fact, temporal keys | Multi-hop **+10**, fact **+10** (fact-augmented keys: LongMemEval +9.4 recall) |
| B3m | **Temporal**: supersede → struck-through lines with until/replaced-by; current-vs-as-of filter | temporal | 37% → **55–65%** (Zep +17 on temporal) |
| B4m | **Hub packing + proactive project hub at SessionStart** (extends B4's always-on block) | rule-application, proactive | Rule-application 20% → **40–50%**; proactive 60% → 70% |
| B5m | Consolidation: hub summaries + 2-run-agreed patterns | synthesis | 17% → **30%** |
| B6m | PPR graph fill (⅓ budget), gated | multi-hop | **+0–5** (measured +1–4 now, noise). Re-test at 10× growth. |
| B7m | Self-check + salience feedback | none directly; tracks injected-used rate and tokens per useful hit | +0 on recall; used-rate +10 pts |

## 7. Confidence and open risks

**Confidence.**
- **High** that capture, time and episodes matter more than graph search at Kush's scale. Backed by the prototype misses and LongMemEval/Zep.
- **Medium** that the hub+claim format is the right markdown shape. It is untested with a real editor or Obsidian.
- **Low** on the numeric predictions above (n=22, author-written).

**Risks.**
1. **Extraction precision (71%)** is below the 85% gate. Hubs filled with one-off "rules" would make memory noisier than the notes it replaces. Mitigation: prompt v2, measured on a ≥40-session gold set, and degraded add-only below the gate.
2. **Reasons are sparse (25%)** and are sometimes inferred. "Because" may become the model's story rather than Kush's. Mitigation: a reason must be backed by a verified quote, or it is dropped.
3. **Hub sprawl or mis-placement.** Entity resolution is untested beyond 12 sessions.
4. **Self-check precision is unknown.** It must not feed ranking until it is measured.
5. **Scale.** PPR conclusions may flip at 10–100× the memory. Re-run B6 yearly or at each 10× growth.
6. **Benchmark bias.** My 22 questions are author-written. The eval agent's held-out split is the real referee.
7. **Data egress.** Haiku sees the scrubbed Kush lines, as in v3.1 §9 Q1. Local extraction is not evaluated here.
