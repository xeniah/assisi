# Atlas — Implementation Plan, rev 2 (agent-executable)

**Audience:** an implementing agent (Claude Code, Copilot, etc.). Every decision needed to build is made here — language, libraries, schemas, interfaces, algorithms, milestone gates. Where a number is an assumption it is labeled `ASSUMPTION` and must be replaced by a measured value at the milestone that produces it.

## 0. Context and what changed from rev 1

Atlas is a read-only reasoning agent over ~1,000 Git repos (~60M LOC `ASSUMPTION ±2×`, one 5M-LOC monorepo, ~300 merges/day, TS/Python/Go/Java + config/IaC). It answers deep cross-repo questions ("where is claims validation enforced," "trace gateway → data layer," "what breaks if IFoo changes," "which repos depend on X < Y") grounded in indexed code. It never writes, merges, or deploys. Single trusted user, CLI. Backing LLM is user-configurable across extreme heterogeneity (1M-context API model ↔ 8k local model, no tool-calling, no caching).

Rev 2 incorporates the rev-1 post-mortem. The seven changes, so the implementer knows what is deliberate:

1. **Eval-first.** The golden-query harness is milestone 0, not milestone 5. Every quality number in this document (strategy recall/precision, cluster counts, trace accuracy) is a prediction until `atlas eval` replaces it; every milestone gates on eval output.
2. **No upfront LLM summarization.** Rev 1 spent ~$830 of a ~$900 build on summary cards for repos that may never be queried. Rev 2 generates cards lazily on first query touch. Upfront build cost drops to ~$20–50 (compute only).
3. **Demand-driven precise indexing.** Structural tier-0 (free, fuzzy) covers all repos upfront; precise SCIP indexing is built for repos as queries touch them, seeded with a top-50 list. Rev 1 built all 1,000 before knowing the usage distribution.
4. **Cross-service edges get real evidence.** "Trace a request" hops service boundaries no compiler index sees. Rev 2 ingests observability/config evidence (OTel service graph, gateway/mesh config, OpenAPI/proto) with static heuristics as the *last* resort, not the only mechanism.
5. **Capability floors, not just packing.** An 8k local model's real limitation is judgment quality, not window logistics. The backend probe now measures code-judgment accuracy, and strategies declare minimum judgment scores. Degraded mode degrades *accuracy visibly*, not silently.
6. **Bounded freshness guard.** Query-time staleness triggers a parallel fetch with a 30s wall-clock budget; repos that miss the budget are answered at their recorded SHA with an explicit staleness stamp, instead of blocking the answer indefinitely.
7. **One storage engine.** SQLite (+ `sqlite-vec` for vectors) everywhere. Rev 1's SQLite/DuckDB/LanceDB zoo is gone.

Unchanged from rev 1 (they survived the critique): the harness does all deterministic work and the model only judges pre-filtered evidence; the context window is a per-call rendered view over a durable session ledger, never an append-only transcript; symbol lookup is keyed by fully-qualified IDs; cross-corpus reasoning uses schema'd bridge artifacts (contract sheets); the embedding model is pinned and decoupled from the chat backend; grounding is enforced by closed-world tools plus post-generation citation verification.

---

## 1. Tech stack (pinned decisions)

| Choice | Decision | Rejected alternative (one line) |
|---|---|---|
| Language | Python ≥3.12, `uv` for env/deps | Rust/Go — SCIP tooling, tree-sitter bindings, and every LLM SDK are friction-free in Python; perf-critical paths are in the C extensions anyway |
| Parsing | `tree-sitter` + `tree-sitter-language-pack` | Per-language native parsers — one API across TS/Py/Go/Java beats four toolchains |
| Precise index | SCIP indexers (`scip-typescript`, `scip-python`, `scip-go`, `scip-java`) invoked as subprocesses, protobuf output parsed with `scip` proto bindings | Live LSP fleet — operationally untenable at 1,000 repos |
| Storage | SQLite via stdlib `sqlite3`, one DB file per repo-shard + one global `atlas.db`; vectors via `sqlite-vec` extension | DuckDB/LanceDB — three engines was operational surface without a measured need |
| Embeddings | Pinned model, default `voyage-code-3` (`ASSUMPTION` on availability/pricing; config-swappable but a swap forces re-embed) | Embedding with the chat backend — forces re-embed on every chat-model swap |
| LLM SDKs | `anthropic`, `openai` (also covers vLLM/llama.cpp/Ollama via OpenAI-compatible endpoints) | LiteLLM — normalizes API shape but not capability negotiation, which is where the difficulty lives |
| Text search | `ripgrep` subprocess | Indexed trigram search — rg on local clones is fast enough (measure at M1; revisit only if eval latency fails) |
| CLI | `typer` | argparse — subcommand ergonomics |
| Config | `atlas.toml` in workspace root, `pydantic` models | env vars — too many knobs |

