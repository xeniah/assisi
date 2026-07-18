"""SQLite storage: one global atlas.db + one DB per repo shard (plan §4).

sqlite-vec vector tables arrive with tier 2 (M3); the chunks table is created now
so chunk boundaries (byte-denominated, model-independent) have a home.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Dict

GLOBAL_DDL = """
CREATE TABLE IF NOT EXISTS repos(
  id TEXT PRIMARY KEY, url TEXT, head_sha TEXT, last_fetch TEXT,
  merkle_root TEXT, tier INT DEFAULT 0, activity TEXT DEFAULT 'warm', loc INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS shards(
  shard_id TEXT PRIMARY KEY, repo_id TEXT, root_path TEXT);
CREATE TABLE IF NOT EXISTS deps(
  repo_id TEXT, dep_name TEXT, constraint_ TEXT, resolved TEXT, manifest_path TEXT);
CREATE TABLE IF NOT EXISTS service_edges(
  src TEXT, dst TEXT, kind TEXT, provenance TEXT, confidence REAL, evidence TEXT);
CREATE TABLE IF NOT EXISTS query_log(
  id TEXT PRIMARY KEY, ts TEXT, class TEXT, strategy TEXT, repos_touched TEXT,
  est_low REAL, est_high REAL, actual REAL, status TEXT);
CREATE TABLE IF NOT EXISTS cost_events(
  query_id TEXT, ts TEXT, kind TEXT, model_id TEXT,
  in_tok INT, out_tok INT, cached_tok INT, usd REAL);
CREATE TABLE IF NOT EXISTS session_ledger(
  query_id TEXT, seq INT, kind TEXT, body TEXT, PRIMARY KEY(query_id, seq));
"""

SHARD_DDL = """
CREATE TABLE IF NOT EXISTS files(
  path TEXT PRIMARY KEY, blob_sha TEXT, lang TEXT, loc INT, bytes INT);
CREATE TABLE IF NOT EXISTS symbols(
  fqn TEXT PRIMARY KEY, name TEXT, kind TEXT, path TEXT, span TEXT,
  signature TEXT, doc_line TEXT, precision TEXT DEFAULT 'fuzzy');
CREATE INDEX IF NOT EXISTS symbols_name ON symbols(name);
CREATE TABLE IF NOT EXISTS refs(
  fqn TEXT, path TEXT, line INT, snippet_norm_hash TEXT,
  enclosing_fqn TEXT, precision TEXT DEFAULT 'fuzzy');
CREATE INDEX IF NOT EXISTS refs_fqn ON refs(fqn);
CREATE TABLE IF NOT EXISTS call_edges(
  caller_fqn TEXT, callee_fqn TEXT, kind TEXT DEFAULT 'static');
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY, path TEXT, byte_span TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS cards(
  scope TEXT, key TEXT, body TEXT, model_id TEXT, generated_at TEXT,
  stale INT DEFAULT 0, PRIMARY KEY(scope, key));
"""


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


class Store:
    def __init__(self, workspace: Path):
        self.workspace = workspace
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "shards").mkdir(exist_ok=True)
        self.global_db = _connect(workspace / "atlas.db")
        self.global_db.executescript(GLOBAL_DDL)
        self.global_db.commit()
        self._shards: Dict[str, sqlite3.Connection] = {}

    def shard_db(self, shard_id: str) -> sqlite3.Connection:
        if shard_id not in self._shards:
            conn = _connect(self.workspace / "shards" / f"{shard_id}.db")
            conn.executescript(SHARD_DDL)
            conn.commit()
            self._shards[shard_id] = conn
        return self._shards[shard_id]

    def shard_ids(self) -> list:
        rows = self.global_db.execute("SELECT id FROM repos ORDER BY id").fetchall()
        return [r["id"] for r in rows]

    def repo_row(self, repo_id: str):
        return self.global_db.execute("SELECT * FROM repos WHERE id=?", (repo_id,)).fetchone()

    def close(self) -> None:
        for conn in self._shards.values():
            conn.close()
        self.global_db.close()
