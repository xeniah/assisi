"""The pluggable model contract (plan §3.1). Everything else compiles against this."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from typing import Protocol


@dataclass
class ModelCaps:
    model_id: str
    context_tokens: int
    max_output_tokens: int
    native_tool_calling: bool = True
    supports_json_schema: bool = False
    supports_prompt_caching: bool = False
    tokenizer: str = "approx"
    price_in_per_mtok: Optional[float] = None  # None => self-hosted
    price_out_per_mtok: Optional[float] = None
    price_cached_in_per_mtok: Optional[float] = None
    host_cost_per_hour: Optional[float] = None
    measured_tps: Optional[float] = None
    tool_fidelity: float = 1.0  # probed; 1.0 until a probe runs
    judgment_score: float = 1.0  # probed; strategies declare floors against this


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: Dict[str, Any]


@dataclass
class ToolCall:
    id: str
    name: str
    input: Dict[str, Any]


@dataclass
class Usage:
    in_tokens: int = 0
    out_tokens: int = 0
    cached_in_tokens: int = 0


@dataclass
class CompletionRequest:
    system: str
    messages: List[Dict[str, Any]]  # [{"role": "user"|"assistant", "content": str|blocks}]
    max_tokens: int
    tools: Optional[List[ToolSpec]] = None
    json_schema: Optional[Dict[str, Any]] = None
    cache_breakpoints: Optional[List[int]] = None  # ignored if unsupported
    stop: Optional[List[str]] = None


@dataclass
class CompletionResult:
    text: Optional[str]
    tool_calls: List[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = "end_turn"


class ModelBackend(Protocol):
    def caps(self) -> ModelCaps: ...

    def count_tokens(self, text: str) -> int: ...

    def complete(self, req: CompletionRequest) -> CompletionResult: ...
