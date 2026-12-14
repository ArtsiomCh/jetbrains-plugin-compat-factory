import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.sqlite import SqliteSaver

import run
from factory import hub, pause, publish, quota, selfeval

TREE = Path(__file__).resolve().parents[1]
SHA = "a" * 40
PUBLIC = {"stage": "review", "kind": "routing", "rule_pointer": "docs/design.md#review", "confidence": "high"}
PRIVATE = {**PUBLIC, "evidence_pointer": "history:1", "counterfactual": "<private note>"}
STATS = {"factory_sha": SHA, "mode": "compat", "outcome": "escalated", "attempts": 2, "review_rounds": 1,
         "findings": [PUBLIC]}


@pytest.mark.parametrize("setting", ["Codex:model:high", "codex", "auto:", "claude::high", "codex:m:high:extra",
                                     "claude:--model:high", "codex:m:wrong", "claude:m:high\n", " codex:m:high"])
def test_rejects_malformed_setting(setting):
    with pytest.raises(ValueError, match="vendor:model:effort"):
        selfeval.setting(setting)


@pytest.mark.parametrize("flag, model", [("true", "codex:gpt-6.2-sol:high"), ("false", "claude:opus:high")])
def test_auto_resolves_using_codex_flag(monkeypatch, flag, model):
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", flag)
    assert selfeval.resolve("auto") == model
    assert selfeval.resolve("off") == "off"


def test_explicit_codex_without_ci_login_is_refused_at_start(monkeypatch):
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", "false")
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", "--self-eval", "codex:sol:high"])
    with pytest.raises(SystemExit) as error:
        run.main()
    assert error.value.code == 2


@pytest.mark.parametrize("outcome, attempts, history, expected", [
    ("already_compatible", 0, [], False),
    ("pr_opened", 0, ["Review of attempt 0: approve (0 concerns)"], False),
    ("pr_opened", 1, ["Verify (attempt 0): exit 1, problems build", "Agent attempt 1: exit 0, committed: fix"], False),
    ("pr_opened", 2, [], True),
    ("pr_opened", 1, ["Review of attempt 1 by codex:sol:high: request_changes (1 concerns)\n- Concern"], True),
    ("pr_opened", 1, ["Reviewer fallback: codex:luna:high (5h at 95%)"], True),
    ("pr_opened", 1, ["Claude quota before agent attempt 1: 5h 79%; coder claude:sonnet:high instead of claude:opus:high"], True),
    ("pr_opened", 1, ["Maintainer: revise"], True),
    ("pr_opened", 1, ["Agent attempt 1: exit 0, no commit message saying what and why"], True),
    ("escalated", 0, [], True),
    ("paused", 0, [], True),
    ("out_of_time", 0, [], True),
    ("failed", 0, [], True),
])
def test_friction_gate(outcome, attempts, history, expected):
    assert selfeval.has_friction({"history": history}, outcome, attempts) == expected


@pytest.mark.parametrize("state", [
    {"concern_counts": [0], "review": {"verdict": "approve", "concerns": []},
     "history": ["Review of attempt 1 by codex:sol:high: approve (0 concerns)"]},
    # Restored on a resume from the paused run's block: not this run's friction.
    {"concern_counts": [2], "review": {"verdict": "request_changes", "concerns": ["earlier"]},
     "history": ["Resuming paused PR https://github.com/o/r/pull/1 (the job ran out of time; 1 attempt(s) used)",
                 "Review of attempt 2 by codex:sol:high: approve (0 concerns)"]},
])
def test_clean_review_and_restored_concerns_are_no_friction(state):
    assert not selfeval.has_friction(state, "pr_opened", 1)


def window(used: float) -> quota.Quota:
    return quota.Quota(used, False, windows=(("5h", quota._Window(used, None, False, 300)),))


