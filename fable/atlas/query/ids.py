"""Canonical citation IDs (plan §4): the only currencies the model may cite.

Span ID:   repo@sha:path:start-end
Symbol ID: fuzzy:<repo>/<path>#<qualname>   (scip:... once tier-1 lands)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_SPAN_RE = re.compile(r"^(?P<repo>[^@]+)@(?P<sha>[^:]+):(?P<path>.+):(?P<start>\d+)-(?P<end>\d+)$")


@dataclass
class SpanId:
    repo: str
    sha: str
    path: str
    start: int
    end: int

    def __str__(self) -> str:
        return f"{self.repo}@{self.sha}:{self.path}:{self.start}-{self.end}"


def make_span(repo: str, sha: str, path: str, start: int, end: int) -> str:
    return str(SpanId(repo, sha, path, start, end))


def parse_span(s: str) -> Optional[SpanId]:
    m = _SPAN_RE.match(s.strip())
    if not m:
        return None
    return SpanId(
        repo=m.group("repo"), sha=m.group("sha"), path=m.group("path"),
        start=int(m.group("start")), end=int(m.group("end")),
    )


def is_symbol_id(s: str) -> bool:
    return s.startswith(("fuzzy:", "scip:")) and "#" in s


def symbol_repo(fqn: str) -> Optional[str]:
    if not is_symbol_id(fqn):
        return None
    body = fqn.split(":", 1)[1]
    return body.split("/", 1)[0] if "/" in body else None
