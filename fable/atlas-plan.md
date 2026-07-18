# Atlas — Implementation Plan

## Context

An engineering org with ~1,000 Git repos (heavily skewed sizes, one 5M-LOC monorepo, hundreds of merges/day, mixed TS/Python/Go/Java/IaC) wants a read-only reasoning agent that answers deep cross-repo questions: where is X enforced, trace a request end-to-end, blast radius of an interface change, dependency-version queries. The harness must accept any backing LLM (1M-context API model down to an 8k open-weight model with no tool-calling and no caching), stay grounded in indexed code, estimate and cap costs, and keep answers fresh to within 1 hour. This document is the buildable design.

**Design stance, stated once:** the model is a *reasoning coprocessor*, not the system. Everything that can be computed deterministically (symbol resolution, reference lists, dependency graphs, deduplication, token accounting, citation checking) is done by the harness in code; the model only sees small, pre-filtered evidence sets and only makes judgments code cannot make. This is what makes an 8k backend a degraded mode instead of a broken one.

---

## 1. Architecture overview

```
                        ┌─────────────────────────────────────────────┐
                        │              QUERY PLANE                    │
  CLI ──► Orchestrator ─┤  Query Planner → Agentic Loop → Grounding   │
          (single loop) │        │             │          Verifier    │
                        │        ▼             ▼                      │
                        │  Cost Ledger    Context Packer              │
                        │  (budget cap)   (per-backend budgets)       │
                        └────────┬──────────────┬─────────────────────┘
                                 │ tool calls   │ completions
                                 ▼              ▼
                        ┌──────────────┐  ┌──────────────────────────┐
                        │ INDEX PLANE  │  │ MODEL PLANE              │
                        │ (read APIs)  │  │ ModelBackend adapters:   │
                        │ • SymbolDB   │  │  anthropic / openai /    │
                        │ • RefsDB     │  │  local (vLLM/llama.cpp)  │
                        │ • CallGraph  │  │ + ToolShim, CacheShim,   │
                        │ • DepGraph   │  │   Tokenizer adapters     │
                        │ • VectorIdx  │  └──────────────────────────┘
                        │ • CardStore  │
                        └──────▲───────┘
                               │ writes
                  ┌────────────┴────────────────┐
                  │ INGESTION PLANE             │
                  │ Repo Watcher (poll/webhook) │
                  │  → Delta Detector (merkle)  │
                  │  → Parsers (tree-sitter,    │
                  │     SCIP indexers)          │
                  │  → Embedder (fixed model)   │
                  │  → Card Generator (LLM,     │
                  │     async, lazy)            │
                  └─────────────────────────────┘
```

**Components**

- **Ingestion plane** — watches all repos, detects changed files via per-repo merkle trees of blob hashes, runs language parsers to produce structural facts, embeds chunks, and (asynchronously) generates LLM summary cards. Fully incremental after the initial build.
- **Index plane** — the store the agent reads. Per-repo SQLite shards for symbols/refs/call edges; one global store (DuckDB) for the cross-repo dependency graph and repo-level metadata; a local vector index (LanceDB) sharded per repo; a card store (files + SQLite metadata). *Rejected alternative: one global Postgres for everything — a single hot store couples freshness of 1,000 repos, and per-repo shards make re-index blast radius one file.*
- **Model plane** — `ModelBackend` adapters behind one interface, plus harness-side shims that fill capability gaps (§2).
- **Query plane** — a single orchestrating agentic loop (plan → tool call → observe → repeat) with an optional map-reduce worker pool for batch classification steps. Cost Ledger meters every call; Context Packer builds each prompt to the active backend's budget; Grounding Verifier checks every citation in the final answer against the index. *Rejected alternative: multi-agent swarm — adds coordination cost and non-determinism; map-reduce workers inside one loop cover the real need (parallel batch judgment).*

**Control flow for a query:** Planner classifies the query (lookup / trace / impact / dependency) and picks a strategy from the menu (§4, or user override) → estimator prints a cost range and waits for confirmation if above threshold → loop runs, calling index tools and the model → verifier validates citations → answer + actuals-vs-estimate report.

---

## 2. Pluggable model interface (R1, C1)

### The interface

