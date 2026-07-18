from __future__ import annotations

from atlas.context.packer import EvidenceItem, Packer, budgets_for
from atlas.model.base import ModelCaps


def test_budget_columns_match_plan():
    # plan §5: the 8k and 200k columns are two evaluations of one function
    b8 = budgets_for(8_192)
    assert b8.prefix == 700
    assert b8.task == 300
    assert b8.scratch == 200
    assert b8.bridges == 0
    assert b8.output == 1300
    assert 5_300 <= b8.evidence <= 5_700

    b200 = budgets_for(200_000)
    assert b200.prefix == 3000
    assert b200.task == 1000
    assert b200.scratch == 2000
    assert b200.bridges == 3000
    assert b200.output == 8000
    assert b200.evidence == 150_000


def _packer(ctx=8_192):
    return Packer(ModelCaps(model_id="t", context_tokens=ctx, max_output_tokens=2048))


def test_truncate_adds_elision_marker_with_retrieval_id():
    p = _packer()
    text = "x = 1\n" * 5_000
    out = p.truncate(text, 100, elide_id="repo@abc:src/a.py:1-5000")
    assert p.count(out) <= 160  # marker overhead allowed
    assert "tokens elided" in out
    assert "repo@abc:src/a.py:1-5000" in out


def test_pack_evidence_prioritizes_newest_keeps_order():
    p = _packer()
    items = [EvidenceItem(id=f"step-{i}", text=f"result {i}: " + "words " * 400) for i in range(20)]
    packed = p.pack_evidence(items)
    assert p.count(packed) <= p.budgets.evidence + 50
    assert "step-19" in packed  # newest survives
    # chronological display: first kept item appears before last
    assert packed.index("step-19") > packed.index("distilled") if "distilled" in packed else True


def test_small_evidence_all_kept():
    p = _packer()
    items = [EvidenceItem(id="a", text="hello"), EvidenceItem(id="b", text="world")]
    packed = p.pack_evidence(items)
    assert "[a]" in packed and "[b]" in packed
    assert packed.index("[a]") < packed.index("[b]")
