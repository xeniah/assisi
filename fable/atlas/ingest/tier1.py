"""Tier-1 precise indexing via SCIP (plan §6.1). Arrives at milestone M2:
first-query-touch trigger + top-50 seed list; scip-* invoked as subprocesses,
protobuf output loaded into the shard's symbols/refs/call_edges with precision='scip'."""
from __future__ import annotations


def upgrade_repo(store, repo):  # pragma: no cover - M2
    raise NotImplementedError("SCIP tier-1 indexing is milestone M2")
