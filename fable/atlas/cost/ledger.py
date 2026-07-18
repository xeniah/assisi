"""Cost ledger with reservation-based budget cap enforcement (plan §9).

Before every model call: reserve worst case; if spent + reserved exceeds the cap,
the call does not fire and BudgetExceeded triggers the downgrade/halt policy.
Index tools are free and never metered here.
"""
from __future__ import annotations

import datetime as _dt
from typing import Optional

from atlas.cost.pricing import call_cost, worst_case_cost
from atlas.model.base import ModelCaps, Usage


class BudgetExceeded(Exception):
    def __init__(self, spent: float, reserve: float, cap: float):
        self.spent = spent
        self.reserve = reserve
        self.cap = cap
        super().__init__(
            f"budget cap ${cap:.2f} would be exceeded: spent ${spent:.4f}, "
            f"next call reserves ${reserve:.4f}"
        )


class CostLedger:
    def __init__(self, store, query_id: str, cap_usd: float):
        self._store = store
        self.query_id = query_id
        self.cap_usd = cap_usd
        self.spent = 0.0
        self.calls = 0
        self.total_usage = Usage()

    def reserve(self, in_tokens: int, max_out_tokens: int, caps: ModelCaps) -> float:
        reserve = worst_case_cost(in_tokens, max_out_tokens, caps)
        if self.spent + reserve > self.cap_usd:
            raise BudgetExceeded(self.spent, reserve, self.cap_usd)
        return reserve

    def record(self, kind: str, caps: ModelCaps, usage: Usage) -> float:
        usd = call_cost(usage, caps)
        self.spent += usd
        self.calls += 1
        self.total_usage.in_tokens += usage.in_tokens
        self.total_usage.out_tokens += usage.out_tokens
        self.total_usage.cached_in_tokens += usage.cached_in_tokens
        self._store.global_db.execute(
            "INSERT INTO cost_events(query_id, ts, kind, model_id, in_tok, out_tok, cached_tok, usd)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                self.query_id,
                _dt.datetime.utcnow().isoformat(),
                kind,
                caps.model_id,
                usage.in_tokens,
                usage.out_tokens,
                usage.cached_in_tokens,
                usd,
            ),
        )
        self._store.global_db.commit()
        return usd