Workspace layout the implementer creates:

```
atlas/
  pyproject.toml
  atlas/
    cli.py                 # typer app: init, index, watch, query, eval, backend, cost
    config.py              # pydantic models for atlas.toml
    model/
      base.py              # ModelBackend protocol, ModelCaps, CompletionRequest/Result
      anthropic_backend.py
      openai_backend.py    # also serves local OpenAI-compatible servers
      probe.py             # capability + judgment probe suites
      shims.py             # ToolShim (prompted tool-calling), CacheShim
      tokens.py            # per-backend counting + calibrated approximation
    context/
      ledger.py            # session ledger (SQLite-backed)
      packer.py            # zone assembly, overflow discipline
      bridges.py           # bridge-artifact schemas + validation
    ingest/
      registry.py          # repo registry, clone management, merkle trees
      tier0.py             # tree-sitter parse: symbols, skeletons, imports, manifests
      tier1.py             # SCIP invocation + protobuf → SQLite load
      tier2.py             # chunking + embedding
      cards.py             # lazy LLM summary cards
      services.py          # cross-service edge extraction (OTel/config/proto/heuristic)
      monorepo.py          # shard detection + per-shard routing
      watcher.py           # poll/webhook delta pipeline
    index/
      store.py             # DB open/migrate, per-shard routing
      symbols.py refs.py graph.py deps.py vectors.py
    query/
      planner.py           # query classification, strategy selection
      loop.py              # agentic loop + map-reduce workers
      tools.py             # the closed-world tool set (§6.3)
      verifier.py          # grounding/citation verification
      estimator.py         # pre-run cost estimate, actuals reconciliation
    cost/
      ledger.py            # cost events, reservations, budget cap
      pricing.py           # price table (config-supplied, never hardcoded as fact)
    eval/
      harness.py           # golden-query runner + metrics
      golden/              # *.yaml golden queries
  tests/                   # pytest; each module gets unit tests, milestones add e2e
```

---

## 2. Evaluation harness (build FIRST — M0)

Everything downstream gates on this. `atlas/eval/harness.py` + `atlas eval` CLI.

**Golden query format** (`eval/golden/*.yaml`):

```yaml
id: auth-gated-callsites-01
class: find-refs-filtered        # lookup | refs | trace | impact | deps | refs-filtered
query: "Which call sites of ChargeService.execute pass an auth check first?"
repos: [payments-api, billing-core]          # ground-truth scope
expected:
  must_cite: ["payments-api@*:src/handlers/charge.ts:88-95", ...]  # IDs, sha-wildcarded
  must_not_cite: ["billing-core@*:legacy/charge.ts:*"]             # the homonym trap
  must_state: ["auth is enforced via requireScope decorator"]      # graded by string/LLM match
grading: citations              # citations | citations+judge
max_cost_usd: 2.00
```

**Metrics per run:** citation precision/recall vs `must_cite`/`must_not_cite`, statement accuracy, unverifiable-claim count (must be 0 — the verifier strips them, so >0 means verifier bug), cost actual vs estimate ratio, wall-clock, per-strategy breakdown. Output: one JSON report per run committed to `eval/reports/`; `atlas eval --compare <a> <b>` diffs two reports.

**Corpus for M0:** 20 real repos sampled across the size distribution + 2 synthetic repos constructed to encode the scenario traps (S2 homonym, S4 1,800-near-identical refs, S5 interface/impl split). Synthetic repos live in `tests/fixtures/` and are generated by a script so their ground truth is exact. ~50 golden queries total by M2, ≥8 available at M0.

**Gate rule used by every later milestone:** "eval passes" means citation precision ≥ the milestone's stated floor *and* no regression >2 points vs the previous report on any metric.

---

## 3. Model plane (R1, C1)

### 3.1 Interface (implement exactly; this is the contract everything else compiles against)

