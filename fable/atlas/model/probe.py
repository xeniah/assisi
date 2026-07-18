"""Capability probe (plan §3.2). Run at backend registration; never trust config claims.

M0 ships the probe scaffolding with a minimal judgment suite; the window
binary-search and 20-case tool-fidelity suite fill in at M4. Probing costs real
tokens, so it only runs on explicit `atlas backend probe`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List

from atlas.model.base import CompletionRequest, ModelBackend

# Micro-tasks of the kind Atlas actually delegates. Each answer is exact.
JUDGMENT_CASES: List[dict] = [
    {
        "prompt": (
            "Auth predicate: `function requireScope(scope)` throws unless the caller "
            "holds the scope.\nCall site:\n"
            "```\nrequireScope('pay:write');\nsvc.execute(req);\n```\n"
            "Does this call site pass through the auth check before execute? Answer YES or NO only."
        ),
        "expect": "YES",
    },
    {
        "prompt": (
            "Auth predicate: `function requireScope(scope)`.\nCall site:\n"
            "```\n// requireScope('pay:write')  <- commented out\nsvc.execute(req);\n```\n"
            "Does this call site pass through the auth check before execute? Answer YES or NO only."
        ),
        "expect": "NO",
    },
    {
        "prompt": (
            "Invariant: `items()` must return results sorted ascending.\nImplementation:\n"
            "```\ndef items(self):\n    return sorted(self._data, reverse=True)\n```\n"
            "Does this implementation violate the invariant? Answer YES or NO only."
        ),
        "expect": "YES",
    },
]


@dataclass
class ProbeReport:
    judgment_score: float
    cases_run: int


def run_judgment_probe(backend: ModelBackend) -> ProbeReport:
    correct = 0
    for case in JUDGMENT_CASES:
        res = backend.complete(
            CompletionRequest(
                system="Answer with a single word: YES or NO.",
                messages=[{"role": "user", "content": case["prompt"]}],
                max_tokens=8,
            )
        )
        answer = (res.text or "").strip().upper()
        if answer.startswith(case["expect"]):
            correct += 1
    score = correct / len(JUDGMENT_CASES)
    caps = backend.caps()
    caps.judgment_score = score
    return ProbeReport(judgment_score=score, cases_run=len(JUDGMENT_CASES))
