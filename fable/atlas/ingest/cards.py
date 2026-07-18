"""Tier-3 lazy LLM summary cards (plan §6.1). Arrives at milestone M3:
generated on first routing use, priority-refresh queue keyed on query frequency.
Never generated speculatively - that was rev-1's $830 mistake."""
from __future__ import annotations


def ensure_cards(store, repo, backend):  # pragma: no cover - M3
    raise NotImplementedError("lazy summary cards are milestone M3")
