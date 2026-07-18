from __future__ import annotations

from atlas.query.verifier import verify_citations


def test_valid_span_kept(indexed, store):
    sha = store.repo_row("fixture-payments")["head_sha"]
    v = verify_citations(store, [f"fixture-payments@{sha}:src/charge_service.ts:1-5"])
    assert v.kept and not v.stripped and v.ok


def test_wildcard_sha_allowed(indexed, store):
    v = verify_citations(store, ["fixture-payments@*:src/auth.ts:1-3"])
    assert v.ok


def test_wrong_sha_stripped(indexed, store):
    v = verify_citations(store, ["fixture-payments@deadbeef0000:src/auth.ts:1-3"])
    assert v.stripped and not v.kept


def test_fictional_path_stripped(indexed, store):
    v = verify_citations(store, ["fixture-payments@*:src/nonexistent.ts:1-3"])
    assert v.stripped


def test_out_of_range_lines_stripped(indexed, store):
    v = verify_citations(store, ["fixture-payments@*:src/auth.ts:900-950"])
    assert v.stripped


def test_symbol_fqn_resolves(indexed, store):
    row = store.shard_db("fixture-payments").execute(
        "SELECT fqn FROM symbols WHERE name='ChargeService'"
    ).fetchone()
    v = verify_citations(store, [row["fqn"], "fuzzy:fixture-payments/nope.ts#Ghost"])
    assert row["fqn"] in v.kept
    assert "fuzzy:fixture-payments/nope.ts#Ghost" in v.stripped


def test_more_than_two_strips_fails(indexed, store):
    bogus = [f"fixture-payments@*:src/ghost{i}.ts:1-2" for i in range(3)]
    good = ["fixture-payments@*:src/auth.ts:1-3"]
    v = verify_citations(store, good + bogus)
    assert not v.ok  # plan §6.4: >2 stripped fails the query
