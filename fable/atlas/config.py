"""atlas.toml loading and validation."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, Field

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


class BackendConfig(BaseModel):
    kind: str  # anthropic | openai | local | scripted
    model: str
    base_url: Optional[str] = None
    context_tokens: int = 200_000
    max_output_tokens: int = 8_192
    native_tool_calling: bool = True
    supports_json_schema: bool = False
    supports_prompt_caching: bool = True
    tokenizer: str = "approx"
    # Prices are user-supplied assumptions, never hardcoded facts.
    price_in_per_mtok: Optional[float] = None
    price_out_per_mtok: Optional[float] = None
    price_cached_in_per_mtok: Optional[float] = None
    host_cost_per_hour: Optional[float] = None
    measured_tps: Optional[float] = None


class RepoConfig(BaseModel):
    id: str
    path: str  # local checkout for now; remote clone management arrives with the watcher
    url: Optional[str] = None


class AtlasConfig(BaseModel):
    workspace: Path
    default_backend: str
    backends: Dict[str, BackendConfig]
    repos: List[RepoConfig] = Field(default_factory=list)
    default_cap_usd: float = 3.0
    golden_dir: Optional[Path] = None

    def repo(self, repo_id: str) -> RepoConfig:
        for r in self.repos:
            if r.id == repo_id:
                return r
        raise KeyError(f"unknown repo: {repo_id}")


def load_config(path: Path) -> AtlasConfig:
    raw = tomllib.loads(path.read_text())
    root = path.parent.resolve()
    workspace = Path(raw.get("workspace", root / ".atlas"))
    if not workspace.is_absolute():
        workspace = root / workspace
    backends = {name: BackendConfig(**cfg) for name, cfg in raw.get("backends", {}).items()}
    repos = []
    for r in raw.get("repos", []):
        p = Path(r["path"])
        if not p.is_absolute():
            p = root / p
        repos.append(RepoConfig(id=r["id"], path=str(p), url=r.get("url")))
    golden_dir = raw.get("golden_dir")
    if golden_dir is not None:
        golden_dir = Path(golden_dir)
        if not golden_dir.is_absolute():
            golden_dir = root / golden_dir
    return AtlasConfig(
        workspace=workspace,
        default_backend=raw["default_backend"],
        backends=backends,
        repos=repos,
        default_cap_usd=raw.get("default_cap_usd", 3.0),
        golden_dir=golden_dir,
    )


TEMPLATE = """\
# Atlas workspace configuration
workspace = ".atlas"
default_backend = "claude"
default_cap_usd = 3.0
golden_dir = "eval/golden"

[backends.claude]
kind = "anthropic"
model = "claude-sonnet-5"
context_tokens = 200000
max_output_tokens = 8192
# ASSUMPTION - verify against current pricing before relying on estimates:
price_in_per_mtok = 3.0
price_out_per_mtok = 15.0
price_cached_in_per_mtok = 0.3

# [[repos]]
# id = "my-repo"
# path = "/path/to/checkout"
"""
