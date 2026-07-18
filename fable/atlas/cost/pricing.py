"""Cost arithmetic. Prices come from user config (assumptions), never hardcoded."""
from __future__ import annotations

from atlas.model.base import ModelCaps, Usage


def call_cost(usage: Usage, caps: ModelCaps) -> float:
    """USD cost of a completed call under this backend's pricing model."""
    if caps.price_in_per_mtok is not None:
        uncached = max(0, usage.in_tokens - usage.cached_in_tokens)
        cost = uncached / 1e6 * caps.price_in_per_mtok
        cost += usage.out_tokens / 1e6 * (caps.price_out_per_mtok or 0.0)
        if caps.price_cached_in_per_mtok is not None:
            cost += usage.cached_in_tokens / 1e6 * caps.price_cached_in_per_mtok
        return cost
    if caps.host_cost_per_hour is not None and caps.measured_tps:
        # Self-hosted: amortize wall-clock; the budget cap becomes a time cap.
        seconds = (usage.in_tokens + usage.out_tokens) / caps.measured_tps
        return seconds / 3600.0 * caps.host_cost_per_hour
    return 0.0


def worst_case_cost(in_tokens: int, max_out_tokens: int, caps: ModelCaps) -> float:
    """Reservation amount checked against the cap before a call fires (plan §9)."""
    return call_cost(Usage(in_tokens=in_tokens, out_tokens=max_out_tokens), caps)