```python
# atlas/model/base.py
class ModelCaps(TypedDict):
    model_id: str
    context_tokens: int              # PROBED, not claimed
    max_output_tokens: int
    native_tool_calling: bool
    supports_json_schema: bool       # constrained decoding
    supports_prompt_caching: bool
    tokenizer: str                   # "anthropic" | "tiktoken:o200k" | "hf:<repo>" | "approx"
    price_in_per_mtok: float | None  # None => self-hosted
    price_out_per_mtok: float | None
    price_cached_in_per_mtok: float | None
    host_cost_per_hour: float | None
    measured_tps: float | None
    tool_fidelity: float             # probe: % well-formed tool calls (20 cases)
    judgment_score: float            # probe: % correct on code-judgment suite (§3.2)

@dataclass
class CompletionRequest:
    messages: list[Message]
    tools: list[ToolSpec] | None
    max_tokens: int
    json_schema: dict | None = None
    cache_breakpoints: list[int] | None = None   # message indices; ignored if unsupported
    stop: list[str] | None = None

@dataclass
class CompletionResult:
    text: str | None
    tool_calls: list[ToolCall]
    usage: Usage                     # in_tokens, out_tokens, cached_in_tokens
    stop_reason: str

class ModelBackend(Protocol):
    def caps(self) -> ModelCaps: ...
    def count_tokens(self, text: str) -> int: ...
    def complete(self, req: CompletionRequest) -> CompletionResult: ...
```

`atlas backend add <name> --kind anthropic|openai|local --model <id> [--base-url ...]` registers a backend; registration **always** runs the probe before the backend is usable.

### 3.2 Probe suite (`model/probe.py`)

1. **Window probe:** binary-search known-length prompts to verify `context_tokens` (claimed values lie, especially local servers).
2. **Tool fidelity:** 20 canned tasks requiring tool calls; score well-formedness under the backend's native or shimmed protocol.
3. **Judgment probe (new in rev 2):** 15 fixed micro-tasks of the kind Atlas actually delegates — "does this call site pass through an auth check given this predicate," "does this impl violate this stated invariant," "are these two snippets semantically equivalent" — with exact expected answers, each fitting in 4k tokens. Score → `judgment_score`.

**Capability floors:** each strategy (§7) declares `min_judgment`. If the active backend scores below a floor, the planner refuses that strategy and says so: `strategy=map-judge requires judgment_score ≥ 0.85; active backend scored 0.71 — falling back to skeleton-report mode (facts listed, semantic filtering marked LOW CONFIDENCE)`. C1's "degraded, not broken" explicitly includes degraded accuracy, surfaced in the answer, never silent.

### 3.3 Shims (`model/shims.py`)

| Gap | Shim behavior |
|---|---|
| No native tool-calling | Tools rendered as compressed signatures in the prompt; model emits one fenced JSON block; parse with ≤2 retries (charged to cost ledger). If `supports_json_schema`, use constrained decoding instead. |
| No prompt caching | `cache_breakpoints` dropped; packer switches to minimal-prefix mode (§5). |
| Tokenizer unknown | `tokens.py` calibrates bytes/token on 50 corpus samples at probe time; all packing uses estimate × 1.10 safety margin. |
| Self-hosted pricing | Cost ledger prices calls at `host_cost_per_hour / measured_tps`; the budget cap becomes a wall-clock cap. |

---

## 4. Data layer (schemas — implement as SQLite migrations in `index/store.py`)

**Per-repo-shard DB** (`shards/<repo_or_shard_id>.db`):

```sql
CREATE TABLE files(path TEXT PRIMARY KEY, blob_sha TEXT, lang TEXT, loc INT, bytes INT);
CREATE TABLE symbols(
  fqn TEXT PRIMARY KEY,           -- scip:<repo>/<pkg>#Symbol  (tier0 rows use fuzzy: prefix)
  name TEXT, kind TEXT, path TEXT, span TEXT,        -- "start_line-end_line"
  signature TEXT, doc_line TEXT, precision TEXT      -- 'scip' | 'fuzzy'
);
CREATE INDEX symbols_name ON symbols(name);
CREATE TABLE refs(fqn TEXT, path TEXT, line INT, snippet_norm_hash TEXT,
                  enclosing_fqn TEXT, precision TEXT);
CREATE INDEX refs_fqn ON refs(fqn);
CREATE TABLE call_edges(caller_fqn TEXT, callee_fqn TEXT, kind TEXT);  -- 'static'
CREATE TABLE chunks(id INTEGER PRIMARY KEY, path TEXT, byte_span TEXT, kind TEXT);
CREATE VIRTUAL TABLE chunk_vecs USING vec0(chunk_id INTEGER, embedding float[1024]);
CREATE TABLE cards(scope TEXT, key TEXT, body TEXT, model_id TEXT,
                   generated_at TEXT, stale INT, PRIMARY KEY(scope, key)); -- scope: file|module|repo
```

