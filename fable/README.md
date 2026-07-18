# Atlas

Read-only reasoning agent over large multi-repo codebases. Implementation of
`atlas-plan-v2.md`, currently at **milestone M0** (eval harness + walking skeleton).

## What works now

- **T0 structural indexing**: tree-sitter symbols/skeletons + manifest→deps for
  TypeScript, Python, Go, Java; per-repo SQLite shards + global `atlas.db`.
- **Grounded agentic loop**: closed-world tools (`symbol_lookup`, `grep`,
  `read_span`, `dep_query`, `repo_overview`, `list_repos`), rendered-window
  context engine (no append-only transcript), citation verifier that strips
  unverifiable claims and fails the query past 2 strips.
- **Cost ledger**: reservation-based budget cap enforced before every model
  call; halt returns a resume token; `atlas cost` reports spend.
- **Eval harness**: golden queries in `eval/golden/`, graded on citation
  recall/precision + required statements; reports under `.atlas/eval-reports/`.
- **Pluggable model plane**: `ModelBackend` protocol, Anthropic adapter,
  ToolShim/judgment-probe scaffolding for non-native backends (M4 fills in).

## Setup

```sh
python3 -m venv .venv && .venv/bin/pip install -e .
export ANTHROPIC_API_KEY=...          # for live queries
.venv/bin/python tests/fixtures/make_fixtures.py   # synthetic test corpus
.venv/bin/atlas index --all           # tier-0 index (CPU-only, no LLM tokens)
```

## Use

```sh
atlas index --report
atlas query "Where is the Validator class that validates payment claims defined?"
atlas query "Which repos depend on libfoo below version 1.0?" --cap 0.50
atlas eval                            # run the golden suite (costs real tokens)
atlas backend probe                   # judgment-score probe for the active backend
atlas cost                            # spend by day
```

Add real repos in `atlas.toml` under `[[repos]]` (local checkouts), then
`atlas index --all`.

## Tests

```sh
.venv/bin/python -m pytest tests/ -q
```

The suite runs fully offline via a scripted backend, including end-to-end loop
tests at an 8k context window, budget-halt, and fictional-citation rejection.

## Roadmap (see atlas-plan-v2.md §11)

M1 full packer/estimator hardening → M2 fleet T0 + demand-driven SCIP tier-1 +
monorepo sharding → M3 semantic tier + lazy cards + strategy menu → M4 backend
heterogeneity + judgment floors → M5 service edges + freshness watcher → M6
calibration.