```python
class ModelCaps(TypedDict):
    model_id: str
    context_tokens: int            # 8_192 … 1_000_000+
    max_output_tokens: int
    native_tool_calling: bool
    supports_json_schema: bool     # constrained decoding available
    supports_prompt_caching: bool
    tokenizer: str                 # "anthropic" | "tiktoken:o200k" | "hf:<repo>" | "approx"
    price_in_per_mtok: float | None    # None ⇒ self-hosted; use host_cost_per_hour
    price_out_per_mtok: float | None
    price_cached_in_per_mtok: float | None
    host_cost_per_hour: float | None   # for self-hosted amortization
    tokens_per_second: float | None    # measured, for latency estimates

class ModelBackend(Protocol):
    def caps(self) -> ModelCaps: ...
    def count_tokens(self, text: str) -> int: ...
    def complete(self, req: CompletionRequest) -> CompletionResult: ...
    # CompletionRequest: messages, tools?, max_tokens, stop?, json_schema?,
    #                    cache_breakpoints?  (ignored if unsupported)
    # CompletionResult: text | tool_calls[], usage {in, out, cached_in}, stop_reason

class ProbeResult(TypedDict):   # run once at backend registration
    measured_context: int        # verified, not claimed
    tool_call_fidelity: float    # % well-formed on a 20-case probe suite
    json_fidelity: float
```

Backends ship as adapters: `AnthropicBackend`, `OpenAIBackend`, `LocalBackend` (OpenAI-compatible server: vLLM / llama.cpp / Ollama). Registration runs a **capability probe** — never trust the config file's claims: send a known-length prompt to verify the window, run a 20-case tool-calling fidelity suite. *Rejected alternative: LiteLLM as the abstraction — it normalizes the API shape but not capability negotiation, token counting, or degradation policy, which is where the actual difficulty is; we wrap raw SDKs instead (a LiteLLM transport under our adapter is an acceptable implementation detail).*

### Capability heterogeneity → harness-side shims

| Gap | Shim |
|---|---|
| No native tool-calling | `ToolShim`: tools rendered as a prompt section; model emits a fenced JSON block; parsed with retry-on-malformed (max 2 retries, charged to ledger). If `supports_json_schema`, use constrained decoding instead — malformed rate goes to ~0. |
| No prompt caching | `CacheShim` becomes a no-op **and** the Context Packer switches from "big stable prefix, reused across calls" to "minimal prefix, per-call evidence" — with no cache there is no discount for repetition, so repetition is eliminated instead. System prompt drops from ~2k to ~700 tokens (tool docs compressed to signatures). |
| Different tokenizers | Per-backend `count_tokens`; where no exact tokenizer is available, calibrated bytes-per-token estimate **plus a 10% packing safety margin** (see Risk 6). All stored artifacts record sizes in bytes; token budgets are computed per-backend at query time. Nothing in the index is denominated in any model's tokens. |
| Small window (8k) | Budget ladder below. |
| Zero-marginal-cost self-hosted | Ledger prices calls at `host_cost_per_hour / measured throughput`; budget cap then effectively caps wall-clock. |

### Degradation ladder (C1: 8k window, no caching, no native tools)

Fixed budget split at 8k: **system+tools 700 · task+plan-state 500 · evidence 5,500 · output reserve 1,300.**

