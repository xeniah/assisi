from __future__ import annotations

import sys
from pathlib import Path
from typing import List

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
sys.path.insert(0, str(FIXTURES))

import make_fixtures  # noqa: E402

from atlas.config import AtlasConfig, BackendConfig, RepoConfig  # noqa: E402
from atlas.index.store import Store  # noqa: E402
from atlas.ingest.tier0 import index_repo  # noqa: E402
from atlas.model.base import CompletionRequest, CompletionResult, ModelCaps, Usage  # noqa: E402
from atlas.model.tokens import approx_count  # noqa: E402


@pytest.fixture(scope="session")
def fixture_repos() -> Path:
    return make_fixtures.main()


@pytest.fixture()
def config(fixture_repos: Path, tmp_path: Path) -> AtlasConfig:
    return AtlasConfig(
        workspace=tmp_path / ".atlas",
        default_backend="scripted",
        backends={},
        repos=[
            RepoConfig(id="fixture-payments", path=str(fixture_repos / "fixture-payments")),
            RepoConfig(id="fixture-billing", path=str(fixture_repos / "fixture-billing")),
        ],
    )


@pytest.fixture()
def store(config: AtlasConfig) -> Store:
    s = Store(config.workspace)
    yield s
    s.close()


@pytest.fixture()
def indexed(config: AtlasConfig, store: Store):
    """Store with both fixture repos T0-indexed."""
    stats = {r.id: index_repo(store, r) for r in config.repos}
    return stats


class ScriptedBackend:
    """Deterministic ModelBackend: pops pre-scripted results. Proves the
    pluggable interface and lets the loop run offline at an 8k window."""

    def __init__(self, script: List[CompletionResult], context_tokens: int = 8192):
        self.script = list(script)
        self.requests: List[CompletionRequest] = []
        self._caps = ModelCaps(
            model_id="scripted",
            context_tokens=context_tokens,
            max_output_tokens=2048,
            native_tool_calling=True,
            supports_prompt_caching=False,
            price_in_per_mtok=1.0,
            price_out_per_mtok=5.0,
        )

    def caps(self) -> ModelCaps:
        return self._caps

    def count_tokens(self, text: str) -> int:
        return approx_count(text)

    def complete(self, req: CompletionRequest) -> CompletionResult:
        self.requests.append(req)
        if not self.script:
            raise AssertionError("scripted backend exhausted")
        res = self.script.pop(0)
        if res.usage.in_tokens == 0:
            res.usage = Usage(
                in_tokens=self.count_tokens(req.system)
                + sum(self.count_tokens(str(m.get("content", ""))) for m in req.messages),
                out_tokens=res.usage.out_tokens or 50,
            )
        return res
