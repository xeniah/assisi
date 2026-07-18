from __future__ import annotations

from conftest import ScriptedBackend

from atlas.model.base import CompletionResult, ToolCall, Usage
from atlas.query.loop import run_query


def _tool(tool_name, **args):
    return CompletionResult(text=None,
                            tool_calls=[ToolCall(id="t", name=tool_name, input=args)],
                            usage=Usage())


GOOD_CITE = "fixture-payments@*:src/charge_service.ts:1-8"


def test_happy_path_grounded_answer(indexed, store, config):
    backend = ScriptedBackend([
        _tool("symbol_lookup", name="ChargeService"),
        _tool("read_span", id=GOOD_CITE),
        _tool("final_answer",
              answer="ChargeService is defined in src/charge_service.ts.",
              citations=[GOOD_CITE]),
    ])
    outcome = run_query("Where is ChargeService defined?",
                        config=config, store=store, backend=backend, cap_usd=1.0)
    assert outcome.status == "ok"
    assert outcome.citations == [GOOD_CITE]
    assert outcome.cost_usd > 0
    assert outcome.steps == 3
    row = store.global_db.execute("SELECT * FROM query_log WHERE id=?",
                                  (outcome.query_id,)).fetchone()
    assert row["status"] == "ok"


def test_every_request_fits_8k_window(indexed, store, config):
    backend = ScriptedBackend([
        _tool("grep", pattern=r"svc\.execute", max_results=30),
        _tool("grep", pattern="requireScope"),
        _tool("final_answer", answer="done", citations=[GOOD_CITE]),
    ])
    outcome = run_query("Which call sites pass auth?", config=config, store=store,
                        backend=backend, cap_usd=1.0)
    assert outcome.status == "ok"
    for req in backend.requests:
        in_tok = backend.count_tokens(req.system) + sum(
            backend.count_tokens(str(m["content"])) for m in req.messages
        )
        assert in_tok + req.max_tokens <= 8192


def test_budget_halt_returns_resume_token(indexed, store, config):
    backend = ScriptedBackend([_tool("symbol_lookup", name="ChargeService")])
    outcome = run_query("anything", config=config, store=store, backend=backend,
                        cap_usd=0.0000001)
    assert outcome.status == "partial"
    assert outcome.note == "budget-halt"
    assert outcome.query_id in outcome.answer  # resume token surfaced
    assert backend.requests == []  # the call never fired


def test_fictional_citations_rejected_then_corrected(indexed, store, config):
    bogus = [f"fixture-payments@*:src/ghost{i}.ts:1-2" for i in range(3)]
    backend = ScriptedBackend([
        _tool("final_answer", answer="made up", citations=bogus),
        _tool("final_answer", answer="grounded now", citations=[GOOD_CITE]),
    ])
    outcome = run_query("Where is ChargeService defined?", config=config, store=store,
                        backend=backend, cap_usd=1.0)
    assert outcome.status == "ok"
    assert outcome.citations == [GOOD_CITE]
    # the rejection is on the ledger, visible to the retry as evidence
    events = [e for e in _ledger_texts(store, outcome.query_id) if "REJECTED" in e]
    assert events


def test_persistent_fiction_fails_query(indexed, store, config):
    bogus = [f"fixture-payments@*:src/ghost{i}.ts:1-2" for i in range(3)]
    backend = ScriptedBackend([
        _tool("final_answer", answer="made up", citations=bogus)
    ] * 3)
    outcome = run_query("Where is ChargeService defined?", config=config, store=store,
                        backend=backend, cap_usd=1.0)
    assert outcome.status == "failed"
    assert outcome.note == "citation verification failed"


def _ledger_texts(store, query_id):
    rows = store.global_db.execute(
        "SELECT body FROM session_ledger WHERE query_id=?", (query_id,)
    ).fetchall()
    return [r["body"] for r in rows]
