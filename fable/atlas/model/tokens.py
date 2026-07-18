"""Token counting per backend. Nothing stored on disk is denominated in model tokens;
counting happens at pack time against the active backend (plan §3.3)."""
from __future__ import annotations

from atlas.model.base import ModelCaps

# Calibrated at probe time when possible; conservative default for code-heavy text.
DEFAULT_BYTES_PER_TOKEN = 3.6
# Applied by the packer whenever the tokenizer is approximate (plan §5 overflow discipline).
APPROX_SAFETY_MARGIN = 1.10


def approx_count(text: str, bytes_per_token: float = DEFAULT_BYTES_PER_TOKEN) -> int:
    return max(1, round(len(text.encode("utf-8", errors="replace")) / bytes_per_token))


def make_counter(caps: ModelCaps):
    """Return a count_tokens callable for this backend.

    Exact tokenizers can be added per backend kind; anything else uses the
    calibrated approximation and the packer applies APPROX_SAFETY_MARGIN.
    """
    # All current backends count approximately; exact tokenizers slot in here.
    return approx_count


def is_approx(caps: ModelCaps) -> bool:
    return caps.tokenizer == "approx"
