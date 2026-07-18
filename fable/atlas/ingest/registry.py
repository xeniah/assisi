"""Repo registry: file walking, blob hashing, merkle roots (plan §6.1 T0)."""
from __future__ import annotations

import datetime as _dt
import hashlib
import subprocess
from pathlib import Path
from typing import Iterator, Optional

from atlas.config import RepoConfig
from atlas.index.store import Store

IGNORE_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "dist", "build",
    "target", "__pycache__", ".atlas", ".idea", ".vscode", "vendor",
}
SOURCE_EXTS = {
    ".py": "python", ".ts": "typescript", ".tsx": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".go": "go", ".java": "java",
    ".yaml": "config", ".yml": "config", ".json": "config", ".toml": "config",
    ".tf": "config", ".proto": "config", ".md": "doc", ".txt": "doc",
    ".mod": "config", ".xml": "config",
}
MAX_FILE_BYTES = 1_000_000


def iter_files(root: Path) -> Iterator[Path]:
    """Yield indexable source files under root, relative paths, deterministic order."""
    stack = [root]
    found = []
    while stack:
        d = stack.pop()
        for entry in sorted(d.iterdir()):
            if entry.is_dir():
                if entry.name not in IGNORE_DIRS and not entry.is_symlink():
                    stack.append(entry)
            elif entry.is_file() and entry.suffix in SOURCE_EXTS:
                try:
                    if entry.stat().st_size <= MAX_FILE_BYTES:
                        found.append(entry.relative_to(root))
                except OSError:
                    continue
    return iter(sorted(found))


def blob_sha(path: Path) -> str:
    data = path.read_bytes()
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


def merkle_root(root: Path) -> str:
    h = hashlib.sha1()
    for rel in iter_files(root):
        h.update(str(rel).encode())
        h.update(blob_sha(root / rel).encode())
    return h.hexdigest()


def head_sha(root: Path, merkle: Optional[str] = None) -> str:
    """Git HEAD if this is a git checkout; else the merkle root stands in."""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        if out.returncode == 0:
            return out.stdout.strip()[:12]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return (merkle or merkle_root(root))[:12]


def register_repo(store: Store, repo: RepoConfig) -> str:
    """Upsert the repo row; returns the head sha used in citation IDs."""
    root = Path(repo.path)
    merkle = merkle_root(root)
    sha = head_sha(root, merkle)
    store.global_db.execute(
        "INSERT INTO repos(id, url, head_sha, last_fetch, merkle_root)"
        " VALUES (?,?,?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET head_sha=excluded.head_sha,"
        " last_fetch=excluded.last_fetch, merkle_root=excluded.merkle_root",
        (repo.id, repo.url, sha, _dt.datetime.utcnow().isoformat(), merkle),
    )
    store.global_db.commit()
    return sha
