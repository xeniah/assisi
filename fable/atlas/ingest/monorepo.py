"""Monorepo sharding (plan §6.2). Arrives at milestone M2: repos >500k LOC split
into virtual repos by Bazel/Pants package boundaries, else top-level dirs +
CODEOWNERS. Shards behave exactly like repos everywhere downstream."""
from __future__ import annotations

SHARD_THRESHOLD_LOC = 500_000


def shard_repo(store, repo):  # pragma: no cover - M2
    raise NotImplementedError("monorepo sharding is milestone M2")