1. Evidence enters as **cards and skeletons, never whole files**; any single evidence item > 1,200 tokens is elided to its skeleton (signatures + the relevant span).
2. Multi-item judgments become **map-reduce batches** (§7 S4/S5) — N small calls with a pinned ~600-token bridge artifact instead of one big call.
3. Loop state (what's been established so far) is carried as a rolling **~400-token structured scratch summary**, re-written by the harness (not re-generated by the model) each step from the ledger of tool results.
4. Strategies in the menu that require large windows are greyed out; the planner never selects them.

The same machinery runs at 200k — the ladder is parameterized by `caps()`, not a separate code path. *Rejected alternative: maintaining a separate "small-model mode" — two code paths rot; one packer with per-backend budgets is testable by just swapping caps in CI.*

---

## 2a. Context management architecture

The mechanics beneath both the degradation ladder (§2) and the strategy menu (§4). One decision drives everything else:

**The window is a rendered view, not a transcript.** The harness maintains a durable **session ledger** on disk — every tool call, tool result (by ID, not blob), model output, and structured finding, unbounded. Each model call's context is *assembled fresh* from the ledger by the Context Packer; nothing "stays in context" by default — things are selected into the next call. *Rejected alternative: append-only chat history with periodic compaction (the standard chat-agent pattern) — history grows monotonically, spends window on stale evidence, forces lossy emergency summarization at unpredictable moments, and makes call N's quality depend on the eviction luck of calls 1…N−1. Assembly-per-call replaces compaction entirely.*

### Window anatomy — six zones, packed in this order

| Zone | Contents | Written by | 8k budget | 200k budget |
|---|---|---|---|---|
| 1. Stable prefix | System prompt, tool docs (full or signature-compressed per CacheShim) | Static | 700 | ~3,000 (+ working-set repo cards) |
| 2. Task frame | Original query, active strategy, budget status | Harness | 300 | 1,000 |
| 3. Scratch state | Established facts: resolved FQNs, verdicts so far, open questions | **Harness-rendered** from ledger (templated from structured findings — deterministic, free, no drift) | 200 | 2,000 |
| 4. Pinned bridges | Contract sheets, per-repo digests for the current phase | Model-written, schema-validated, costed | (inside zone 5) | 3,000 |
| 5. Evidence | This step's fresh tool results, skeletonized/packed to fit | Index tools | 5,500 | ~150,000 |
| 6. Output reserve | — | — | 1,300 | 8,000 |

Zone budgets are `f(caps.context_tokens)`: fixed fractions with floors and ceilings, so the 8k and 200k columns are two evaluations of one function, not two configurations.

### Evidence lifecycle: fetched → judged → distilled → evicted

A tool result enters exactly one call's evidence zone. Its *contribution* survives as a structured finding in the ledger (verdict + citation IDs); the raw bytes are evicted and never re-enter. Eviction is safe because the index is local and addressable — anything can be re-fetched by ID in milliseconds if a later step needs the raw form. This is why the ledger stores IDs and verdicts, not blobs, and why context never accumulates.

Two kinds of compression, kept distinct:
- **Scratch state (zone 3)** is rendered by harness code from the findings table — zero tokens, deterministic, regenerated every call. The model is never asked to summarize its own history. *Rejected alternative: model-written running summaries — they drift, cost a call each time, and silently drop constraints.*
- **Bridge artifacts (zone 4)** — digests, contract sheets, findings tables — are model-written compressions with harness-defined schemas, created only where a strategy explicitly calls for one (S1's per-repo digests, S5's contract sheet). They are priced into the strategy estimate, not emergency measures.

### Map-reduce isolation

Worker calls get **no history**: zones 1, 2, 4 plus their batch only. Worker outputs are structured findings merged into the ledger; the reducer sees the findings table, never raw evidence. Context per worker is O(1) in corpus size, which is what makes 1,800-ref and 40-repo queries flat-cost per item.

### Cache interaction

With caching: zones 1–2 (and zone 4 in map phases) are kept **byte-identical across calls**, cache breakpoints placed after them; varying batch content always packs last. Without caching (C1): stability buys nothing, so the packer minimizes the prefix instead (§2 CacheShim row). Same packer, one flag.

### Overflow discipline

The pack is verified with the backend's exact `count_tokens` (plus the 10% margin for approximate tokenizers) *before* send. An item that doesn't fit degrades in order: skeletonize → truncate with an elision marker → defer to the next batch. Elision markers carry the retrieval ID — `… [1,240 tokens elided: fetch repo@sha:path:120-310]` — so the model's recourse to missing content is a tool call, not a guess.

### Checkpoint / resume

Ledger + current scratch render *is* the complete session state. The budget-cap halt (§5) and any crash resume from it; no context window contents need to survive a restart.

---

## 3. Ingestion & retrieval architecture (R2, C3)

### Structural index (compiler-grade facts)

- **Per-file parse:** tree-sitter for all languages → symbols (defs), imports, function outlines ("skeletons": signatures + docstrings, no bodies).
- **Precise cross-file resolution:** SCIP indexers where available (scip-typescript, scip-python, scip-go, scip-java) → fully-qualified symbol IDs, exact find-refs, implements/overrides edges. Repos whose SCIP indexing fails (no build, exotic setup) fall back to tree-sitter + name-based resolution, and are **flagged `precision: fuzzy` in every tool result** so the agent (and user) knows. *Rejected alternative: a live LSP server fleet — operationally untenable for 1,000 repos; offline SCIP snapshots give the same answers and re-index incrementally.*
- **Call graph:** static edges from SCIP within a language; **cross-service edges** (HTTP routes, gRPC service defs, queue topics) extracted by dedicated matchers over route registrations, `.proto` files, and IaC/config — stored as `edge_kind: rpc_heuristic` with a confidence score, never presented as compiler facts. This is the weakest subsystem and is named as Risk 1.
- **Dependency graph:** parse manifests (package.json, go.mod, pyproject/requirements, pom/gradle, terraform lock files) into a DuckDB table `(repo, dep_name, version_constraint, resolved_version, manifest_path)`. "Which repos depend on X at <Y" is a SQL query — zero LLM tokens.

### Semantic index

- Chunking: syntax-aware, one chunk per function/class (split at ~1,500 bytes if larger), plus one chunk per file header/docs. Chunk boundaries are stored in bytes and are **model-independent** — a chat-model swap never re-chunks (see S3).
- Embeddings: one **fixed, pinned embedding model** (assumption: a hosted code-embedding model at ~$0.02–0.13/M tokens, or a local gte/jina-code model at compute cost), deliberately decoupled from the chat backend. *Rejected alternative: embed with whatever chat backend is configured — would force full re-embedding on every model swap and most chat backends aren't embedding models anyway.*
- **Summary cards** (LLM-generated, the only LLM step in ingestion): ~100-token cards per file and per module/package, plus one per repo ("what this repo is, key entry points, key symbols"). Cards power cheap routing and the 8k mode. Generated lazily/asynchronously — queries never block on card generation (§6).

### Grounding enforcement (R2)

1. **Closed-world tools.** The model has no free-text knowledge channel about the corpus; every code fact it sees arrives from an index tool result, and every tool result carries canonical IDs (`repo@sha:path:line-span`, `scip:<repo>/<pkg>#Symbol`).
2. **Citation-required answers.** The answer schema requires every claim about code to carry an ID. The **Grounding Verifier** (harness code, post-generation) resolves every cited ID against the index at the answer's snapshot SHAs; a claim whose ID doesn't resolve, or that names a symbol absent from SymbolDB, is stripped and the answer is annotated ("1 unverifiable claim removed") — repeated failures fail the query rather than emit fiction.
3. **Existence probes.** When the model *proposes* a symbol name mid-loop (e.g., guessing an API), the planner forces a `symbol_lookup` before the name may appear in any later reasoning step; lookups that miss return "no such symbol" plus nearest matches, which is fed back verbatim.

*Rejected alternative: constrained decoding over the symbol vocabulary — not portable across backends and the vocabulary is millions of entries; post-hoc verification is backend-agnostic and cheap.*

### The 5M-LOC monorepo (C3)

Treated as **~50–200 virtual repos** sharded by build-graph boundaries (Bazel/Pants packages if present; else top-level directory heuristics + ownership files). Each shard gets its own SQLite/vector shard, merkle subtree, and cards, so incremental indexing and retrieval scale with shard size, not repo size. The cross-repo DepGraph holds inter-shard edges exactly like inter-repo edges, so cross-shard queries reuse all multi-repo machinery. SCIP indexing runs per-shard where the build graph allows, whole-repo where it doesn't (SCIP output is still splittable by path). Find-refs on hot symbols (10k+ refs) is answered by the index with **pre-aggregated counts + pagination** — the raw list never streams into the agent loop (see S4 for how large ref-sets are consumed).

---

## 4. Context optimization menu (R4)

User sets a default policy in config; `--strategy` overrides per run. The planner auto-selects within the allowed set when set to `auto`.

| # | Strategy | What enters context | Recall | Precision | Cost/query (assumed, mid-tier API model) | Latency | Freshness | Min model |
|---|---|---|---|---|---|---|---|---|
| 1 | **Structural-skeleton** (default for lookup/refs) | Symbol cards, signatures, ref lists, graph slices — near-zero raw code | Med (misses semantic paraphrase) | **High** (compiler facts) | ~$0.01–0.10 | Low (1–5 calls) | **Live** (index is incremental) | 8k, no tools |
| 2 | **Semantic-RAG** | Top-k embedded chunks + skeletons | High for "where is X handled" phrasing | Med (embedding noise) | ~$0.05–0.30 | Low–Med | Chunks live; ranking can lag mins | 8k |
| 3 | **Card-hierarchy routing** (repo→module→file cards, drill down) | Cards only until leaf level | Med | Med | **~$0.01–0.05** | Low | Cards lag (lazy regen, §6) — stale cards flagged | 8k |
| 4 | **Map-reduce deep-read** | Raw code in batches through worker calls, digests upward | **High** | High (reads actual code) | ~$0.50–5 | **High** (10–100+ calls) | Live | 8k (that's the point) |
| 5 | **Big-window bulk load** | Whole module/shard verbatim (up to ~150k tokens) | **High** | High | ~$0.50–2 per load (≈150k × assumed $3/M input) | Med (few calls, big ones) | Live | **≥200k window**; caching strongly advised |
| 6 | **Agentic navigation** (auto: planner mixes 1–4 per step) | Whatever each step needs | High | High | ~$0.10–2 | Med | Live | 8k (degrades per §2) |

Composition rule: 1–3 are *finders*, 4–5 are *readers*; real queries pipeline a finder into a reader. The 8k/no-cache backend gets {1, 2, 3, 4, 6}; strategy 5 is greyed out. Cost columns are estimates under the pricing assumptions of §5 — the estimator recomputes them per-backend at plan time.

---

## 5. Cost model (R3, C2)

### Corpus assumptions (stated as assumptions, ±2×)

- 1,000 repos: 850 small (~15k LOC avg) + 140 large (~250k LOC avg) + 10 huge (~900k LOC avg incl. the 5M monorepo) ⇒ **~60M LOC total**.
- **~10 tokens/LOC** for code ⇒ **~600M source tokens**.
- ~150 LOC/file ⇒ **~400k files**.
- API pricing assumptions (mid-2026, *assumed, verify at build time*): small-tier LLM $1/M in, $5/M out; mid-tier $3/M in, $15/M out; embeddings $0.05/M.

### Cost class (i): initial index build — worked estimate

| Component | Arithmetic | Cost |
|---|---|---|
| Structural (tree-sitter + SCIP) | CPU only: 60M LOC at ~5–10k LOC/s/core, 16 cores ⇒ ~1–3 hours wall | **~$5–20** compute |
| Embeddings | 600M tokens × $0.05/M | **~$30** (range $12–80 across providers) |
| Summary cards, small-tier LLM | in: 600M × $1/M = $600; out: 400k files ×100 tok + ~40k modules ×150 tok ≈ 46M × $5/M = $230 | **~$830** |
| **Total (small-tier cards)** | | **≈ $900** (range ~$650–1,100) |
| (Variant: mid-tier cards) | in $1,800 + out $690 | ≈ $2,500 total |
| (Variant: skip cards entirely) | strategy 3 unavailable; 8k mode noticeably worse | **≈ $50** total |

**Biggest cost lever, named: the summary-card pass — what fraction of the corpus gets LLM-summarized and with which model.** It is >90% of build cost; structural + embedding indexing is nearly free by comparison. The shipped default: cards for every module/repo, file-level cards only for files that are imported from outside their own module (~30% of files), cutting the card pass to roughly ~$350.

### Cost class (ii): incremental re-indexing

Assumption: ~300 merges/day org-wide × ~500 changed LOC ⇒ ~150k LOC/day ≈ 1.5M tokens/day. Re-parse (free), re-embed (1.5M × $0.05/M ≈ $0.08), regenerate touched cards (~1.5M in + ~1M out at small-tier ≈ $6.5). **≈ $5–10/day (~$200/month)** — indexing steady-state is noise; per-query cost dominates ongoing spend.

### Cost class (iii): per-query

Estimator inputs: query class (from planner), strategy, backend `caps()` pricing, historical actuals for that (class, strategy) pair. Output shown before the run:

```
Estimate: $0.40 – $1.80  (impact-analysis, strategy=auto, claude-sonnet-5)
Assumes: 15–45 model calls, ~8k in / 600 out per call, 60% cache hit.
Budget cap: $3.00.  Proceed? [y/n/always]
```

After the run: actuals per call, split by input/cached/output tokens, and estimate error (feeds the historical table).

### Budget cap enforcement mid-run

The Cost Ledger holds the cap. Before **every** model call: `reserve = exact_input_tokens × price_in + max_tokens × price_out`; if `spent + reserved > cap`, the call does not fire. Instead the planner executes the downgrade policy in order: (1) switch remaining steps to a cheaper strategy (5→4→3/1), (2) shrink batch sizes/max_tokens, (3) **halt with a checkpoint**: partial answer, everything established so far with citations, and a resume token that continues from the ledger state under a raised cap. Reservations are released on completion (actual ≤ reserved by construction). Index-tool calls are free and never blocked.

---

## 6. Freshness & staleness (C4)

The SLA is met because **incremental cost is proportional to churn, not corpus size** (§5-ii: ~1.5M tokens/day total).

- **Repo Watcher:** webhook-triggered fetch where the Git host allows it; otherwise adaptive polling — repos with a commit in the last 7 days polled every 10 min, others every 6–24 h. A fetch is a cheap `git fetch` + merkle-root comparison; no change ⇒ no work.
- **Delta pipeline:** changed blobs → re-parse → re-embed → SymbolDB/RefsDB/vector shard updated, typically **seconds to a few minutes** after fetch. Structural + semantic layers are therefore live well inside 1 h.
- **Cards refresh lazily:** touched cards are marked `stale` immediately (cheap) and queued for async regeneration. A query that would use a stale card gets it **flagged**, and the planner substitutes the live skeleton/chunks for that node — correctness never depends on card freshness, only strategy-3 cheapness does.
- **Query-time freshness guard:** every answer is stamped with the per-repo snapshot SHAs it used. If any touched repo's last successful fetch is older than 1 h, the harness forces a fetch + delta-index *before answering* (the delta is small, so this adds seconds, not a re-index). This converts the SLA from "hope the poller kept up" to a checked invariant, and the stamp makes violations visible rather than silent.

*Rejected alternative: scheduled full re-index of hot repos hourly — recomputes 99% unchanged data and still misses the 59th minute; delta + query-time guard is both cheaper and strictly fresher.*

---

## 7. Scenario walkthroughs

### S1 — Answer spans ~40 repos without cost/context explosion

Query: "trace a request from gateway to data layer." Planner runs **routing before reading**: DepGraph + rpc-heuristic edges + repo cards select and *rank* candidate repos (index-side, zero tokens) → typically 40 candidates. The loop uses **iterative deepening with per-repo digest caps**: process the top 10 repos first; for each, gather evidence via strategy 1/2 and compress to a ≤400-token per-repo digest (map workers); the reducer assembles the trace and identifies gaps ("the hop between billing-gw and ledger-svc is unresolved") → only gap-relevant repos from the next tier are processed. Hard caps: 400 tokens/repo digest, 40 repos ⇒ ≤16k tokens of digests total (chunked into batches on an 8k backend), and the budget cap backstops the loop. Cost scales with *relevant* repos, not candidates: typically 10–15 repos actually read, ~$0.50–2.

### S2 — Same symbol name in two repos

There is no name-keyed lookup in the system: SymbolDB keys are FQNs — `scip:repo-a/pkg/claims#Validator` vs `scip:repo-b/billing/legacy#Validator`. `symbol_lookup("Validator")` returns *both* candidate cards (repo, package, language, signature, one-line doc, ref-count) and the loop must pick an FQN before `find_refs` is callable. Disambiguation is usually automatic: the resolver ranks by the query's context — repos already in the working set, DepGraph reachability from mentioned repos, language. If ambiguity survives ranking, the model is shown both cards (~300 tokens) and chooses, or the answer covers both explicitly. Fuzzy-tier repos (no SCIP) can't guarantee FQN precision — their candidates carry `precision: fuzzy` and the answer says so.

### S3 — Mid-project swap: 200k API model → 8k open-weight

**Recomputed: nothing in the index.** Chunks are byte-bounded and model-independent; embeddings belong to the pinned embedding model; cards, graphs, and SQLite shards are text + IDs. This is the payoff of §3's decoupling decisions. What changes, all at query time:

1. `caps()` swap → Context Packer rebudgets (8k split per §2); ToolShim activates (prompted JSON + probe-measured fidelity); CacheShim no-ops and prompt structure switches to minimal-prefix.
2. Token accounting switches to the new tokenizer (or calibrated approximation + 10% margin).
3. Strategy 5 greys out; planner defaults shift toward 1/3 + map-reduce 4.
4. Cost estimator re-prices: per-token cost may drop to ~0 (self-hosted `host_cost_per_hour` amortization), but call *counts* rise 2–5× (map-reduce replaces bulk loads) and latency estimates rise accordingly; historical (class, strategy) actuals for the old backend are kept but not applied to the new one until it accrues its own.
5. A one-time probe run validates the claimed window and tool fidelity before the backend is usable.

### S4 — 1,800 refs, 40 repos, 8k window, answer is the few auth-checked call sites

Budget per call (from §2 ladder): 700 system · 500 task/state · 5,500 evidence · 1,300 output.

**Steps 1–4 are harness code, zero model tokens:**
1. `symbol_lookup(name)` → two FQN candidates (the S2 collision).
2. Disambiguation by resolver ranking (query context names the sink's repo/service); if ranking is not decisive, one small model call: both symbol cards + task ≈ 1.7k tokens → pick FQN. Assume 1 call.
3. `find_refs(fqn)` → 1,800 refs. The raw list never enters context. Harness fetches each call site's snippet + enclosing function signature + call-path features (from CallGraph: does the path to the sink traverse any candidate guard function?).
4. **Shape clustering:** normalize snippets (strip local identifiers/whitespace), hash → the ~1,797 near-identical sites collapse; assume **~23 clusters**, each with a representative + member count. Also fetch the auth predicate's definition skeleton (~400 tokens) — from the query if named, else one probe call against candidate guards found in step 3's path features.

**Model calls:**
5. **Map (2 calls):** per call — system 700 + task 500 + auth-predicate skeleton 400 + **12 cluster representatives × ~350 tokens** (snippet, enclosing signature, path-to-sink summary, member count) ≈ 7.8k in; output: per-cluster verdict `{cluster_id, passes_auth: y/n/unclear, evidence_line}` ≈ 400 tokens. 23 clusters ⇒ 2 calls.
6. **Verify (1–2 calls):** clustering can hide heterogeneity (Risk 2), so for every cluster judged `passes_auth` or `unclear`, sample 2–3 *non-representative members* and re-judge individually — same packing, ~1 call for the expected 3–4 flagged clusters; also confirms the "irrelevant" verdict on the two largest negative clusters by sampling 2 members each.
7. **Reduce (1 call):** system 700 + task 500 + verified positives with full snippets and path evidence (assume 5 sites × ~500) + negative-cluster summary table ~600 ≈ 4.3k in → final answer ~800 out.

**Total: ~5–6 model calls, ~30–40k tokens end-to-end** (≈$0.10 at the assumed small-tier pricing; minutes on a local model). Grounding Verifier then resolves all cited site IDs at the snapshot SHAs. The other symbol's refs were never fetched — disambiguation preceded find-refs.

### S5 — "What breaks if I change IFoo in repo A?" when the two sides can't co-reside

The bridge is a **contract sheet**: a harness-schema'd, model-written compression of repo A's side, small enough to pin in every repo-D call.

1. **Phase A (1–2 calls):** context = IFoo's definition (~1.5k) + invariant sources found by the harness: doc comments, the interface's tests, assertion sites (~2.5k skeletonized) + the user's proposed change + task → model emits the contract sheet ≈ **600 tokens**: methods/signatures, pre/postconditions, stated invariants, and the change expressed as a delta ("`getBar()` may now return null; ordering guarantee on `items()` dropped").
2. **Enumeration (harness, 0 tokens):** SCIP `implements` edges → concrete impls in repo D (assume 7); `find_refs` on each changed member → call sites (assume 120), shape-clustered per S4 to ~20 shapes.
3. **Phase D map (~4 calls at 8k):** each call = system 700 + **pinned contract sheet 600** + task 400 + 3–4 impls/site-clusters as skeleton-plus-relevant-span (~1.2k each) ≈ 7.5k → per-item finding `{item, breaks: y/n/maybe, which_invariant, evidence}`.
4. **Back-edges when needed:** if a repo-D finding raises a question the sheet can't answer ("does the contract permit empty results?"), the harness re-enters repo A with *that specific question* + the relevant definition span (~2k) — a targeted lookup, never co-residence of both corpora. Expect 0–2 such calls; the answer is appended to the sheet for subsequent batches.
5. **Reduce (1 call):** findings table (structured, ~1.5k) + contract sheet → impact report grouped by invariant violated, every entry citing impl/call-site IDs; verifier checks them.

At no point do repo A's and repo D's code bodies share a window — only the 600-token sheet crosses, and questions flow back as single lookups. On a 200k backend the same plan runs with bigger batches (fewer calls), not a different algorithm.

### Total: ~8–10 calls, ~60k tokens (~$0.15 small-tier).

---

## 8. Phased build plan

- **M0 (wk 1–2) — walking skeleton.** CLI, one Anthropic backend, tree-sitter parse + ripgrep over one repo, agentic loop with 3 tools (lookup/grep/read-span), Cost Ledger with per-call metering and a hard cap. *Exit: grounded single-repo Q&A with cost report.*
- **M1 (wk 3–6) — precise structural core.** SCIP integration for the 4 languages, FQN SymbolDB/RefsDB/CallGraph in per-repo SQLite, Grounding Verifier, citation-required answer schema, pre-run estimator v1. *Exit: first useful version — S2-class disambiguation works on real repos.*
- **M2 (wk 7–10) — semantic layer + menu.** Pinned embedding model, LanceDB shards, summary cards + card store, strategies 1/2/3/6 selectable, estimate-vs-actual history. *Exit: strategy menu live with measured tradeoffs.*
- **M3 (wk 11–14) — fleet scale.** Ingestion of all 1,000 repos, DepGraph in DuckDB, dependency-version queries, repo router + iterative deepening (S1), Repo Watcher + delta pipeline + freshness guard (C4). *Exit: S1 passes; SLA dashboard green on a busy week.*
- **M4 (wk 15–18) — model heterogeneity.** OpenAI + local backends, capability probe, ToolShim/CacheShim, 8k budget ladder, map-reduce workers, shape clustering. *Exit: S3 swap and S4/S5 on an 8k local model as scripted acceptance tests.*
- **M5 (wk 19–22) — monorepo + hardening.** Shard the 5M-LOC repo by build graph, pre-aggregated hot-symbol refs, golden-query eval suite (~50 queries with known answers) run per-release, cost-calibration pass against real bills. *Exit: C3 first-class; estimator error <2× on the golden suite.*

---

## 9. Risks & open questions

1. **Cross-service trace quality (top risk).** "Gateway → data layer" hops cross HTTP/gRPC/queue boundaries that no compiler index captures; our route/proto/IaC matchers are heuristics with unknown precision on this org's conventions (dynamic route registration, service meshes, string-built topics will produce both false and missing edges). Mitigation: confidence-scored edges, answers that mark heuristic hops explicitly, and an early M3 spike on 5 real traces to measure hit rate before promising S1-class answers. If precision is poor, traces become "verified within services, candidate hops between them."
2. **Shape clustering false negatives (S4).** If the auth check lives *outside* the normalized snippet-plus-path window (e.g., enforced by a decorator applied in a different file, or middleware bound in config), a true positive collapses into an "irrelevant" cluster and sampling won't catch it because the cluster really is homogeneous — homogeneously mis-scoped. Mitigation: path features include decorator/middleware chains from the CallGraph; residual risk acknowledged and surfaced as a stated assumption in answers ("auth detected via direct call-path analysis").
3. **SCIP coverage across 1,000 repos.** scip-java (and sometimes scip-go) needs a successful build; a realistic fleet has 10–30% of repos that won't build cleanly in our indexer sandbox. Those land in the fuzzy tier permanently, degrading exactly the precise-refs queries the system is sold on. Measure the actual fuzzy-tier percentage in M3 week 1; if >25%, invest in per-ecosystem build shims before M4.
4. **Prompted tool-calling on small local models.** Probe suites measure fidelity, but a model at 80% well-formed JSON burns budget on retries and can silently mis-parameterize a lookup (wrong FQN → confidently wrong grounded answer). Mitigation: constrained decoding whenever the server supports it; below a fidelity floor (~90%), the backend is restricted to map-worker roles under a capable planner… which contradicts "any backend runs the whole system" — accepted as an honest degradation, but it's a product-behavior decision to confirm.
5. **Stale cards on hot repos.** Lazy card regeneration means strategy 3 quietly loses its cheap-routing value exactly on the most-queried repos. The fallback (skeletons) is correct but costs more, so the *estimator* drifts optimistic for hot repos. Mitigation: priority queue regeneration for repos with recent queries; estimator uses staleness-aware pricing.
6. **Token-count mismatch busting the 8k pack.** Approximate tokenizers for local models err ±15%; an overflow at 8k truncates evidence mid-snippet and can flip a judgment. The 10% margin plus hard item-level truncation bounds it, but 10% of 8k is 800 tokens of lost evidence per call — measurable quality tax on exactly the weakest backends.
7. **Corpus/pricing assumption error.** The §5 estimate rests on assumed LOC distribution (±2×), 10 tokens/LOC, and assumed 2026 API prices. The build-time mitigation is cheap: index 20 sample repos in M0, extrapolate, and re-print the C2 table with measured numbers before the full build is triggered.
8. **Open questions for the org:** (a) Does the monorepo have a Bazel/Pants build graph, or do we shard by directory convention? (b) Are Git-host webhooks available, or is polling the only option (affects worst-case freshness margin)? (c) Is there an artifact registry (Artifactory etc.) to seed resolved dependency versions, or do we trust lockfiles alone? (d) Confirmation of the embedding model choice to pin — swapping it later is the one thing that *does* force a full ~$30–80 re-embed plus vector rebuild.