**Global DB** (`atlas.db`):

```sql
CREATE TABLE repos(id TEXT PRIMARY KEY, url TEXT, head_sha TEXT, last_fetch TEXT,
                   merkle_root TEXT, tier INT,          -- 0..2 = highest built index tier
                   activity TEXT, loc INT);             -- activity: hot|warm|cold
CREATE TABLE shards(shard_id TEXT PRIMARY KEY, repo_id TEXT, root_path TEXT); -- monorepo
CREATE TABLE deps(repo_id TEXT, dep_name TEXT, constraint_ TEXT,
                  resolved TEXT, manifest_path TEXT);
CREATE TABLE service_edges(src TEXT, dst TEXT, kind TEXT,   -- http|grpc|queue
                           provenance TEXT,                 -- otel|gateway_cfg|openapi|proto|heuristic
                           confidence REAL, evidence TEXT); -- evidence: file:line or trace ref
CREATE TABLE query_log(id TEXT PRIMARY KEY, ts TEXT, class TEXT, strategy TEXT,
                       repos_touched TEXT, est_low REAL, est_high REAL, actual REAL);
CREATE TABLE cost_events(query_id TEXT, ts TEXT, kind TEXT,  -- llm_call|embed|card
                         model_id TEXT, in_tok INT, out_tok INT, cached_tok INT, usd REAL);
CREATE TABLE session_ledger(query_id TEXT, seq INT, kind TEXT,  -- tool_call|tool_result|finding|model_out
                            body TEXT);                          -- JSON; tool_result stores IDs not blobs
```

Canonical IDs everywhere: code spans are `repo@sha:path:start-end`; symbols are the `fqn` column. These are the only currencies the model ever sees or may cite.

---

## 5. Context engine (the rendered-window architecture)

**Invariant: no append-only transcript exists.** `context/ledger.py` records every tool call, result-by-ID, finding, and model output into `session_ledger`. `context/packer.py` assembles each model call fresh from the ledger.

**Zones, packed in order** (budgets are `f(caps.context_tokens)` — fractions with floors/ceilings; the two columns below are two evaluations of one function, assert both in unit tests):

| Zone | Contents | Written by | @8k | @200k |
|---|---|---|---|---|
| 1 Stable prefix | system prompt + tool docs (signatures if no cache) | static | 700 | 3,000 |
| 2 Task frame | query, strategy, budget status | harness | 300 | 1,000 |
| 3 Scratch state | resolved FQNs, verdicts, open questions — **templated by harness code from ledger findings**, never model-summarized | harness | 200 | 2,000 |
| 4 Pinned bridges | contract sheets / digests for current phase | model (schema-validated) | in zone 5 | 3,000 |
| 5 Evidence | this step's tool results, skeletonized to fit | tools | 5,500 | ~150,000 |
| 6 Output reserve | — | — | 1,300 | 8,000 |

**Evidence lifecycle:** fetched → judged in exactly one call → distilled to a structured finding (verdict + citation IDs) in the ledger → evicted. Re-fetch by ID is milliseconds, so eviction is always safe.

**Bridge artifacts** (`context/bridges.py`): JSON-schema'd, model-written compressions — `RepoDigest` (≤400 tok), `ContractSheet` (≤600 tok), `FindingsTable`. Created only where a strategy budgets for one; schema-validated on receipt, one retry on failure.

**Map-reduce isolation:** worker calls receive zones 1+2+4 plus their batch — no history. Workers return findings; the reducer sees the findings table, never raw evidence. Per-item context cost is O(1) in corpus size.

**Cache interaction:** with caching, zones 1–2 (and 4 in map phases) are byte-identical across calls with breakpoints after them; without caching, minimize the prefix instead. One packer, one flag.

**Overflow discipline:** verify the pack with `count_tokens` (+10% margin for approx tokenizers) before send. Oversize item: skeletonize → truncate with elision marker `…[1,240 tok elided: fetch repo@sha:path:120-310]` → defer to next batch. The marker carries the retrieval ID so missing content is a tool call away, never a guess.

**Checkpoint/resume:** ledger + scratch render is complete session state; `atlas query --resume <query_id>` continues after a budget halt or crash.

---

## 6. Ingestion & index (R2, C3) — tiered and demand-driven

### 6.1 Tiers

