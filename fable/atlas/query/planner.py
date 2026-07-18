"""Query classification and strategy selection (plan §7).

M0: regex fast-paths; the model-call classifier and the full strategy menu with
judgment floors arrive at M3/M4. Strategy is 'auto' (agentic navigation) for now.
"""
from __future__ import annotations

import re

CLASSES = ("lookup", "refs", "refs-filtered", "trace", "impact", "deps", "overview")

_RULES = [
    ("deps", re.compile(r"\bdepend|\bversion\b|library", re.I)),
    ("impact", re.compile(r"what breaks|impact|blast radius|if (?:i|we) (?:change|remove)", re.I)),
    ("trace", re.compile(r"\btrace\b|end.to.end|request flow|gateway", re.I)),
    ("refs-filtered", re.compile(r"(call|reference|usage).*(auth|check|guard|before|only)", re.I)),
    ("refs", re.compile(r"who calls|call sites?|references|used by|find refs", re.I)),
    ("overview", re.compile(r"what does .* do|overview|describe the repo", re.I)),
]


def classify(query: str) -> str:
    for cls, rx in _RULES:
        if rx.search(query):
            return cls
    return "lookup"


# Strategy floors (plan §7). Enforced once the judgment probe runs (M4);
# with an unprobed backend judgment_score defaults to 1.0.
STRATEGY_FLOORS = {"map-judge": 0.85, "bulk-load": 0.7, "auto": 0.5}


def select_strategy(qclass: str, judgment_score: float) -> str:
    if judgment_score < STRATEGY_FLOORS["auto"]:
        return "skeleton-report"
    return "auto"