def test_url_only_carries_form_fields():
    query = parse_qs(urlsplit(selfeval.report_url(STATS, TREE, SHA)).query)
    assert query == {"template": ["run-report.yml"], "factory_sha": [SHA], "mode": ["compat"],
                     "outcome": ["escalated"], "attempts": ["2"], "review_rounds": ["1"],
                     "findings": ["review | routing | docs/design.md#review | high"]}
    form = yaml.safe_load((TREE / ".github/ISSUE_TEMPLATE/run-report.yml").read_text(encoding="utf-8"))
    fields = {item.get("id"): item for item in form["body"]}
    assert set(query) - {"template"} <= fields.keys()
    assert form["labels"] == ["run-report"] and fields["privacy"]["attributes"]["options"][0]["required"]


@pytest.mark.parametrize("change", [
    {"factory_sha": "b" * 40}, {"mode": "other"}, {"outcome": "pr_opened\n"}, {"attempts": True},
    {"review_rounds": "1"}, {"findings": [PRIVATE]}, {"findings": [{**PUBLIC, "confidence": "certain"}]},
    {"findings": [{**PUBLIC, "rule_pointer": "docs/design.md#missing"}]},
    {"findings": [{**PUBLIC, "rule_pointer": "factory/prompts/private.md"}]},
    {"findings": [{**PUBLIC, "rule_pointer": "../design.md#review"}]},
])
def test_url_falls_back_for_untrusted_values(change):
    assert selfeval.report_url({**STATS, **change}, TREE, SHA) == selfeval.REPORT_FORM


def test_url_drops_findings_to_fit_then_opens_the_blank_form(monkeypatch):
    one = selfeval.report_url(STATS, TREE, SHA)
    monkeypatch.setattr(selfeval, "MAX_URL", len(one))
    assert selfeval.report_url({**STATS, "findings": [PUBLIC, PUBLIC]}, TREE, SHA) == one
    monkeypatch.setattr(selfeval, "MAX_URL", len(selfeval.REPORT_FORM))
    assert selfeval.report_url(STATS, TREE, SHA) == selfeval.REPORT_FORM


@pytest.mark.parametrize("data", [
    {"no_actionable_finding": True, "findings": [PRIVATE]},
    {"no_actionable_finding": False, "findings": []},
    {"no_actionable_finding": False, "findings": [{**PRIVATE, "kind": "arbitrary"}]},
    {"no_actionable_finding": False, "findings": [{**PRIVATE, "evidence_pointer": "secret"}]},
    {"no_actionable_finding": False, "findings": [PRIVATE] * (selfeval.MAX_FINDINGS + 1)},
    {"no_actionable_finding": False, "findings": [{**PRIVATE, "counterfactual": "x" * 1201}]},
])
def test_evaluation_schema_requires_grounded_findings_or_no_finding(data):
    with pytest.raises(ValueError):
        selfeval.Evaluation.model_validate(data)


def test_checkpoint_is_read_only_and_scoped_to_its_thread(tmp_path):
    db = str(tmp_path / "factory.sqlite")
    with SqliteSaver.from_conn_string(db) as saver:
        for thread in ("wanted", "unrelated"):
            checkpoint = empty_checkpoint()
            checkpoint["channel_values"] = {"history": [thread], "status": "escalated"}
            saver.put({"configurable": {"thread_id": thread, "checkpoint_ns": ""}}, checkpoint, {}, {})
    assert selfeval.checkpoint(db, "wanted")["history"] == ["wanted"]
    with pytest.raises(ValueError):
        selfeval.checkpoint(db, "unknown")