| Tier | What | Trigger | Marginal cost |
|---|---|---|---|
| **T0 structural-fuzzy** | clone, merkle tree, tree-sitter symbols/skeletons/imports, manifests→`deps`, service-edge extraction | `atlas index --all` upfront, all 1,000 repos | CPU only (~$20 `ASSUMPTION`: 60M LOC, 16 cores, 2–3 h) |
| **T1 structural-precise** | SCIP index → exact FQNs/refs/call edges | first query touching the repo, plus a seeded top-50 list; async upgrade, queries meanwhile run on T0 with `precision: fuzzy` flags | CPU + a build attempt per repo |
| **T2 semantic** | syntax-aware chunks (≤1,500 bytes, byte-bounded = chat-model-independent) + embeddings | first semantic-strategy query touching the repo | ~`repo_tokens × $0.05/M` `ASSUMPTION` (a 250k-LOC repo ≈ $0.13) |
| **T3 cards** | LLM summary cards (repo, module; file cards only for externally-imported files) | first routing use; refreshed via priority queue keyed on query frequency | ~100-tok cards; a 250k-LOC repo ≈ $3 at small-tier pricing `ASSUMPTION: $1/M in, $5/M out` |

Repos that fail SCIP (no clean build) stay T0 permanently and every result from them carries `precision: fuzzy`; `atlas index --report` shows the fuzzy-tier percentage (M2 gate measures it; if >25% of *queried* repos, invest in build shims then).

### 6.2 Monorepo (C3)

`ingest/monorepo.py` shards any repo >500k LOC into virtual repos: by Bazel/Pants package boundaries if build files exist, else top-level directories + CODEOWNERS. Each shard gets its own shard DB, merkle subtree, tier state, and cards. Inter-shard edges live in `service_edges`/`call_edges` exactly like inter-repo edges, so all multi-repo machinery applies unchanged. Hot symbols (>1k refs) get pre-aggregated ref counts; the raw list is paginated by the index and consumed via clustering (§8 S4), never streamed to the model.

### 6.3 Cross-service edges (rev-2 change #4)

`ingest/services.py` populates `service_edges` from ranked evidence sources, best-first:

1. **OTel/observability** — if the org exposes a service-graph API (Grafana Tempo, Jaeger dependencies endpoint) or trace export, ingest observed caller→callee pairs. `confidence 0.95`, provenance `otel`. Config: `[services.otel] endpoint = ...` in `atlas.toml`; feature is skipped if absent.
2. **Gateway/mesh/IaC config** — k8s Ingress, Envoy/Istio, API-gateway Terraform: route → backend service. `confidence 0.8`.
3. **Contracts** — OpenAPI specs and `.proto` service definitions matched to client stubs/generated code. `confidence 0.7`.
4. **Static heuristics** — route-string registration matching. `confidence 0.4`, and answers render these hops as "candidate hop (unverified)".

Trace answers must display per-hop provenance. The M5 gate measures hop accuracy on golden trace queries.

### 6.4 Grounding enforcement

1. **Closed-world tools** — the model's only channel to corpus facts; every result carries canonical IDs. Tool set (`query/tools.py`): `symbol_lookup(name|fqn)`, `find_refs(fqn, page)`, `read_span(id)`, `grep(pattern, repo|shard)`, `call_paths(from_fqn, to_fqn, max_depth)`, `dep_query(sql-ish filter)`, `service_edges(src|dst)`, `semantic_search(text, scope, k)`, `card_get(scope, key)`, `repo_overview(repo)`.
2. **Citation-required answers** — final-answer schema requires an ID per code claim. `query/verifier.py` resolves every cited ID against the index at the answer's snapshot SHAs; unresolvable claims are stripped and counted; >2 strips fails the query rather than emitting fiction.
3. **Existence probes** — any symbol name the model introduces without a tool-result provenance triggers a forced `symbol_lookup` before it may be used in reasoning; misses return "no such symbol + nearest matches" verbatim.

---

## 7. Query plane and strategy menu (R4)

`query/planner.py` classifies the query (`lookup | refs | refs-filtered | trace | impact | deps | overview`) with one small model call (or regex fast-path for `deps`), then selects a strategy from the menu subject to: user override (`--strategy`), backend floors, and budget.

