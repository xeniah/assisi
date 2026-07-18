from __future__ import annotations

from atlas.model.base import ToolSpec
from atlas.model.shims import parse_tool_call, render_tools_prompt

SPECS = [ToolSpec("grep", "search", {"type": "object", "properties": {"pattern": {}},
                                     "required": ["pattern"]})]


def test_render_lists_tools_compactly():
    prompt = render_tools_prompt(SPECS)
    assert "grep(pattern)" in prompt
    assert "fenced JSON" in prompt


def test_parse_fenced_json():
    tc = parse_tool_call('thinking...\n```json\n{"tool": "grep", "args": {"pattern": "x"}}\n```')
    assert tc.name == "grep" and tc.input == {"pattern": "x"}


def test_parse_bare_json():
    tc = parse_tool_call('{"tool": "grep", "args": {"pattern": "y"}}')
    assert tc.name == "grep"


def test_parse_garbage_returns_none():
    assert parse_tool_call("I think the answer is 42.") is None
    assert parse_tool_call("```json\n{not json}\n```") is None
