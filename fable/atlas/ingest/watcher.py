"""Freshness watcher (plan §10). Arrives at milestone M5: adaptive polling
(hot repos 10 min), merkle-diff deltas, and the bounded 30s query-time guard
with per-repo staleness stamps."""
from __future__ import annotations

GUARD_WALL_SECONDS = 30
STALE_AFTER_SECONDS = 3600


def refresh_stale(store, repos, budget_seconds=GUARD_WALL_SECONDS):  # pragma: no cover - M5
    raise NotImplementedError("the freshness watcher is milestone M5")
