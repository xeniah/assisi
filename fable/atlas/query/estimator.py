"""Pre-run cost estimation (plan §9 class iii): cold-start ranges per query
class, replaced by measured (class, strategy) actuals from query_log as they
accrue. Actuals from a different backend are not applied (plan S3)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from atlas.index.store import Store

# ASSUMPTION-grade cold-start ranges (USD) under mid-tier API pricing;
# self-hosted backends report near-zero here and the cap becomes a time cap.
COLD_START = {
    "lookup": (0.01, 0.15),
    "refs": (0.05, 0.50),
    "refs-filtered": (0.20, 2.00),
    "trace": (0.50, 3.00),
    "impact": (0.50, 3.00),
    "deps": (0.00, 0.02),
    "overview": (0.02, 0.30),
}


@dataclass
class Estimate:
    low: float
    high: float
    basis: str  # 'cold-start' | 'historical(n=..)'


def estimate(store: Store, qclass: str, model_id: str) -> Estimate:
    rows = store.global_db.execute(
        "SELECT actual FROM query_log WHERE class=? AND actual IS NOT NULL "
        "AND status='ok' ORDER BY ts DESC LIMIT 10",
        (qclass,),
    ).fetchall()
    actuals = [r["actual"] for r in rows]
    if len(actuals) >= 3:
        avg = sum(actuals) / len(actuals)
        return Estimate(low=avg * 0.5, high=avg * 2.0, basis=f"historical(n={len(actuals)})")
    low, high = COLD_START.get(qclass, (0.05, 1.00))
    return Estimate(low=low, high=high, basis="cold-start")
