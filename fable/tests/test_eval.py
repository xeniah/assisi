from __future__ import annotations

import json
from pathlib import Path

from conftest import ScriptedBackend

from atlas.eval.harness import Golden, grade, load_goldens, run_suite
from atlas.model.base import CompletionResult, ToolCall, Usage

GOLDEN_DIR = Path(__file__).parent.parent / "eval" / "golden"


def _tool(tool_name, **args):
    return CompletionResult(text=None,
                            tool_calls=[ToolCall(id="t", name=tool_name, input=args)],
                            usage=Usage())


def test_goldens_load():
    goldens = load_goldens(GOLDEN_DIR)
    assert len(goldens) >= 8
    ids = {g.id for g in goldens}
    assert {"lookup-chargeservice", "refs-filtered-auth", "homonym-validator"} <= ids


def test_grade_catches_must_not_cite():
    g = Golden(id="x", qclass="lookup", query="q",
               must_cite=["repo@*:a.ts:*"], must_not_cite=["repo@*:b.ts:*"])
    scores = grade(g, "answer", ["repo@*:a.ts:1-2", "repo@*:b.ts:1-2"], [])
    assert scores["violations"] == ["repo@*:b.ts:1-2"]
    assert not scores["passed"]


def test_suite_end_to_end_with_scripted_backend(indexed, store, config):
    backend = ScriptedBackend([
        _tool("symbol_lookup", name="ChargeService"),
        _tool("final_answer",
              answer="Defined in src/charge_service.ts (fixture-payments).",
              citations=["fixture-payments@*:src/charge_service.ts:1-8"]),
    ])
    goldens = [g for g in load_goldens(GOLDEN_DIR) if g.id == "lookup-chargeservice"]
    report = run_suite(config, store, backend, goldens, config.workspace / "eval-reports")
    assert report["n"] == 1
    assert report["pass_rate"] == 1.0
    assert report["total_unverifiable"] == 0
    saved = json.loads(Path(report["report_path"]).read_text())
    assert saved["results"][0]["id"] == "lookup-chargeservice"
