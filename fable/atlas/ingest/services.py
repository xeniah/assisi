"""Cross-service edge extraction (plan §6.3). Arrives at milestone M5:
ranked evidence sources - OTel service graph (0.95) > gateway/mesh config (0.8)
> OpenAPI/proto contracts (0.7) > static route heuristics (0.4)."""
from __future__ import annotations


def extract_edges(store, repo):  # pragma: no cover - M5
    raise NotImplementedError("service-edge extraction is milestone M5")