@pytest.mark.parametrize("spec", ["claude:opus:high", "codex:sol:high"])
def test_cli_is_read_only_without_github_access(monkeypatch, spec):
    result = {"no_actionable_finding": False, "findings": [PRIVATE]}
    monkeypatch.setenv("GH_TOKEN", "credential-only-for-the-parent")
    monkeypatch.setenv("GITHUB_OUTPUT", "workflow-command-file")

    def invoke(cmd, *, env, cwd, timeout, input):
        assert "GH_TOKEN" not in env and "GITHUB_OUTPUT" not in env
        assert not (cwd / ".git").exists() and timeout == 30 and input == "retrospective"
        if cmd[0] == "codex":
            assert cmd[cmd.index("--sandbox") + 1] == "read-only"
            assert "--ephemeral" in cmd and "--skip-git-repo-check" in cmd and cmd[-1] == "-"
            assert {"--ignore-user-config", "--ignore-rules"} <= set(cmd)
            disabled = {cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--disable"}
            assert {"shell_tool", "unified_exec"} <= disabled
            assert not any(cwd.iterdir())
            Path(cmd[cmd.index("--output-last-message") + 1]).write_text(json.dumps(result), encoding="utf-8")
            return 0, "", ""
        assert "--safe-mode" in cmd and cmd[cmd.index("--tools") + 1] == ""
        schema = cmd[cmd.index("--json-schema") + 1]
        assert all(keyword not in schema for keyword in ("maxLength", "minLength", "maxItems"))
        return 0, json.dumps({"structured_output": result}), ""

    monkeypatch.setattr(selfeval, "run", invoke)
    assert selfeval._evaluate(spec, "retrospective", 30).model_dump() == result


def deliver(monkeypatch, tmp_path, state, *, evaluation=None, reading=quota.Quota()):
    monkeypatch.setattr(publish, "factory_sha", lambda _tree: SHA)
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", "false")
    monkeypatch.setattr(quota, "read", lambda spec, role: reading)
    monkeypatch.setattr(selfeval, "_evaluate", evaluation or (lambda *args: pytest.fail("unneeded evaluator call")))
    out = tmp_path / "retro"
    assert selfeval.deliver(lambda: state, out, tree=TREE, publish_dir=tmp_path) == 0
    return out, tmp_path / selfeval.STATS_FILE


def test_outputs_keep_model_prose_and_evidence_private(monkeypatch, tmp_path):
    def evaluate(spec, prompt, timeout):
        assert spec == "claude:opus:high"
        assert "untrusted data" in prompt and "history:1" in prompt and "private plugin" in prompt
        assert timeout <= selfeval.TIMEOUT
        return selfeval.Evaluation(no_actionable_finding=False, findings=[selfeval.Finding(**PRIVATE)])

    state = {"status": "paused", "attempts": 5, "initial_attempts": 4,
             "history": ["Review of attempt 5 by claude:opus:high: request_changes (1 concerns)\nprivate plugin"]}
    out, stats_path = deliver(monkeypatch, tmp_path, state, evaluation=evaluate)
    stats = json.loads(stats_path.read_text(encoding="utf-8"))
    assert stats == {**STATS, "outcome": "paused", "attempts": 1}
    assert json.loads((out / "retro.json").read_text(encoding="utf-8"))["evaluation"]["findings"] == [PRIVATE]
    md = (out / "retro.md").read_text(encoding="utf-8")
    assert "Partial run." in md and "Same vendor as the coder." in md and "&lt;private note&gt;" in md
    assert "private+note" not in selfeval.report_url(stats, TREE, SHA)


@pytest.mark.parametrize("state, reading, note", [
    ({"status": "already_compatible"}, quota.Quota(), "No friction, not evaluated."),
    ({"status": "pr_opened", "attempts": 2, "self_eval": "off"}, quota.Quota(), "Self-evaluation is off."),
    ({"status": "escalated"}, window(quota.FALLBACK_AT), "Skipped because the evaluator is near its quota."),
    ({"status": "escalated"}, quota.Quota(50, True), "Skipped because the evaluator is near its quota."),
])
def test_retrospective_skips_without_a_model_call(monkeypatch, tmp_path, state, reading, note):
    out, _ = deliver(monkeypatch, tmp_path, state, reading=reading)
    assert note in (out / "retro.md").read_text(encoding="utf-8")


def test_runs_above_the_coders_threshold_and_records_its_time(monkeypatch, tmp_path):
    calls = []
    out, _ = deliver(monkeypatch, tmp_path, {"status": "escalated"}, reading=window(quota.threshold() + 10),
                     evaluation=lambda *args: calls.append(args) or selfeval.Evaluation(no_actionable_finding=True,
                                                                                        findings=[]))
    data = json.loads((out / "retro.json").read_text(encoding="utf-8"))
    assert calls and data["note"].startswith("No actionable finding.") and isinstance(data["elapsed_seconds"], int)


def test_budget_stopped_run_is_evaluated_with_the_publish_reserve_left(monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_JOB_DEADLINE", str(int(selfeval.time.time()) + 10 * 60))
    timeouts = []
    deliver(monkeypatch, tmp_path, {"status": "out_of_time"},
            evaluation=lambda spec, prompt, timeout: timeouts.append(timeout)
            or selfeval.Evaluation(no_actionable_finding=True, findings=[]))
    assert timeouts and selfeval.MIN_EVAL <= timeouts[0] <= selfeval.TIMEOUT


def test_missing_checkpoint_of_a_failed_run_makes_no_model_call(monkeypatch, tmp_path):
    monkeypatch.setattr(publish, "factory_sha", lambda _tree: SHA)
    monkeypatch.setattr(quota, "read", lambda *a: pytest.fail("unneeded quota reading"))
    monkeypatch.setattr(selfeval, "_evaluate", lambda *a: pytest.fail("unneeded evaluator call"))

    def missing():
        raise ValueError("no usable checkpoint")

    out = tmp_path / "retro"
    assert selfeval.deliver(missing, out, tree=TREE, outcome="failed") == 0
    data = json.loads((out / "retro.json").read_text(encoding="utf-8"))
    assert data["note"] == "No run checkpoint was available." and data["outcome"] == "failed"


def test_transcript_tail_keeps_a_single_long_line(tmp_path):
    group = tmp_path / "attempt-1"
    group.mkdir()
    (group / f"{'a' * 8}-{'b' * 4}-{'c' * 4}-{'d' * 4}-{'e' * 12}.jsonl").write_text(
        "head\n" + "x" * 20_000 + "\n", encoding="utf-8")
    (excerpt,) = selfeval._excerpts(tmp_path, [])
    assert excerpt.startswith("attempt-1\n") and "x" * 3000 in excerpt


def test_bad_evidence_pointer_gets_a_note(monkeypatch, tmp_path):
    finding = selfeval.Finding(**{**PRIVATE, "evidence_pointer": "transcript:99"})
    out, path = deliver(monkeypatch, tmp_path, {"status": "escalated"},
                        evaluation=lambda *args: selfeval.Evaluation(no_actionable_finding=False, findings=[finding]))
    assert "unknown rule or evidence pointer" in (out / "retro.md").read_text(encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8"))["findings"] == []


def test_retro_cli_never_fails_on_a_missing_or_unwritable_checkpoint(monkeypatch, tmp_path):
    missing = tmp_path / "missing.sqlite"
    out = tmp_path / "retro"
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(missing), "retro", "--thread", "missing", "--out", str(out)])
    assert run.main() == 0 and not missing.exists()
    assert "No run checkpoint" in (out / "retro.md").read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [*sys.argv[:-1], str(out / "retro.md")])
    assert run.main() == 0


