from __future__ import annotations


def test_symbols_extracted(indexed, store):
    payments = store.shard_db("fixture-payments")
    rows = payments.execute("SELECT * FROM symbols WHERE name='ChargeService'").fetchall()
    assert len(rows) == 1
    assert rows[0]["kind"] == "class"
    assert rows[0]["path"] == "src/charge_service.ts"
    assert rows[0]["precision"] == "fuzzy"
    assert rows[0]["fqn"].startswith("fuzzy:fixture-payments/")


def test_homonym_exists_in_both_repos(indexed, store):
    hits = []
    for repo in ("fixture-payments", "fixture-billing"):
        shard = store.shard_db(repo)
        hits += shard.execute("SELECT fqn FROM symbols WHERE name='Validator'").fetchall()
    assert len(hits) == 2  # the S2 trap is present


def test_method_qualified_names(indexed, store):
    payments = store.shard_db("fixture-payments")
    row = payments.execute(
        "SELECT fqn FROM symbols WHERE name='execute' AND kind='method'"
    ).fetchone()
    assert row is not None
    assert "ChargeService.execute" in row["fqn"]


def test_deps_parsed(indexed, store):
    rows = store.global_db.execute(
        "SELECT repo_id, constraint_, resolved FROM deps WHERE dep_name='libfoo' ORDER BY repo_id"
    ).fetchall()
    assert [r["repo_id"] for r in rows] == ["fixture-billing", "fixture-payments"]
    billing = rows[0]
    assert billing["resolved"] == "0.9.1"


def test_repo_registered_with_sha(indexed, store):
    row = store.repo_row("fixture-payments")
    assert row is not None
    assert row["tier"] == 0
    assert len(row["head_sha"]) == 12
    assert row["loc"] > 0