| # | Strategy | Mechanism | min window | min judgment | Predicted cost/query* | Freshness |
|---|---|---|---|---|---|---|
| 1 | skeleton-structural | cards/skeletons/ref-lists/graph slices, near-zero raw code | 8k | 0.5 | $0.01–0.10 | live |
| 2 | semantic-RAG | top-k chunks + skeletons | 8k | 0.6 | $0.05–0.30 | live (T2 lazily built) |
| 3 | card-routing | repo→module→file card drill-down | 8k | 0.5 | $0.01–0.05 | cards may lag; stale-flagged |
| 4 | map-judge | clustered evidence batches through workers, findings reduced | 8k | **0.85** | $0.50–5 | live |
| 5 | bulk-load | whole module verbatim | 200k | 0.7 | $0.50–2 | live |
| 6 | auto | planner pipelines 1–3 (find) into 4–5 (read/judge) | 8k | varies | $0.10–2 | live |

\* Predictions under §9 pricing `ASSUMPTIONS`; the estimator replaces this column with measured (class, strategy, backend) actuals from `query_log` as they accrue, and `atlas eval` reports measured recall/precision per strategy. **This table is a hypothesis register until M3's eval report.**

Below a floor, the fallback is **skeleton-report mode**: Atlas reports the deterministic facts (refs, paths, graph slices) in full and marks semantic filtering as low-confidence rather than pretending.

---

## 8. Scenario walkthroughs (acceptance-test specs — each becomes a golden query)

**S1 — answer spans ~40 repos.** Routing before reading, zero tokens: dep-graph + service-edges + T0 stubs rank candidates. Iterative deepening: top-10 repos → per-repo `RepoDigest` (≤400 tok) via map workers → reducer assembles and names gaps → only gap-relevant repos from the next tier are read. Caps: 400 tok/digest, ≤40 repos, budget backstop. Cost scales with relevant repos (~10–15 read), not candidates.

**S2 — homonym symbols.** No name-keyed lookup exists; `symbol_lookup("Validator")` returns *both* FQN candidate cards (repo, package, lang, signature, ref-count). Resolver ranks by query context (repos in working set, dep-graph reachability); if unresolved, one ~300-tok model choice or the answer covers both. `find_refs` accepts only FQNs. Fuzzy-tier candidates carry `precision: fuzzy` into the answer.

**S3 — swap 200k API model → 8k local.** Recomputed: **nothing** (chunks byte-bounded, embeddings pinned, all artifacts model-independent). Changed at query time: probe validates the new backend; packer rebudgets per §5; ToolShim/CacheShim engage; strategy 5 greys out and floors may grey out strategy 4 (judgment probe decides — this is new vs rev 1); estimator switches to wall-clock-priced costing and discards the old backend's actuals table.

**S4 — 1,800 refs / 40 repos / 8k window / answer = the few auth-checked sites, with an S2 homonym.**
Budget per call: 700 prefix · 500 task+state · 5,500 evidence · 1,300 output.
Steps 1–4 are harness code, zero tokens: (1) lookup → two FQNs; (2) resolver disambiguates (or one 1.7k-tok call); (3) `find_refs(fqn)` → 1,800 rows, never entering context; (4) normalize snippets (strip identifiers/whitespace) → `snippet_norm_hash` clustering (`ASSUMPTION ~23 clusters`; the synthetic fixture encodes exactly this) + per-representative call-path features from `call_edges` incl. decorator/middleware chains; fetch auth-predicate skeleton (~400 tok).
Model calls: (5) **map ×2** — prefix + task + predicate + 12 representatives × ~350 tok ≈ 7.8k in → per-cluster verdicts; (6) **verify ×1–2** — for every positive/unclear cluster, re-judge 2–3 *non-representative* members (guards against homogeneously mis-scoped clusters); sample 2 members of the largest negative clusters too; (7) **reduce ×1** — verified positives with full snippets + negative summary ≈ 4.3k → answer. Verifier resolves all cited IDs. Total ~5–6 calls, ~30–40k tokens. **If `judgment_score < 0.85`:** skeleton-report mode — all 23 clusters listed with path facts, auth judgment marked low-confidence.

**S5 — "what breaks if IFoo (repo A) changes?" when A and D can't co-reside.**
(1) Phase A: IFoo definition (~1.5k) + harness-found invariant sources (doc comments, interface tests, assertion sites, ~2.5k skeletonized) + proposed delta → model emits a **ContractSheet** (≤600 tok, schema-validated). (2) Harness enumerates: `implements` edges → impls (say 7); `find_refs` on changed members → call sites clustered to ~20 shapes. (3) Phase D map (~4 calls @8k): pinned sheet 600 + task + 3–4 items ≈ 7.5k → findings `{item, breaks, invariant, evidence}`. (4) Back-edges: a repo-D question the sheet can't answer triggers a targeted repo-A lookup (~2k) whose answer is appended to the sheet — never co-residence. (5) Reduce: findings table → impact report grouped by violated invariant, all IDs verified. ~8–10 calls, ~60k tokens; on 200k the same plan runs with bigger batches, not a different algorithm.

