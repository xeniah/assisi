"""Tier-2 semantic indexing (plan §6.1). Arrives at milestone M3:
syntax-aware byte-bounded chunks (<=1,500 bytes) + pinned embedding model +
sqlite-vec storage. Chunk boundaries are model-independent by design."""
from __future__ import annotations


def upgrade_repo(store, repo):  # pragma: no cover - M3
    raise NotImplementedError("semantic tier-2 indexing is milestone M3")
