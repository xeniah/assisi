"""The closed-world tool set (plan §6.4): the model's only channel to corpus
facts. Every result carries canonical IDs; every ID is citable and verifiable.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from atlas.config import AtlasConfig
from atlas.index.store import Store
from atlas.model.base import ToolSpec
from atlas.query.ids import make_span

MAX_GREP_RESULTS = 30
MAX_SPAN_LINES = 200


class ToolError(Exception):
    pass


@dataclass
class ToolResult:
    text: str
    data: Optional[Dict[str, Any]] = None


def _obj(props: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


class Toolbox:
    def __init__(self, store: Store, config: AtlasConfig):
        self.store = store
        self.config = config
        self._sha_cache: Dict[str, str] = {}

    # -- helpers -------------------------------------------------------------

    def _repo_ids(self) -> List[str]:
        return [r.id for r in self.config.repos if self.store.repo_row(r.id)]

    def _sha(self, repo_id: str) -> str:
        if repo_id not in self._sha_cache:
            row = self.store.repo_row(repo_id)
            if row is None:
                raise ToolError(f"repo not indexed: {repo_id}")
            self._sha_cache[repo_id] = row["head_sha"]
        return self._sha_cache[repo_id]

    def _root(self, repo_id: str) -> Path:
        return Path(self.config.repo(repo_id).path)

    # -- tool specs ------------------------------------------------------------

    def specs(self) -> List[ToolSpec]:
        s = str
        return [
            ToolSpec("list_repos", "List indexed repos with size and index tier.",
                     _obj({}, [])),
            ToolSpec("repo_overview",
                     "Top-level structure, language mix, and declared dependencies of one repo.",
                     _obj({"repo": {"type": "string"}}, ["repo"])),
            ToolSpec("symbol_lookup",
                     "Find symbol definitions by name (or exact fqn). Returns ALL candidates "
                     "across repos - pick by fqn; never assume the first match.",
                     _obj({"name": {"type": "string"}}, ["name"])),
            ToolSpec("grep",
                     "Regex search file contents. Returns 'repo@sha:path:line-line: text' matches.",
                     _obj({"pattern": {"type": "string"},
                           "repo": {"type": "string", "description": "optional: restrict to one repo"},
                           "max_results": {"type": "integer"}}, ["pattern"])),
            ToolSpec("read_span",
                     "Read code by canonical ID 'repo@sha:path:start-end' (max 200 lines). "
                     "Optional context_lines expands the span.",
                     _obj({"id": {"type": "string"},
                           "context_lines": {"type": "integer"}}, ["id"])),
            ToolSpec("dep_query",
                     "Which repos depend on a library. Optional max_version filters to "
                     "resolved versions strictly below it.",
                     _obj({"dep_name": {"type": "string"},
                           "max_version": {"type": "string"}}, ["dep_name"])),
            ToolSpec("final_answer",
                     "Finish. answer: markdown. citations: list of IDs that appeared in "
                     "evidence (span IDs or symbol fqns). Every code claim needs one.",
                     _obj({"answer": {"type": "string"},
                           "citations": {"type": "array", "items": {"type": "string"}}},
                          ["answer", "citations"])),
        ]

    # -- dispatch ----------------------------------------------------------------

    def dispatch(self, name: str, args: Dict[str, Any]) -> ToolResult:
        handlers = {
            "list_repos": self._list_repos,
            "repo_overview": self._repo_overview,
            "symbol_lookup": self._symbol_lookup,
            "grep": self._grep,
            "read_span": self._read_span,
            "dep_query": self._dep_query,
        }
        if name not in handlers:
            raise ToolError(f"unknown tool: {name}")
        return handlers[name](**args)

    def _list_repos(self) -> ToolResult:
        rows = self.store.global_db.execute(
            "SELECT id, loc, tier, head_sha FROM repos ORDER BY id"
        ).fetchall()
        lines = [f"{r['id']} | {r['loc']} LOC | tier {r['tier']} | @{r['head_sha']}" for r in rows]
        return ToolResult("\n".join(lines) or "(no repos indexed)")

    def _repo_overview(self, repo: str) -> ToolResult:
        sha = self._sha(repo)
        shard = self.store.shard_db(repo)
        dirs = shard.execute(
            "SELECT CASE WHEN instr(path,'/')>0 THEN substr(path,1,instr(path,'/')-1) "
            "ELSE '(root)' END AS d, COUNT(*) AS n, SUM(loc) AS loc "
            "FROM files GROUP BY d ORDER BY loc DESC LIMIT 15"
        ).fetchall()
        langs = shard.execute(
            "SELECT lang, COUNT(*) AS n FROM files GROUP BY lang ORDER BY n DESC"
        ).fetchall()
        deps = self.store.global_db.execute(
            "SELECT dep_name, constraint_ FROM deps WHERE repo_id=? LIMIT 20", (repo,)
        ).fetchall()
        parts = [f"repo {repo} @{sha}"]
        parts.append("dirs: " + ", ".join(f"{d['d']}({d['n']} files, {d['loc']} LOC)" for d in dirs))
        parts.append("langs: " + ", ".join(f"{r['lang']}:{r['n']}" for r in langs))
        if deps:
            parts.append("deps: " + ", ".join(f"{d['dep_name']}{d['constraint_']}" for d in deps))
        return ToolResult("\n".join(parts))

    def _symbol_lookup(self, name: str) -> ToolResult:
        rows: List[str] = []
        for repo_id in self._repo_ids():
            shard = self.store.shard_db(repo_id)
            sha = self._sha(repo_id)
            hits = shard.execute(
                "SELECT * FROM symbols WHERE name=? OR fqn=? LIMIT 10", (name, name)
            ).fetchall()
            for h in hits:
                start, end = h["span"].split("-")
                span_id = make_span(repo_id, sha, h["path"], int(start), int(end))
                rows.append(
                    f"{h['fqn']} | {h['kind']} | {h['signature']} | {span_id} | precision={h['precision']}"
                )
        if rows:
            header = f"{len(rows)} definition(s) of '{name}':" + (
                "\nMULTIPLE CANDIDATES - disambiguate by fqn before relying on one." if len(rows) > 1 else ""
            )
            return ToolResult(header + "\n" + "\n".join(rows[:20]))
        # existence probe contract: a miss is stated verbatim, with nearest matches
        near: List[str] = []
        for repo_id in self._repo_ids():
            shard = self.store.shard_db(repo_id)
            hits = shard.execute(
                "SELECT fqn FROM symbols WHERE name LIKE ? LIMIT 3", (f"%{name}%",)
            ).fetchall()
            near.extend(h["fqn"] for h in hits)
        return ToolResult(
            f"no such symbol: {name}" + (f"\nnearest matches: {', '.join(near[:8])}" if near else "")
        )

    def _grep(self, pattern: str, repo: Optional[str] = None,
              max_results: int = MAX_GREP_RESULTS) -> ToolResult:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise ToolError(f"bad regex: {e}")
        max_results = min(int(max_results or MAX_GREP_RESULTS), 100)
        repos = [repo] if repo else self._repo_ids()
        out: List[str] = []
        total = 0
        for repo_id in repos:
            sha = self._sha(repo_id)
            root = self._root(repo_id)
            shard = self.store.shard_db(repo_id)
            for f in shard.execute("SELECT path FROM files ORDER BY path").fetchall():
                fp = root / f["path"]
                try:
                    text = fp.read_text(errors="replace")
                except OSError:
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    if rx.search(line):
                        total += 1
                        if len(out) < max_results:
                            sid = make_span(repo_id, sha, f["path"], i, i)
                            out.append(f"{sid}: {line.strip()[:200]}")
        suffix = f"\n(+{total - len(out)} more matches - refine the pattern)" if total > len(out) else ""
        return ToolResult(("\n".join(out) or f"no matches for /{pattern}/") + suffix)

    def _read_span(self, id: str, context_lines: int = 0) -> ToolResult:
        from atlas.query.ids import parse_span

        span = parse_span(id)
        if span is None:
            raise ToolError(f"malformed span id: {id!r} (want repo@sha:path:start-end)")
        root = self._root(span.repo)
        fp = root / span.path
        if not fp.is_file():
            raise ToolError(f"no such file in {span.repo}: {span.path}")
        lines = fp.read_text(errors="replace").splitlines()
        start = max(1, span.start - int(context_lines or 0))
        end = min(len(lines), span.end + int(context_lines or 0))
        if end - start + 1 > MAX_SPAN_LINES:
            end = start + MAX_SPAN_LINES - 1
        sha = self._sha(span.repo)
        canonical = make_span(span.repo, sha, span.path, start, end)
        body = "\n".join(f"{n:5d}| {lines[n - 1]}" for n in range(start, end + 1))
        return ToolResult(f"[{canonical}]\n{body}")

    def _dep_query(self, dep_name: str, max_version: Optional[str] = None) -> ToolResult:
        rows = self.store.global_db.execute(
            "SELECT repo_id, dep_name, constraint_, resolved, manifest_path FROM deps "
            "WHERE dep_name LIKE ?", (f"%{dep_name}%",)
        ).fetchall()
        if max_version:
            cap = _ver_tuple(max_version)
            rows = [r for r in rows if r["resolved"] and _ver_tuple(r["resolved"]) < cap]
        if not rows:
            return ToolResult(f"no repos depend on {dep_name}"
                              + (f" below {max_version}" if max_version else ""))
        lines = [
            f"{r['repo_id']}: {r['dep_name']} {r['constraint_'] or ''} "
            f"(resolved {r['resolved'] or '?'}) via {r['manifest_path']}"
            for r in rows
        ]
        return ToolResult("\n".join(lines))


def _ver_tuple(v: str):
    parts = re.findall(r"\d+", v)
    return tuple(int(p) for p in parts[:4]) or (0,)