---

## 9. Cost model (R3, C2)

All prices are `ASSUMPTION` (mid-2026): small-tier LLM $1/M in / $5/M out; embeddings $0.05/M; corpus 60M LOC ≈ 600M tokens at ~10 tok/LOC, ~400k files. **M0 exit criterion: index the 20-repo eval corpus, extrapolate, and reprint this section with measured numbers before fleet indexing.**

**(i) Initial build (rev-2 numbers):** T0 for all 1,000 repos = compute only, ~2–3 h on 16 cores ≈ **$20–50 total**. No upfront embeddings, no upfront cards. (Rev 1 spent ~$900 here; the deleted $830 card pass is the change.)

**(ii) Incremental + lazy tiers (usage-driven):** watcher deltas: ~300 merges/day × ~500 LOC ≈ 1.5M tok/day → re-parse free, re-embed only T2 repos (≈$0.05/day), card refresh only queried repos (≈$2–5/day). Lazy upgrades: first-touch T2+T3 for a median repo ≈ $0.20, for a 250k-LOC repo ≈ $3.20. Worked month `ASSUMPTION: 100 distinct repos queried, 20 heavily`: upgrades ≈ $40 one-time + ≈ $100/mo refresh ≈ **$150 steady-state/month** — spend now tracks usage, which is the point. **Biggest cost lever, restated: what fraction of the corpus is ever LLM-summarized — now controlled by actual queries instead of an upfront guess.**

**(iii) Per-query:** estimator uses (class, strategy, backend) historicals from `query_log`, cold-starting from the §7 predictions. Pre-run output: `Estimate $0.40–1.80 · assumes 15–45 calls, ~8k in/600 out, 60% cache hit · cap $3.00 · proceed? [y/N/always]`. Post-run: actuals by call, split in/cached/out, estimate-error logged.

**Budget cap enforcement:** before every model call, `reserve = exact_in_tokens×price_in + max_tokens×price_out`; if `spent + reserve > cap` the call doesn't fire — instead, in order: downgrade strategy (5→4→3/1), shrink batches/max_tokens, **halt with checkpoint** (partial answer + citations + `--resume` token). Index tools are free and never blocked. Reservations released on completion (actual ≤ reserved by construction).

---

## 10. Freshness (C4) — bounded guard

