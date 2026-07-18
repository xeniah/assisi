"""Backend factory."""
from __future__ import annotations

from atlas.config import BackendConfig
from atlas.model.base import ModelBackend


def build_backend(name: str, cfg: BackendConfig) -> ModelBackend:
    if cfg.kind == "anthropic":
        from atlas.model.anthropic_backend import AnthropicBackend

        return AnthropicBackend(name, cfg)
    if cfg.kind in ("openai", "local"):
        raise NotImplementedError(
            f"backend kind '{cfg.kind}' arrives at milestone M4 (heterogeneity)"
        )
    raise ValueError(f"unknown backend kind: {cfg.kind}")
