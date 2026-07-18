"""Grounding verifier (plan §6.4): every cited ID must resolve against the index
at the answer's snapshot SHAs. Unresolvable claims are stripped and counted;
more than MAX_STRIPPED fails the query rather than emitting fiction.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from atlas.index.store import Store
from atlas.query.ids import is_symbol_id, parse_span, symbol_repo

MAX_STRIPPED = 2


@dataclass
class Verification:
    kept: List[str] = field(default_factory=list)
    stripped: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.stripped) <= MAX_STRIPPED and bool(self.kept)


def _resolve_symbol(store: Store, fqn: str) -> bool:
    repo = symbol_repo(fqn)
    if repo is None or store.repo_row(repo) is None:
        return False
    row = store.shard_db(repo).execute(
        "SELECT 1 FROM symbols WHERE fqn=?", (fqn,)
    ).fetchone()
    return row is not None


def _resolve_span(store: Store, cite: str) -> bool:
    span = parse_span(cite)
    if span is None:
        return False
    repo_row = store.repo_row(span.repo)
    if repo_row is None:
        return False
    if span.sha not in ("*", repo_row["head_sha"]):
        return False
    frow = store.shard_db(span.repo).execute(
        "SELECT loc FROM files WHERE path=?", (span.path,)
    ).fetchone()
    if frow is None:
        return False
    return 1 <= span.start <= span.end <= max(1, frow["loc"])


def verify_citations(store: Store, citations: List[str]) -> Verification:
    v = Verification()
    for cite in citations:
        cite = cite.strip()
        if not cite:
            continue
        resolved = (
            _resolve_symbol(store, cite) if is_symbol_id(cite) else _resolve_span(store, cite)
        )
        (v.kept if resolved else v.stripped).append(cite)
    return v