- **Watcher:** webhooks where the Git host allows; else adaptive polling — `hot` repos (commit <7 days) every 10 min, others 6–24 h. Fetch = `git fetch` + merkle-root compare; no change, no work. Deltas re-parse/re-embed changed blobs in seconds-to-minutes, so T0–T2 layers are live well inside 1 h; cards mark `stale` instantly and regenerate via the priority queue (correctness never depends on cards — stale cards only cost strategy-3 cheapness).
- **Query-time guard (bounded — rev-2 change #6):** if any working-set repo's `last_fetch` > 1 h, fetch stale repos **in parallel under a 30 s wall budget**, relevance-ranked. Repos that complete are answered fresh; repos that miss the budget are answered at their recorded SHA and the answer carries a per-repo stamp: `billing-core answered at 3f2c1a (47 min old — fetch timed out)`. The SLA implementation is therefore: *fresh within 1 h, or explicitly stamped* — never silently stale, never an unbounded block.

---

## 11. Milestones (each ends with runnable acceptance checks the implementing agent executes)

**M0 (wk 1–2) — eval harness + walking skeleton.**
Build: `eval/harness.py` + ≥8 golden queries + the 2 synthetic fixture repos; `cli.py` with `init/query/eval`; `AnthropicBackend`; T0 ingest for the 20-repo corpus; tools `grep/read_span/symbol_lookup(fuzzy)`; cost ledger with cap; minimal packer.
Accept: `atlas eval` produces a metrics report; `atlas query "where is X defined"` answers with verified citations on 3 fixture queries; a $0.05 cap halts a run with a resume token; **cost section §9 reprinted with measured 20-repo numbers.**

**M1 (wk 3–5) — grep-baseline agent + full context engine.**
Build: ledger/packer/zones complete with both budget columns unit-tested; grounding verifier; existence probes; estimator v1 (cold-start table).
Accept: eval citation precision ≥0.8 on `lookup`/`refs` classes using *no precise index* (this is the baseline that later justifies every indexing dollar); zero unverifiable claims in reports.

**M2 (wk 6–9) — fleet T0 + demand-driven T1.**
Build: registry + T0 across all 1,000 repos; monorepo sharding; `deps` table + `dep_query`; SCIP T1 pipeline with first-touch trigger + top-50 seed; FQN disambiguation.
Accept: S2 golden queries pass; `dep_query("X < Y")` exact on fixtures; fuzzy-tier % reported (decision point if >25% of queried repos); T0 fleet build completes and its cost is logged.

**M3 (wk 10–12) — semantic tier + strategy menu + lazy cards.**
Build: T2 chunk/embed on first touch; `semantic_search`; T3 lazy cards + priority refresh; planner with strategy selection; estimator with historicals.
Accept: §7 table's recall/precision columns replaced by an eval report comparing strategies 1/2/3/6 on all golden classes; per-strategy measured cost within 2× of prediction.

**M4 (wk 13–16) — heterogeneity + floors.**
Build: `OpenAIBackend` + local backend; full probe incl. judgment suite; shims; 8k budget ladder; map-reduce workers + shape clustering; skeleton-report fallback.
Accept: S3 swap scripted end-to-end; S4 golden query passes on a 200k backend AND on an 8k local backend (or triggers skeleton-report with the documented message if the model floors out — both outcomes are pass conditions, silent wrong answers are the failure); S5 passes at 8k.

**M5 (wk 17–20) — services + freshness + monorepo hardening.**
Build: `services.py` all four evidence sources (OTel behind config flag); trace answers with per-hop provenance; watcher + bounded guard; hot-symbol pre-aggregation.
Accept: golden trace queries report measured hop accuracy per provenance class (the go/no-go data for Risk 1); staleness stamps appear when the guard budget is deliberately starved in a test; S1 and monorepo cross-shard goldens pass.

**M6 (wk 21–22) — calibration + hardening.**
Build: estimator error analysis; `atlas cost report`; docs; full golden suite (~50) in CI.
Accept: estimator within 2× on ≥80% of golden runs; full suite green on both a large-window and an 8k backend.

---

## 12. Risks & open questions

1. **Cross-service hop accuracy (top risk, now instrumented).** If the org exposes no OTel service graph, hops rest on config parsing + heuristics; M5's per-provenance accuracy measurement is the go/no-go — below ~0.7 hop accuracy, trace answers permanently render inter-service hops as "candidate (unverified)" and the product promise is adjusted, not fudged.
2. **Judgment floors may exclude the 8k model from the headline scenarios.** If typical local models score <0.85 on the judgment probe, S4/S5 at 8k run in skeleton-report mode — honest but weaker than the brief's implied capability. Mitigation attempt: decompose judgment tasks further (binary micro-questions); if that fails, the limitation is documented behavior.
3. **SCIP build failures.** `scip-java`/`scip-go` need working builds; unknown fraction of the fleet builds in a sandbox. Demand-driven T1 shrinks the exposure to *queried* repos, and M2 measures it — but a queried repo that won't build stays fuzzy forever without per-ecosystem build shims (unbudgeted work if >25%).
4. **Shape-clustering false negatives.** An auth check enforced outside the normalized snippet+path window (middleware bound in config) hides a true positive in a homogeneous "irrelevant" cluster that member-sampling can't catch. Path features include decorator/middleware chains; residual risk is stated in answers ("auth detected via direct call-path analysis"). The synthetic S4 fixture must include one such trap so the eval sees the failure rate.
5. **`sqlite-vec` at monorepo scale.** Brute-force vector scan per shard is fine to ~1M chunks/shard `ASSUMPTION`; if a shard exceeds that, partition further before reaching for a heavier vector store (revisit only on measured latency failure).
6. **Approximate-tokenizer overflow.** ±15% counting error at 8k means the 10% margin can still lose ~800 evidence tokens per call on the weakest backends — a real quality tax; probe-time calibration per backend narrows it but can't eliminate it.
7. **Lazy tiers create first-query latency.** First semantic query on a cold 250k-LOC repo waits for chunk+embed (~1–2 min). Mitigation: run the query on T0 immediately, kick the upgrade async, and note "semantic index building — re-run for better recall." Confirm this UX is acceptable.
8. **Open questions for the org:** (a) Bazel/Pants build graph in the monorepo, or directory-convention sharding? (b) Git-host webhooks available? (c) OTel/Jaeger/Tempo service-graph endpoint available (drives change #4's value)? (d) Confirm the pinned embedding model — swapping it later is the one thing forcing a full re-embed of every T2 repo.
