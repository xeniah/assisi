"""Harness-side shims that fill capability gaps (plan §3.3).

ToolShim: prompted tool-calling for backends without native support. The tools
are rendered as compressed signatures; the model must reply with exactly one
fenced JSON block. Parse failures are retried by the loop (charged to the ledger).
"""
from __future__ import annotations

import json
import re
from typing import List, Optional

from atlas.model.base import ToolCall, ToolSpec

_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def render_tools_prompt(tools: List[ToolSpec]) -> str:
    lines = [
        "You cannot call tools natively. To use a tool, reply with ONE fenced JSON block:",
        '```json\n{"tool": "<name>", "args": {...}}\n```',
        "Available tools:",
    ]
    for t in tools:
        props = t.input_schema.get("properties", {})
        sig = ", ".join(props.keys())
        lines.append(f"- {t.name}({sig}): {t.description}")
    return "\n".join(lines)


def parse_tool_call(text: str) -> Optional[ToolCall]:
    m = _FENCE.search(text or "")
    if not m:
        # tolerate a bare JSON object reply
        stripped = (text or "").strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            m_text = stripped
        else:
            return None
    else:
        m_text = m.group(1)
    try:
        obj = json.loads(m_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or "tool" not in obj:
        return None
    return ToolCall(id="shim-0", name=str(obj["tool"]), input=dict(obj.get("args") or {}))