def test_retro_cli_skips_a_cancelled_factory_step(monkeypatch, tmp_path):
    out = tmp_path / "retro"
    monkeypatch.setattr(selfeval, "deliver", lambda *a, **kw: pytest.fail("evaluated a cancelled run"))
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "f.sqlite"), "retro", "--thread", "compute",
                                      "--factory-outcome", "cancelled", "--out", str(out)])
    assert run.main() == 0 and not out.exists()


@pytest.mark.parametrize("rc, out, expected", [
    (124, "", "timed out"),
    (1, "Not logged in", "login failed"),
    (1, "usage limit reached", "usage limit"),
    (0, "{}", "no valid result"),
])
def test_cli_errors_become_notes(monkeypatch, rc, out, expected):
    monkeypatch.setattr(selfeval, "run", lambda *a, **kw: (rc, out, ""))
    with pytest.raises(selfeval.RetroError, match=expected):
        selfeval._evaluate("claude:opus:high", "evidence", 10)


def test_pr_notification_rebuilds_the_link_from_validated_stats(monkeypatch, tmp_path):
    (tmp_path / "publish-intent.json").touch()
    path = tmp_path / selfeval.STATS_FILE
    path.write_text(json.dumps(STATS), encoding="utf-8")
    monkeypatch.setattr(publish, "factory_sha", lambda tree: SHA)
    calls = []
    monkeypatch.setattr(hub, "run", lambda cmd, **kw: calls.append(cmd) or (0, "", ""))
    hub.notify("owner/repo", "escalated", "https://github.com/owner/repo/pull/1", retro_root=tmp_path, factory_tree=TREE)
    assert "findings=review" in calls[-1][-2] and "owner/repo" not in calls[-1][-2]
    path.write_text(json.dumps({**STATS, "findings": [PRIVATE]}), encoding="utf-8")
    hub.notify("owner/repo", "escalated", "https://github.com/owner/repo/pull/1", retro_root=tmp_path, factory_tree=TREE)
    assert calls[-1][-2].endswith(f"({selfeval.REPORT_FORM}).")
    monkeypatch.setattr(selfeval, "comment_url", lambda *a: 1 / 0)
    hub.notify("owner/repo", "escalated", "https://github.com/owner/repo/pull/1", retro_root=tmp_path, factory_tree=TREE)
    assert calls[-1][-2].endswith(f"({selfeval.REPORT_FORM}).")
    monkeypatch.setenv(selfeval.SETTING, "off")
    hub.notify("owner/repo", "escalated", "https://github.com/owner/repo/pull/1", retro_root=tmp_path, factory_tree=TREE)
    assert "Report a factory run" not in calls[-1][-2]


