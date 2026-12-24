import json
from pathlib import Path

import pytest

from factory import limits, publish, selfeval


def retro(monkeypatch, tmp_path, **extra):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(publish, "factory_sha", lambda tree: "a" * 40)
    state = {"status": "escalated", "self_eval": "off", **extra}
    out = tmp_path / "retro"
    assert selfeval.deliver(lambda: state, out, tree=Path(__file__).parents[1], publish_dir=tmp_path) == 0
    data = json.loads((out / "retro.json").read_text(encoding="utf-8"))
    markdown = (out / "retro.md").read_text(encoding="utf-8")
    stats = (tmp_path / selfeval.STATS_FILE).read_text(encoding="utf-8")
    assert "private-advice" not in json.dumps(data) + markdown + stats
    return data, markdown, stats


def test_retro_only_shows_counts(monkeypatch, tmp_path):
    _, legacy, public = retro(monkeypatch, tmp_path)
    value = dict(limits.initial(), decisions=3, consults=2, grills=1, spent=True, hold=True)
    data, markdown, stats = retro(monkeypatch, tmp_path, limits=value, coordinator="private-advice")
    assert data["limits"] == {"decisions": 3, "consults": 2, "grills": 1, "stalled": 0}
    assert "Orchestration limits" in markdown
    assert markdown.replace("Orchestration limits: decisions=3, consults=2, grills=1, stalled=0\n\n", "") == legacy
    assert stats == public


@pytest.mark.parametrize("extra", [{}, {"limits": None}, {"limits": dict(limits.initial(), decisions=16)},
                                   {"limits": dict(limits.initial(), advice="private-advice")}])
def test_retro_omits_missing_or_invalid_limits(monkeypatch, tmp_path, extra):
    data, markdown, _ = retro(monkeypatch, tmp_path, **extra)
    assert "limits" not in data
    assert "Orchestration limits" not in markdown
