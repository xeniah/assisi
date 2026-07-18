"""Golden-query eval harness (plan §2). Built first; every milestone gates on
its reports. Grades citations against sha-wildcarded patterns and required
statements against the answer text.
"""
from __future__ import annotations

import datetime as _dt
import fnmatch
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from atlas.config import AtlasConfig
from atlas.index.store import Store
from atlas.model.base import ModelBackend
from atlas.query.loop import run_query


@dataclass
class Golden:
    id: str
    qclass: str
    query: str
    must_cite: List[str] = field(default_factory=list)
    must_not_cite: List[str] = field(default_factory=list)
    must_state: List[str] = field(default_factory=list)
    max_cost_usd: float = 2.0


def load_goldens(golden_dir: Path) -> List[Golden]:
    goldens = []
    for path in sorted(golden_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text())
        expected = raw.get("expected", {})
        goldens.append(
            Golden(
                id=raw["id"],
                qclass=raw.get("class", "lookup"),
                query=raw["query"],
                must_cite=expected.get("must_cite", []),
                must_not_cite=expected.get("must_not_cite", []),
                must_state=expected.get("must_state", []),
                max_cost_usd=raw.get("max_cost_usd", 2.0),
            )
        )
    return goldens


def _matches(citation: str, pattern: str) -> bool:
    return fnmatch.fnmatch(citation, pattern)


def grade(golden: Golden, answer: str, citations: List[str],
          stripped: List[str]) -> Dict[str, Any]:
    cited_expected = [
        p for p in golden.must_cite if any(_matches(c, p) for c in citations)
    ]
    recall = len(cited_expected) / len(golden.must_cite) if golden.must_cite else 1.0
    if golden.must_cite and citations:
        good = [c for c in citations if any(_matches(c, p) for p in golden.must_cite)]
        precision = len(good) / len(citations)
    else:
        precision = 1.0 if not golden.must_cite else 0.0
    violations = [
        c for c in citations if any(_matches(c, p) for p in golden.must_not_cite)
    ]
    lower = (answer or "").lower()
    stated = [s for s in golden.must_state if s.lower() in lower]
    passed = (
        recall == 1.0 and not violations and len(stated) == len(golden.must_state)
    )
    return {
        "recall": round(recall, 3),
        "precision": round(precision, 3),
        "violations": violations,
        "statements_found": len(stated),
        "statements_expected": len(golden.must_state),
        "unverifiable": len(stripped),
        "passed": passed,
    }


def run_suite(
    config: AtlasConfig,
    store: Store,
    backend: ModelBackend,
    goldens: List[Golden],
    out_dir: Path,
    only: Optional[List[str]] = None,
) -> Dict[str, Any]:
    results = []
    for g in goldens:
        if only and g.id not in only:
            continue
        outcome = run_query(
            g.query, config=config, store=store, backend=backend, cap_usd=g.max_cost_usd
        )
        scores = grade(g, outcome.answer, outcome.citations, outcome.stripped)
        results.append(
            {
                "id": g.id,
                "class": g.qclass,
                "status": outcome.status,
                "cost_usd": round(outcome.cost_usd, 4),
                "calls": outcome.calls,
                **scores,
            }
        )
    n = len(results) or 1
    report = {
        "ts": _dt.datetime.utcnow().isoformat(),
        "model_id": backend.caps().model_id,
        "n": len(results),
        "pass_rate": round(sum(1 for r in results if r["passed"]) / n, 3),
        "mean_recall": round(sum(r["recall"] for r in results) / n, 3),
        "mean_precision": round(sum(r["precision"] for r in results) / n, 3),
        "total_unverifiable": sum(r["unverifiable"] for r in results),
        "total_cost_usd": round(sum(r["cost_usd"] for r in results), 4),
        "results": results,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"report-{_dt.datetime.utcnow().strftime('%Y%m%dT%H%M%S')}.json"
    out_path.write_text(json.dumps(report, indent=2))
    report["report_path"] = str(out_path)
    return report
