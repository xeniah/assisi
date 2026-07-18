"""The agentic loop (plan §5/§7): each model call is a fresh single-turn window
rendered from the session ledger - no append-only transcript. Budget cap is
enforced by reservation before every call; a halt checkpoints and returns a
resume token (the query_id).
"""
from __future__ import annotations

import datetime as _dt
import json
import uuid
from dataclasses import dataclass, field
from typing import List, Optional

from atlas.config import AtlasConfig
from atlas.context.ledger import SessionLedger
from atlas.context.packer import EvidenceItem, Packer
from atlas.cost.ledger import BudgetExceeded, CostLedger
from atlas.index.store import Store
from atlas.model.base import CompletionRequest, ModelBackend, ToolCall
from atlas.model.shims import parse_tool_call, render_tools_prompt
from atlas.query import planner
from atlas.query.tools import Toolbox, ToolError
from atlas.query.verifier import verify_citations

MAX_STEPS_DEFAULT = 15
MAX_TOOL_RESULT_TOKENS = 3000

SYSTEM_PROMPT = """You are Atlas, a read-only code-reasoning agent over an indexed multi-repo corpus.

Rules:
- Your ONLY knowledge of the code comes from tool results. Never assert a symbol, \
API, or file you have not seen in evidence.
- Every ID in tool results (repo@sha:path:start-end spans, fuzzy:/scip: symbol fqns) \
is citable. Cite nothing else.
- If symbol_lookup returns multiple candidates, disambiguate by fqn before relying on one.
- Results marked precision=fuzzy come from a name-based index; say so if it matters.
- Work stepwise: one tool call per turn. When the evidence answers the question, call \
final_answer with the answer and the supporting citation IDs.
- If evidence is missing after honest search, say what you could not establish. Do not guess."""


@dataclass
class QueryOutcome:
    query_id: str
    status: str  # ok | partial | failed
    answer: str
    citations: List[str] = field(default_factory=list)
    stripped: List[str] = field(default_factory=list)
    cost_usd: float = 0.0
    calls: int = 0
    steps: int = 0
    qclass: str = "lookup"
    note: str = ""


def run_query(
    query: str,
    *,
    config: AtlasConfig,
    store: Store,
    backend: ModelBackend,
    cap_usd: float,
    query_id: Optional[str] = None,
    max_steps: int = MAX_STEPS_DEFAULT,
) -> QueryOutcome:
    caps = backend.caps()
    qclass = planner.classify(query)
    query_id = query_id or uuid.uuid4().hex[:12]
    ledger = SessionLedger(store, query_id)
    cost = CostLedger(store, query_id, cap_usd)
    packer = Packer(caps)
    toolbox = Toolbox(store, config)
    specs = toolbox.specs()

    system = SYSTEM_PROMPT
    if not caps.native_tool_calling:
        system += "\n\n" + render_tools_prompt(specs)
    system = packer.truncate(system, packer.budgets.prefix)

    nudges = 0
    outcome = QueryOutcome(query_id=query_id, status="failed", answer="", qclass=qclass)

    for step in range(1, max_steps + 1):
        outcome.steps = step
        scratch = packer.render_scratch(ledger)
        evidence_items = [
            EvidenceItem(id=f"step-{ev['_seq']} {ev['tool']}", text=ev["text"])
            for ev in ledger.tool_results()
        ]
        evidence = packer.pack_evidence(evidence_items) if evidence_items else "(none yet)"
        user = (
            f"# Task\n{packer.truncate(query, packer.budgets.task)}\n\n"
            f"# Established so far\n{scratch}\n\n"
            f"# Evidence (recent tool results)\n{evidence}\n\n"
            f"# Next\nOne tool call, or final_answer if the evidence suffices."
        )
        in_tokens = packer.count(system) + packer.count(user)
        max_out = min(caps.max_output_tokens, packer.budgets.output)

        try:
            cost.reserve(in_tokens, max_out, caps)
        except BudgetExceeded as e:
            outcome.status = "partial"
            outcome.answer = (
                f"Budget cap ${e.cap:.2f} reached after ${e.spent:.4f} spent. "
                f"Established so far:\n{scratch}\n\n"
                f"Resume with a raised cap: atlas query --resume {query_id}"
            )
            outcome.note = "budget-halt"
            break

        req = CompletionRequest(
            system=system,
            messages=[{"role": "user", "content": user}],
            max_tokens=max_out,
            tools=specs if caps.native_tool_calling else None,
        )
        res = backend.complete(req)
        outcome.cost_usd = cost.spent + cost.record("llm_call", caps, res.usage)
        outcome.calls = cost.calls
        ledger.record("model_out", {"text": (res.text or "")[:2000],
                                    "tools": [t.name for t in res.tool_calls]})

        tc: Optional[ToolCall] = res.tool_calls[0] if res.tool_calls else None
        if tc is None and not caps.native_tool_calling:
            tc = parse_tool_call(res.text or "")

        if tc is None:
            # Text without a tool call: nudge once toward final_answer, then fail.
            nudges += 1
            if nudges > 2:
                outcome.status = "failed"
                outcome.answer = "Model did not produce a tool call after repeated nudges."
                break
            ledger.record("tool_call", {"tool": "(none)", "args": {}})
            ledger.record("tool_result", {"tool": "(harness)", "text":
                          "Reply must be a tool call. Use final_answer(answer, citations) to finish."})
            continue

        if tc.name == "final_answer":
            answer = str(tc.input.get("answer", ""))
            citations = [str(c) for c in (tc.input.get("citations") or [])]
            verification = verify_citations(store, citations)
            if verification.ok:
                outcome.status = "ok"
                outcome.answer = answer
                outcome.citations = verification.kept
                outcome.stripped = verification.stripped
                ledger.record("finding", {"text": answer[:500], "citations": verification.kept})
                break
            nudges += 1
            if nudges > 2:
                outcome.status = "failed"
                outcome.answer = answer
                outcome.stripped = verification.stripped
                outcome.note = "citation verification failed"
                break
            ledger.record("tool_call", {"tool": "final_answer", "args": {"citations": citations}})
            ledger.record("tool_result", {"tool": "(verifier)", "text":
                          f"REJECTED: {len(verification.stripped)} citation(s) do not resolve "
                          f"against the index: {verification.stripped[:5]}. Cite only IDs that "
                          f"appeared verbatim in evidence."})
            continue

        # ordinary tool call
        ledger.record("tool_call", {"tool": tc.name, "args": tc.input})
        try:
            result = toolbox.dispatch(tc.name, tc.input)
            text = packer.truncate(result.text, MAX_TOOL_RESULT_TOKENS)
        except ToolError as e:
            text = f"tool error: {e}"
        except TypeError as e:
            text = f"tool error: bad arguments for {tc.name}: {e}"
        ledger.record("tool_result", {"tool": tc.name, "text": text})
    else:
        outcome.status = "failed"
        outcome.answer = f"No answer within {max_steps} steps. Progress:\n" + packer.render_scratch(ledger)
        outcome.note = "step-limit"

    store.global_db.execute(
        "INSERT OR REPLACE INTO query_log(id, ts, class, strategy, repos_touched,"
        " est_low, est_high, actual, status) VALUES (?,?,?,?,?,?,?,?,?)",
        (query_id, _dt.datetime.utcnow().isoformat(), qclass, "auto",
         json.dumps(sorted({c.split("@")[0] for c in outcome.citations if "@" in c})),
         None, None, cost.spent, outcome.status),
    )
    store.global_db.commit()
    outcome.cost_usd = cost.spent
    return outcome
