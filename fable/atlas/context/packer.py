"""Context packer (plan §5): assembles each model call as zones rendered from
the session ledger. Zone budgets are one function of caps.context_tokens; the
plan's 8k and 200k columns are two evaluations of it (asserted in tests).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from atlas.context.ledger import SessionLedger
from atlas.model.base import ModelCaps
from atlas.model.tokens import APPROX_SAFETY_MARGIN, is_approx, make_counter


@dataclass
class ZoneBudgets:
    prefix: int
    task: int
    scratch: int
    bridges: int
    evidence: int
    output: int


def _clamp(v: float, lo: int, hi: int) -> int:
    return int(max(lo, min(hi, v)))


def budgets_for(context_tokens: int) -> ZoneBudgets:
    ct = context_tokens
    prefix = _clamp(ct * 0.015, 700, 3000)
    task = _clamp(ct * 0.005, 300, 1000)
    scratch = _clamp(ct * 0.010, 200, 2000)
    bridges = 0 if ct <= 16_384 else _clamp(ct * 0.015, 0, 3000)
    output = _clamp(ct * 0.040, 1300, 8000)
    margin = int(ct * 0.02)
    evidence = min(ct - prefix - task - scratch - bridges - output - margin, int(ct * 0.75))
    return ZoneBudgets(prefix, task, scratch, bridges, evidence, output)


@dataclass
class EvidenceItem:
    id: str  # retrieval ID; recourse to elided content is a tool call, not a guess
    text: str


class Packer:
    def __init__(self, caps: ModelCaps):
        self.caps = caps
        self.budgets = budgets_for(caps.context_tokens)
        self._raw_count = make_counter(caps)
        self._margin = APPROX_SAFETY_MARGIN if is_approx(caps) else 1.0

    def count(self, text: str) -> int:
        return math.ceil(self._raw_count(text) * self._margin)

    def truncate(self, text: str, max_tokens: int, elide_id: Optional[str] = None) -> str:
        if self.count(text) <= max_tokens:
            return text
        # proportional character cut, then append the elision marker with retrieval ID
        ratio = max_tokens / max(1, self.count(text))
        keep_chars = max(80, int(len(text) * ratio * 0.9))
        head = text[:keep_chars]
        lost = self.count(text) - self.count(head)
        ref = f" fetch {elide_id}" if elide_id else ""
        return head + f"\n…[{lost} tokens elided:{ref}]"

    def pack_evidence(self, items: List[EvidenceItem]) -> str:
        """Newest items have priority; output stays in chronological order."""
        budget = self.budgets.evidence
        kept: List[Tuple[int, str]] = []
        used = 0
        for idx in range(len(items) - 1, -1, -1):
            item = items[idx]
            block = f"[{item.id}]\n{item.text}"
            cost = self.count(block)
            if cost > budget - used:
                remaining = budget - used
                if remaining > 200 and not kept:
                    # never send an empty evidence zone if anything exists
                    block = self.truncate(block, remaining, elide_id=item.id)
                    kept.append((idx, block))
                    used += self.count(block)
                break
            kept.append((idx, block))
            used += cost
        kept.sort(key=lambda p: p[0])
        dropped = len(items) - len(kept)
        parts = [b for _, b in kept]
        if dropped:
            parts.insert(0, f"…[{dropped} earlier tool results distilled into 'Established so far']")
        return "\n\n".join(parts)

    def render_scratch(self, ledger: SessionLedger) -> str:
        """Zone 3: templated by harness code from ledger events - never model-summarized."""
        lines: List[str] = []
        events = ledger.events(kinds=["tool_call", "finding"])
        for ev in events:
            if ev["_kind"] == "tool_call":
                lines.append(f"- called {ev['tool']}({_short_args(ev.get('args', {}))})")
            else:
                cites = ",".join(ev.get("citations", [])[:3])
                lines.append(f"- FINDING: {ev['text']}" + (f" [{cites}]" if cites else ""))
        if not lines:
            return "(no steps taken yet)"
        text = "\n".join(lines)
        while self.count(text) > self.budgets.scratch and len(lines) > 1:
            lines = lines[1:]
            text = "…earlier steps elided\n" + "\n".join(lines)
        return text


def _short_args(args: Dict) -> str:
    s = ", ".join(f"{k}={str(v)[:40]!r}" for k, v in args.items())
    return s[:120]
