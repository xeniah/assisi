"""Bridge artifacts (plan §5): schema'd, model-written compressions that cross
between map-reduce phases. Validated on receipt; one retry on failure.
Token ceilings are enforced by the packer at pack time.
"""
from __future__ import annotations

from typing import Any, Dict, List

SCHEMAS: Dict[str, Dict[str, Any]] = {
    "RepoDigest": {  # <=400 tokens; S1 per-repo compression
        "required": ["repo", "summary", "key_symbols", "citations"],
    },
    "ContractSheet": {  # <=600 tokens; S5's bridge between repo A and repo D
        "required": ["interface_fqn", "methods", "invariants", "change_delta"],
    },
    "FindingsTable": {  # reducer input; workers' structured verdicts
        "required": ["findings"],
    },
}


class BridgeValidationError(ValueError):
    pass


def validate(kind: str, obj: Dict[str, Any]) -> Dict[str, Any]:
    schema = SCHEMAS.get(kind)
    if schema is None:
        raise BridgeValidationError(f"unknown bridge kind: {kind}")
    missing: List[str] = [k for k in schema["required"] if k not in obj]
    if missing:
        raise BridgeValidationError(f"{kind} missing required keys: {missing}")
    return obj