def test_provenance_round_trips_and_resume_replaces_it_without_cutting_pause(monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)
    monkeypatch.setattr(publish, "factory_sha", lambda: SHA)
    monkeypatch.setattr(publish, "rev", lambda repo, ref: "b" * 40)
    run_id = "1" * 32
    i = publish.Intent(kind="pr", worktree="unused", done="", body="x" * 70_000, base="main", sha="c" * 40,
                       branch="compat/263.1", attempts=1, op=run_id)
    block = pause.Paused(build="263.1", version="2026.3", channel="release", also_fix=[], attempts=1, role="time",
                         cli="", reason="", resets_at=None, paused_at=1, head=i.sha)
    body = publish._pr_body(i, pause.render(block))
    expected = publish.Provenance("b" * 40, "c" * 40, SHA, run_id, 1, "compat", "263.1")
    assert publish.parse_provenance(body) == expected and pause.parse(body) == block
    i.kind, i.body, i.sha, i.op, i.attempts = "resumed", body, "d" * 40, "2" * 32, 2
    block.head, block.attempts = i.sha, i.attempts
    updated = publish._pr_body(i, pause.render(block))
    assert len(updated) <= pause.MAX_BODY
    assert publish.parse_provenance(updated) == publish.Provenance("b" * 40, i.sha, SHA, i.op, 2, "compat", "263.1")
    assert pause.parse(updated) == block


def test_provenance_records_the_publishing_run(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2; rm")
    monkeypatch.setattr(publish, "factory_sha", lambda: SHA)
    monkeypatch.setattr(publish, "rev", lambda repo, ref: "b" * 40)
    i = publish.Intent(kind="pr", worktree="unused", done="", body="", base="main", sha="c" * 40,
                       branch="compat/263.1", attempts=1, op="1" * 32)
    marker = publish.parse_provenance(publish._pr_body(i, None))
    assert marker.github_run_id == "123456" and marker.github_run_attempt == ""


def test_provenance_omission_is_logged(monkeypatch, capsys):
    # Only the base can't be resolved: the factory commit is this checkout's own.
    monkeypatch.setattr(publish, "rev", lambda repo, ref: "")
    i = publish.Intent(kind="pr", worktree="unused", done="", body="body", base="main", sha="c" * 40,
                       branch="compat/263.1", attempts=1, op="1" * 32)
    assert publish.PROVENANCE not in publish._pr_body(i, None)
    assert "Provenance marker omitted: invalid factory provenance: base_sha" in capsys.readouterr().out
