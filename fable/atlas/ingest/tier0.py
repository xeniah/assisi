"""Tier-0 structural ingestion (plan §6.1): tree-sitter symbols/skeletons +
manifest parsing into the deps table. CPU-only, no LLM tokens, runs fleet-wide.

Symbols extracted here carry precision='fuzzy' and fqn prefix 'fuzzy:'; SCIP
tier-1 replaces them with precise 'scip:' rows on first query touch (M2).
Falls back to a regex extractor if the tree-sitter wheels are unavailable.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from atlas.config import RepoConfig
from atlas.index.store import Store
from atlas.ingest import registry

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

try:
    from tree_sitter_language_pack import get_parser

    _TS_AVAILABLE = True
except Exception:  # pragma: no cover - import-environment dependent
    _TS_AVAILABLE = False

# node type -> symbol kind, per language. Containers qualify nested names.
NODE_KINDS: Dict[str, Dict[str, str]] = {
    "python": {
        "function_definition": "function",
        "class_definition": "class",
    },
    "typescript": {
        "function_declaration": "function",
        "class_declaration": "class",
        "method_definition": "method",
        "interface_declaration": "interface",
        "type_alias_declaration": "type",
        "enum_declaration": "enum",
    },
    "javascript": {
        "function_declaration": "function",
        "class_declaration": "class",
        "method_definition": "method",
    },
    "go": {
        "function_declaration": "function",
        "method_declaration": "method",
        "type_spec": "type",
    },
    "java": {
        "class_declaration": "class",
        "interface_declaration": "interface",
        "method_declaration": "method",
        "enum_declaration": "enum",
    },
}
CONTAINER_KINDS = {"class", "interface", "enum"}
# language-pack grammar names per detected lang
GRAMMAR = {"python": "python", "typescript": "tsx", "javascript": "javascript", "go": "go", "java": "java"}


@dataclass
class SymbolRec:
    name: str
    qualname: str
    kind: str
    start_line: int  # 1-indexed
    end_line: int
    signature: str
    doc_line: Optional[str]


def _first_line(text: bytes) -> str:
    return text.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()[:200]


def _python_docstring(node) -> Optional[str]:
    body = node.child_by_field_name("body")
    if body is None or body.named_child_count == 0:
        return None
    first = body.named_child(0)
    if first.type == "expression_statement" and first.named_child_count:
        inner = first.named_child(0)
        if inner.type == "string":
            line = _first_line(inner.text).strip("\"' ")
            return line or None
    return None


def _ts_symbols(lang: str, source: bytes) -> List[SymbolRec]:
    parser = get_parser(GRAMMAR[lang])
    tree = parser.parse(source)
    kinds = NODE_KINDS[lang]
    out: List[SymbolRec] = []

    def walk(node, quals: Tuple[str, ...]) -> None:
        kind = kinds.get(node.type)
        name_node = node.child_by_field_name("name") if kind else None
        next_quals = quals
        if kind and name_node is not None:
            name = name_node.text.decode("utf-8", errors="replace")
            qualname = ".".join(quals + (name,))
            doc = _python_docstring(node) if lang == "python" else None
            out.append(
                SymbolRec(
                    name=name,
                    qualname=qualname,
                    kind=kind,
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    signature=_first_line(node.text),
                    doc_line=doc,
                )
            )
            if kind in CONTAINER_KINDS:
                next_quals = quals + (name,)
        for child in node.children:
            walk(child, next_quals)

    walk(tree.root_node, ())
    return out


_REGEX_PATTERNS = {
    "python": re.compile(r"^(?P<i>\s*)(?:def|class)\s+(?P<name>\w+)", re.M),
    "typescript": re.compile(
        r"^\s*(?:export\s+)?(?:abstract\s+)?(?:function|class|interface|enum|type)\s+(?P<name>\w+)", re.M
    ),
    "javascript": re.compile(r"^\s*(?:export\s+)?(?:function|class)\s+(?P<name>\w+)", re.M),
    "go": re.compile(r"^func\s+(?:\([^)]*\)\s+)?(?P<name>\w+)|^type\s+(?P<name2>\w+)", re.M),
    "java": re.compile(r"^\s*(?:public|private|protected)?\s*(?:class|interface|enum)\s+(?P<name>\w+)", re.M),
}


def _regex_symbols(lang: str, source: bytes) -> List[SymbolRec]:
    """Degraded extractor used only when tree-sitter is unavailable."""
    text = source.decode("utf-8", errors="replace")
    out: List[SymbolRec] = []
    pattern = _REGEX_PATTERNS.get(lang)
    if pattern is None:
        return out
    for m in pattern.finditer(text):
        name = m.group("name") or (m.groupdict().get("name2") or "")
        if not name:
            continue
        line_no = text.count("\n", 0, m.start()) + 1
        line = text.splitlines()[line_no - 1].strip()[:200]
        out.append(SymbolRec(name, name, "symbol", line_no, line_no, line, None))
    return out


def extract_symbols(lang: str, source: bytes) -> List[SymbolRec]:
    if lang not in NODE_KINDS:
        return []
    if _TS_AVAILABLE:
        return _ts_symbols(lang, source)
    return _regex_symbols(lang, source)


# --- manifests -> deps ------------------------------------------------------

_PEP508 = re.compile(r"^\s*(?P<name>[A-Za-z0-9._-]+)\s*(?P<rest>.*)$")


def parse_manifest(rel: str, data: bytes) -> List[Tuple[str, str]]:
    """Return (dep_name, constraint) pairs for a recognized manifest file."""
    name = Path(rel).name
    deps: List[Tuple[str, str]] = []
    try:
        if name == "package.json":
            obj = json.loads(data)
            for section in ("dependencies", "devDependencies"):
                for dep, constraint in (obj.get(section) or {}).items():
                    deps.append((dep, str(constraint)))
        elif name == "requirements.txt":
            for line in data.decode("utf-8", errors="replace").splitlines():
                line = line.split("#", 1)[0].strip()
                m = _PEP508.match(line) if line else None
                if m and m.group("name"):
                    deps.append((m.group("name"), m.group("rest").strip()))
        elif name == "pyproject.toml":
            obj = tomllib.loads(data.decode("utf-8", errors="replace"))
            for spec in (obj.get("project", {}).get("dependencies") or []):
                m = _PEP508.match(spec)
                if m:
                    deps.append((m.group("name"), m.group("rest").strip()))
        elif name == "go.mod":
            in_block = False
            for line in data.decode("utf-8", errors="replace").splitlines():
                line = line.strip()
                if line.startswith("require ("):
                    in_block = True
                elif in_block and line == ")":
                    in_block = False
                elif in_block or line.startswith("require "):
                    parts = line.replace("require ", "").split()
                    if len(parts) >= 2 and "/" in parts[0]:
                        deps.append((parts[0], parts[1]))
        elif name == "pom.xml":
            text = data.decode("utf-8", errors="replace")
            for m in re.finditer(
                r"<dependency>.*?<groupId>(.*?)</groupId>.*?<artifactId>(.*?)</artifactId>"
                r"(?:.*?<version>(.*?)</version>)?.*?</dependency>",
                text,
                re.DOTALL,
            ):
                deps.append((f"{m.group(1)}:{m.group(2)}", m.group(3) or ""))
    except (ValueError, KeyError):
        return []
    return deps


MANIFEST_NAMES = {"package.json", "requirements.txt", "pyproject.toml", "go.mod", "pom.xml"}


# --- repo indexing -----------------------------------------------------------


def index_repo(store: Store, repo: RepoConfig) -> Dict[str, int]:
    """(Re)build the T0 index for one repo. Returns stats."""
    root = Path(repo.path)
    sha = registry.register_repo(store, repo)
    shard = store.shard_db(repo.id)
    shard.execute("DELETE FROM files")
    shard.execute("DELETE FROM symbols WHERE precision='fuzzy'")
    store.global_db.execute("DELETE FROM deps WHERE repo_id=?", (repo.id,))

    n_files = n_symbols = total_loc = 0
    for rel in registry.iter_files(root):
        data = (root / rel).read_bytes()
        lang = registry.SOURCE_EXTS.get(rel.suffix, "other")
        loc = data.count(b"\n") + 1
        total_loc += loc
        n_files += 1
        shard.execute(
            "INSERT OR REPLACE INTO files(path, blob_sha, lang, loc, bytes) VALUES (?,?,?,?,?)",
            (str(rel), registry.blob_sha(root / rel), lang, loc, len(data)),
        )
        for sym in extract_symbols(lang, data):
            fqn = f"fuzzy:{repo.id}/{rel}#{sym.qualname}"
            shard.execute(
                "INSERT OR REPLACE INTO symbols(fqn, name, kind, path, span, signature, doc_line, precision)"
                " VALUES (?,?,?,?,?,?,?,'fuzzy')",
                (fqn, sym.name, sym.kind, str(rel),
                 f"{sym.start_line}-{sym.end_line}", sym.signature, sym.doc_line),
            )
            n_symbols += 1
        if rel.name in MANIFEST_NAMES:
            for dep, constraint in parse_manifest(str(rel), data):
                store.global_db.execute(
                    "INSERT INTO deps(repo_id, dep_name, constraint_, resolved, manifest_path)"
                    " VALUES (?,?,?,?,?)",
                    (repo.id, dep, constraint, _resolved_version(constraint), str(rel)),
                )
    shard.commit()
    store.global_db.execute(
        "UPDATE repos SET tier=0, loc=?, last_fetch=? WHERE id=?",
        (total_loc, _dt.datetime.utcnow().isoformat(), repo.id),
    )
    store.global_db.commit()
    return {"files": n_files, "symbols": n_symbols, "loc": total_loc, "sha": sha}


def _resolved_version(constraint: str) -> str:
    """Best-effort concrete version from a constraint (lockfile parsing arrives M2)."""
    m = re.search(r"(\d+\.\d+(?:\.\d+)?)", constraint or "")
    return m.group(1) if m else ""
