import json

import pytest

from factory import limits, pause


def paused(pending_head="", **state):
    return pause.from_state(dict(target_build="263.1", target_version="2026.3", **state),
                            role="time", cli="", reason="", resets_at=None, paused_at=1,
                            head="a" * 40, pending_head=pending_head)


def test_legacy_pause_omits_limits():
    block = pause.render(paused())
    assert '"limits"' not in block
    assert "limits" not in pause.restore(pause.parse(block))


def test_even_a_locally_confirmed_round_returns_untrusted_and_held():
    concern = dict(n=1, reviewer="codex", kind="compatibility", text="problem")
    p = paused(limits=dict(limits.initial(), spent=True), reviewed_sha="a" * 40, review=dict(concerns=[concern]),
               answers={"1": dict(status="fixed", text="claim")}, review_trusted=True,
               coordination=dict(confirmation="local only"))
    block = pause.render(p)
    assert "local only" not in block
    resumed = pause.restore(pause.parse(block))
    assert resumed["review_trusted"] is False
    assert resumed["limits"]["hold"] and resumed["limits"]["spent"]
    data = json.loads(pause.BLOCK.search(block).group(1))
    data["limits"]["hold"] = False
    with pytest.raises(ValueError, match="hold"):
        pause.parse(pause._encode(data))


@pytest.mark.parametrize("pending_head", ["", "b" * 40])
@pytest.mark.parametrize("count", [1, 500])
def test_limits_survive_body_and_round_cuts(pending_head, count):
    budget = dict(limits.initial(), decisions=15, consults=2, grills=1, stalled=2, spent=True, hold=True)
    concerns = [dict(n=i + 1, reviewer="codex", kind="correctness", text="x" * 2000) for i in range(count)]
    p = paused(pending_head, limits=budget, reviewed_sha="a" * 40, review=dict(concerns=concerns),
               confirmations=["private-confirmation"], session_id="private-session")
    block = pause.render(p)
    assert len(block) <= pause.BLOCK_BUDGET
    assert "private-" not in block
    restored = pause.parse(pause.with_block("x" * pause.MAX_BODY, block))
    assert restored.pending_head == pending_head
    assert (restored.round is None) == (count == 500)
    assert pause.restore(restored)["limits"] == budget


@pytest.mark.parametrize("bad", [None, {}, [], dict(limits.initial(), version=2),
                                 dict(limits.initial(), decisions=True), dict(limits.initial(), hold=1),
                                 dict(limits.initial(), session_id="private")])
def test_present_limits_must_validate(bad):
    with pytest.raises(ValueError):
        paused(limits=bad)
    data = json.loads(pause.BLOCK.search(pause.render(paused())).group(1))
    with pytest.raises(ValueError):
        pause.parse(pause._encode(dict(data, limits=bad)))
