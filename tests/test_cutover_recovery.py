"""Rehearse forward recovery against a bare remote and mocked GitHub."""
import run
from factory import limits, nodes, pause, prep, publish
from test_prep import checked_publish, forge, gh, git, plugin, resumed_prepared
from test_runtime import Script


def test_legacy_draft_resumes_without_inventing_limits(plugin, monkeypatch, tmp_path):
    record, _, pr = resumed_prepared(plugin, monkeypatch, tmp_path)
    assert '"limits"' not in pr["body"]
    assert "limits" not in record["state"]
    assert record["state"]["attempts"] == 1
    assert record["state"]["resume"]["head"] == pr["headRefOid"]


def test_repause_preserves_hold_and_spent_budget(plugin, monkeypatch, tmp_path):
    counts = dict(limits.initial(), decisions=7, spent=True, hold=True)
    record, out, _ = resumed_prepared(plugin, monkeypatch, tmp_path, counts=counts)
    sessions = Script()
    runner = run.Runner({}, sessions=sessions)
    work, intent = tmp_path / "compute" / "plugin", tmp_path / "intent.json"
    run.seed(runner, record, out, work, {"auto_gate": True, "intent_file": str(intent)})
    assert nodes.held_reason(runner.state)
    runner.step = "pause"
    runner.run()
    assert not sessions.calls
    run.bundle_result(intent, work)
    repo = tmp_path / "publish" / "plugin"
    prep.materialize(record, out, repo, None)
    checked, _ = publish.checked(publish.load(intent), record, repo, run.result_bundle(intent))
    assert not checked.ready
    assert pause.parse(checked.block).limits == counts


def test_manual_takeover_stops_prepared_publish(plugin, monkeypatch, tmp_path, gh, capsys):
    counts = dict(limits.initial(), decisions=7, spent=True, hold=True)
    record, out, pr = resumed_prepared(plugin, monkeypatch, tmp_path, counts=counts)
    intent, bundle, candidate = forge(tmp_path, out, record, kind="resumed", number=7,
                                      lease=pr["headRefOid"], limits=counts, held=True,
                                      progress=publish.progress(record["state"]))
    original = pr.copy()
    pr["labels"] = []
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: pr)
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    assert "status=already_handled" in capsys.readouterr().out
    assert not gh
    assert pr == original | {"labels": []}
    assert pr["isDraft"] and pause.parse(pr["body"]).limits == counts
    assert git(plugin[1], "rev-parse", record["branch"]) == original["headRefOid"] != candidate
