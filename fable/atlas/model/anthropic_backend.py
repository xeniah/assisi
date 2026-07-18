"""Anthropic adapter for the ModelBackend protocol."""
from __future__ import annotations

from typing import Any, Dict, List

from atlas.config import BackendConfig
from atlas.model.base import (
    CompletionRequest,
    CompletionResult,
    ModelCaps,
    ToolCall,
    Usage,
)
from atlas.model.tokens import approx_count


class AnthropicBackend:
    def __init__(self, name: str, cfg: BackendConfig):
        import anthropic  # lazy: not needed for offline work/tests

        self.name = name
        self.cfg = cfg
        self._client = anthropic.Anthropic()
        self._caps = ModelCaps(
            model_id=cfg.model,
            context_tokens=cfg.context_tokens,
            max_output_tokens=cfg.max_output_tokens,
            native_tool_calling=True,
            supports_json_schema=False,
            supports_prompt_caching=cfg.supports_prompt_caching,
            tokenizer="approx",
            price_in_per_mtok=cfg.price_in_per_mtok,
            price_out_per_mtok=cfg.price_out_per_mtok,
            price_cached_in_per_mtok=cfg.price_cached_in_per_mtok,
        )

    def caps(self) -> ModelCaps:
        return self._caps

    def count_tokens(self, text: str) -> int:
        return approx_count(text)

    def complete(self, req: CompletionRequest) -> CompletionResult:
        kwargs: Dict[str, Any] = dict(
            model=self.cfg.model,
            max_tokens=req.max_tokens,
            system=req.system,
            messages=req.messages,
        )
        if req.tools:
            kwargs["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in req.tools
            ]
        if req.stop:
            kwargs["stop_sequences"] = req.stop
        resp = self._client.messages.create(**kwargs)

        text_parts: List[str] = []
        tool_calls: List[ToolCall] = []
        for block in resp.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append(ToolCall(id=block.id, name=block.name, input=dict(block.input)))
        usage = Usage(
            in_tokens=resp.usage.input_tokens,
            out_tokens=resp.usage.output_tokens,
            cached_in_tokens=getattr(resp.usage, "cache_read_input_tokens", 0) or 0,
        )
        return CompletionResult(
            text="\n".join(text_parts) if text_parts else None,
            tool_calls=tool_calls,
            usage=usage,
            stop_reason=resp.stop_reason or "end_turn",
        )
