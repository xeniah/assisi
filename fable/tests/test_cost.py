from __future__ import annotations

import pytest

from atlas.cost.ledger import BudgetExceeded, CostLedger
from atlas.cost.pricing import call_cost, worst_case_cost
from atlas.model.base import ModelCaps, Usage

CAPS = ModelCaps(
    model_id="t", context_tokens=8192, max_output_tokens=2048,
    price_in_per_mtok=1.0, price_out_per_mtok=5.0, price_cached_in_per_mtok=0.1,
)


def test_call_cost_arithmetic():
    usage = Usage(in_tokens=1_000_000, out_tokens=200_000, cached_in_tokens=500_000)
    # uncached 500k @ $1/M + cached 500k @ $0.1/M + out 200k @ $5/M
    assert call_cost(usage, CAPS) == pytest.approx(0.5 + 0.05 + 1.0)


def test_self_hosted_prices_wall_clock():
    caps = ModelCaps(model_id="local", context_tokens=8192, max_output_tokens=2048,
                     host_cost_per_hour=2.0, measured_tps=100.0)
    usage = Usage(in_tokens=30_000, out_tokens=6_000)
    # 36k tokens / 100 tps = 360s = 0.1h -> $0.20
    assert call_cost(usage, caps) == pytest.approx(0.20)


def test_cap_enforced_by_reservation(store):
    ledger = CostLedger(store, "q1", cap_usd=0.01)
    ledger.reserve(1_000, 500, CAPS)  # fits
    ledger.record("llm_call", CAPS, Usage(in_tokens=1_000, out_tokens=500))
    with pytest.raises(BudgetExceeded):
        ledger.reserve(5_000_000, 2_000, CAPS)  # would blow the cap; call must not fire


def test_reserve_is_worst_case():
    assert worst_case_cost(1000, 2048, CAPS) == pytest.approx(
        1000 / 1e6 * 1.0 + 2048 / 1e6 * 5.0
    )


def test_events_recorded(store):
    ledger = CostLedger(store, "q2", cap_usd=1.0)
    ledger.record("llm_call", CAPS, Usage(in_tokens=100, out_tokens=10))
    row = store.global_db.execute(
        "SELECT * FROM cost_events WHERE query_id='q2'"
    ).fetchone()
    assert row["in_tok"] == 100 and row["kind"] == "llm_call"
