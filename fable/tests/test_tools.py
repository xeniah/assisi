from __future__ import annotations

import pytest

from atlas.query.tools import Toolbox, ToolError


@pytest.fixture()
def toolbox(indexed, store, config):
    return Toolbox(store, config)


def test_symbol_lookup_flags_homonyms(toolbox):
    res = toolbox.dispatch("symbol_lookup", {"name": "Validator"})
    assert "MULTIPLE CANDIDATES" in res.text
    assert "fixture-payments" in res.text and "fixture-billing" in res.text


def test_symbol_lookup_miss_states_no_such_symbol(toolbox):
    res = toolbox.dispatch("symbol_lookup", {"name": "GhostService"})
    assert res.text.startswith("no such symbol")


def test_grep_returns_citable_ids(toolbox):
    res = toolbox.dispatch("grep", {"pattern": r"svc\.execute", "repo": "fixture-payments",
                                    "max_results": 10})
    lines = res.text.splitlines()
    assert lines[0].startswith("fixture-payments@")
    assert ":src/handlers/h_000.ts:" in res.text
    assert "more matches" in res.text  # 60 call sites, capped at 10


def test_read_span_returns_canonical_header(toolbox, store):
    res = toolbox.dispatch("read_span", {"id": "fixture-payments@*:src/auth.ts:1-4"})
    sha = store.repo_row("fixture-payments")["head_sha"]
    assert res.text.startswith(f"[fixture-payments@{sha}:src/auth.ts:1-4]")
    assert "requireScope" in res.text


def test_dep_query_version_filter(toolbox):
    res = toolbox.dispatch("dep_query", {"dep_name": "libfoo", "max_version": "1.0"})
    assert "fixture-billing" in res.text
    assert "fixture-payments" not in res.text


def test_unknown_tool_raises(toolbox):
    with pytest.raises(ToolError):
        toolbox.dispatch("write_file", {"path": "x"})
