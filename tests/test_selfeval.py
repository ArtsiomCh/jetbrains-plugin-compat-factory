import json
import re
import sys
from pathlib import Path
from typing import get_args
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.sqlite import SqliteSaver

import run
from factory import hub, pause, publish, quota, selfeval
from factory.repo_ops import sh

TREE = Path(__file__).resolve().parents[1]
SHA = "a" * 40
PUBLIC = {"stage": "review", "kind": "routing", "rule_pointer": "docs/design.md#review", "confidence": "high",
          "observed": "", "cause": "", "proposal": ""}
PRIVATE = {**PUBLIC, "evidence_pointer": "history:1", "counterfactual": "<private note>"}
STATS = {"factory_sha": SHA, "mode": "compat", "outcome": "escalated", "attempts": 2, "review_rounds": 1,
         "stop": "unknown", "timeline": [], "findings": [PUBLIC]}
TEXT = ("The reviewer kept asking for changes to a cosmetic colour difference that needs customised settings, so the "
        "change grew from +43/-38 to +167/-50 lines.")
CAUSE = "The review rules don't separate such comments from problems that users see."
PROPOSAL = "Let the reviewer list them without blocking (i.e. as notes), and check that the next run stays smaller."
FIELDS = {"observed": TEXT, "cause": CAUSE, "proposal": PROPOSAL}


def event(kind="attempt", **change):
    quota_used = {"5h": 19, "7d": 13}
    return {"attempt": {"event": "attempt", "attempt": 1, "coder": "claude:opus:high", "result": "committed",
                        "stopped": "", "lines": [43, 38], "branch_lines": [43, 38], "quota": quota_used},
            "verify": {"event": "verify", "attempt": 1, "blocking": 0},
            "review": {"event": "review", "attempt": 1, "reviewer": "codex:gpt-6.2-sol:high",
                       "verdict": "request_changes", "concerns": 2, "quota": quota_used}}[kind] | change


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1]


@pytest.fixture
def plugin(tmp_path):
    """A checkout of someone/cool-plugin whose branch edits one class, with the refs publish.checked leaves."""
    wt = tmp_path / "plugin"
    source = wt / "src" / "com" / "acme" / "jdcr" / "JdcrAnnotator.java"
    source.parent.mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "main", str(wt))
    source.write_text("package com.acme.jdcr;\n\nclass JdcrAnnotator {\n  int a;\n}\nclass OldHelperType {}\n")
    (wt / "Plain.java").write_text("class Balera {}\n")
    (wt / "Untouched.java").write_text("class UntouchedType {}\n")
    (wt / ".gitattributes").write_text("*.java -diff\n")  # must not hide the names
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "base")
    git(wt, "remote", "add", "origin", "https://github.com/someone/cool-plugin.git")
    git(wt, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(wt, "update-ref", publish.BASE_REF, "HEAD")
    source.write_text("package com.acme.jdcr;\n\nclass JdcrAnnotator {\n  int b;\n}\n// the class is here\n")
    (wt / "src" / "Comment.java").write_text("class Comment {}\n")
    (wt / "src" / "Example.kt").write_text(
        "enum class Xylophonic {}\nenum struct Kestral {}\nclass `Quokka? Moon!` {}\nclass `++` {}\n"
        'private class lowerbeacon {}\nclass ColorSettingsPage { class Innersignal {} }\n'
        '/*\nclass irrelevantword\n*/\n@Suppress("example") class Annotatedbeacon {}\n', encoding="utf-8")
    for path in ("src/main/resources/META-INF/plugin.xml", ".github/workflows/build.yml"):
        file = wt / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    git(wt, "add", "-A")
    git(wt, "update-index", "--chmod=+x", "Plain.java")
    git(wt, "commit", "-q", "-m", "fix")
    git(wt, "update-ref", publish.RESULT_REF, "HEAD")
    return wt


def guard(wt, secrets=()):
    return selfeval._guard(TREE, "someone/cool-plugin", wt, publish.BASE_REF, publish.RESULT_REF, list(secrets))


def link(data, sha=SHA, checks=selfeval.Guard()):
    return selfeval.report_link(data, TREE, sha, checks)[0]


def details(url, box="observed"):
    return parse_qs(urlsplit(url).query).get(box, [""])[0]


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
    {"review": {"reviews": [], "concerns": []},
     "history": ["Review round at attempt 1: 0 concerns from 2 reviewer(s)",
                 "Review of attempt 1 by codex:sol:high (required): approve (0 concerns)",
                 "Review of attempt 1 by claude:opus:medium (second): approve (0 concerns)"]},
    # Restored on a resume from the paused run's block: not this run's friction.
    {"review": {"reviews": [], "concerns": [{"n": 1, "reviewer": "r", "kind": "tests", "text": "earlier"}]},
     "answers": {"1": {"status": "fixed", "text": "t"}},
     "history": ["Resuming paused PR https://github.com/o/r/pull/1 (the job ran out of time; 1 attempt(s) used)"]},
    # A second reviewer skipped over its quota is the design working, not friction.
    {"history": ["Second reviewer claude:opus:medium skipped: 5h 60% used, over 50%",
                 "Review of attempt 1 by codex:sol:high (required): approve (0 concerns)"]},
])
def test_clean_review_and_restored_concerns_are_no_friction(state):
    assert not selfeval.has_friction(state, "pr_opened", 1)


HELD = {"review": {"concerns": [{"n": 1, "reviewer": "r", "kind": "correctness", "text": "c"}]},
        "answers": {"1": {"status": "declined", "text": "why"}}}


def test_a_held_draft_is_friction():
    assert selfeval.has_friction(HELD, "held_as_draft", 1)


@pytest.mark.parametrize("line", [
    "Second reviewer claude:opus:medium skipped: it failed (exit 1)",
    "Review of attempt 2 by codex:sol:high (second): request_changes (1 concerns)",
])
def test_a_failed_second_reviewer_or_its_concerns_are_friction(line):
    assert selfeval.has_friction({"history": [line]}, "pr_opened", 1)


def test_review_rounds_count_rounds_not_reviewers():
    history = ["Review round at attempt 1: 2 concerns from 2 reviewer(s)",
               "Review of attempt 1 by codex:sol:high (required): request_changes (1 concerns)",
               "Review of attempt 1 by claude:opus:medium (second): request_changes (1 concerns)"]
    assert selfeval._review_rounds(history) == 1 and len(selfeval._reviews_run(history)) == 2


def test_reviews_from_before_the_round_line_count_as_rounds():
    history = ["Review of attempt 1: request_changes (2 concerns)", "Review of attempt 2: approve (0 concerns)"]
    assert selfeval._review_rounds(history) == 2


def test_review_rounds_counts_mixed_legacy_and_round_history():
    history = [
        "Review of attempt 1 by codex:sol:high: approve (0 concerns)",
        "Maintainer: retry_review",
        "Review round at attempt 1: 1 concerns from 2 reviewer(s)",
        "Review of attempt 1 by codex:sol:high (required): request_changes (1 concerns)\n- [other] A.kt:1 x",
        "Review of attempt 1 by claude:opus:medium (second): approve (0 concerns)",
    ]
    assert selfeval._review_rounds(history) == 2 and len(selfeval._reviews_run(history)) == 3


def test_the_answers_share_the_concern_cap():
    answers = {str(n): {"status": "declined", "text": "d" * 2000} for n in range(1, 49)}
    resumed = selfeval._reviews({"answers": answers}, [])  # no review of this run's own
    assert all(len(a) == len("declined: ") + 500 for a in resumed[0]["answers"].values())
    both = selfeval._reviews({"timeline": [event("review", attempt=1, concerns=["c" * 2000] * 48)],
                              "answers": answers}, [])
    assert [len(c) for c in both[0]["concerns"]] == [250] * 48


def window(used: float) -> quota.Quota:
    return quota.Quota(used, False, windows=(("5h", quota._Window(used, None, False)),))


def test_url_only_carries_form_fields():
    query = parse_qs(urlsplit(link({**STATS, "target_build": "263.8311.190"})).query)
    assert query == {"template": ["run-report.yml"], "title": ["[run report] compat · Routing problem in review (#review)"],
                     "factory_sha": [SHA], "mode": ["compat"], "outcome": ["escalated"], "attempts": ["2"],
                     "review_rounds": ["1"], "builds": ["target 263.8311.190"],
                     "findings": ["review | routing | docs/design.md#review | high"]}
    form = yaml.safe_load((TREE / ".github/ISSUE_TEMPLATE/run-report.yml").read_text(encoding="utf-8"))
    fields = {item.get("id"): item for item in form["body"]}
    assert set(query) - {"template", "title"} <= fields.keys()
    assert {"observed", "cause", "proposal", "builds"} <= fields.keys() and not {"details", "hub_run"} & fields.keys()
    assert form["title"] == "[run report] " and query["title"][0].startswith(form["title"])
    assert form["labels"] == ["run-report"] and fields["privacy"]["attributes"]["options"][0]["required"]


@pytest.mark.parametrize("data, title", [
    ({**STATS, "findings": [{**PUBLIC, "stage": "fix", "kind": "wrong_instruction",
                             "rule_pointer": "factory/prompts/coder_rules.md"}, PUBLIC]},
     "[run report] compat · Wrong instruction in fix attempts (coder_rules.md)"),
    ({**STATS, "mode": "cleanup", "findings": []}, "[run report] cleanup · Escalated to the maintainer"),
    ({**STATS, "outcome": "pr_opened", "findings": []}, "[run report] compat · PR opened"),
])
def test_title_is_built_from_checked_values_only(data, title):
    assert parse_qs(urlsplit(link(data)).query)["title"] == [title]


def test_title_takes_no_model_text_and_stays_short():
    finding = selfeval.PublicFinding(**{**PUBLIC, **FIELDS, "rule_pointer": "docs/design.md#" + "a-" * 60})
    title = selfeval._title({"mode": "compat", "outcome": "escalated"}, [finding])
    assert len(title) <= selfeval.MAX_TITLE and "reviewer" not in title and title.endswith(f"(#{'a-' * 20})")
    assert selfeval._title({"mode": "x", "outcome": "made_up"}, []) == "[run report] run · Factory run"
    assert selfeval._rule("docs/design.md#Bad Slug") == "rule"


def test_a_long_rule_name_never_costs_the_titles_closing_paren():
    def members(model, field):
        return get_args(model.model_fields[field].annotation)

    stages, kinds = members(selfeval.PublicFinding, "stage"), members(selfeval.PublicFinding, "kind")
    assert set(stages) <= selfeval._STAGE_TEXT.keys() and set(kinds) <= selfeval._KIND_TEXT.keys()
    assert set(get_args(selfeval.Outcome)) <= selfeval._OUTCOME_TEXT.keys()
    pointers = ["docs/design.md#targets-every-new-build-recorded-per-build", "docs/design.md#" + "a-" * 60,
                "factory/prompts/" + "a" * 100 + ".md"]
    for stage in stages:
        for kind in kinds:
            for pointer in pointers:
                finding = selfeval.PublicFinding(**{**PUBLIC, "stage": stage, "kind": kind, "rule_pointer": pointer})
                title = selfeval._title({"mode": "cleanup"}, [finding])
                assert len(title) <= selfeval.MAX_TITLE and title.endswith(")")
                assert title.count("(") == title.count(")") == 1


def test_only_the_title_is_left_when_nothing_else_fits(monkeypatch):
    title_only = f"{selfeval.REPORT_FORM}&title=%5Brun+report%5D+compat+%C2%B7+Routing+problem+in+review+%28%23review%29"
    monkeypatch.setattr(selfeval, "MAX_URL", len(title_only))
    assert selfeval.report_link({**STATS, "timeline": [event()]}, TREE, SHA, selfeval.Guard())[0] == title_only
    monkeypatch.setattr(selfeval, "MAX_URL", len(title_only) - 1)
    assert link(STATS) == selfeval.REPORT_FORM


@pytest.mark.parametrize("change", [
    {"factory_sha": "b" * 40}, {"mode": "other"}, {"outcome": "pr_opened\n"}, {"attempts": True},
    {"review_rounds": "1"}, {"findings": [PRIVATE]}, {"findings": [{**PUBLIC, "confidence": "certain"}]},
    {"findings": [{**PUBLIC, "rule_pointer": "docs/design.md#missing"}]},
    {"findings": [{**PUBLIC, "rule_pointer": "factory/prompts/private.md"}]},
    {"findings": [{**PUBLIC, "rule_pointer": "../design.md#review"}]},
    {"stop": "because"}, {"timeline": [event(quota={"x": 1})]},
    {"timeline": [event(note="free text")]}, {"timeline": [event("review", concerns=["text"])]},
    {"timeline": [event("verify")] * (selfeval.MAX_EVENTS + 1)},
])
def test_url_falls_back_for_untrusted_values(change):
    assert link({**STATS, **change}) == selfeval.REPORT_FORM


def test_url_drops_findings_to_fit_then_opens_the_blank_form(monkeypatch):
    one = link(STATS)
    monkeypatch.setattr(selfeval, "MAX_URL", len(one))
    assert link({**STATS, "findings": [PUBLIC, PUBLIC]}) == one
    monkeypatch.setattr(selfeval, "MAX_URL", len(selfeval.REPORT_FORM))
    assert link(STATS) == selfeval.REPORT_FORM


def test_link_drops_whole_findings_from_the_last_then_the_timeline_then_rows(monkeypatch, plugin):
    data = {**STATS, "timeline": [event()],
            "findings": [{**PUBLIC, **{key: f"{text} {n}" for key, text in FIELDS.items()}} for n in "ABC"]}
    seen = []
    while (url := link(data, checks=guard(plugin))) != selfeval.REPORT_FORM:
        assert len(url) <= selfeval.MAX_URL
        query = parse_qs(urlsplit(url).query)
        shown = ["".join(n for n in "ABC" if f"{text} {n}" in details(url, key)) for key, text in FIELDS.items()]
        assert len(set(shown)) == 1, shown  # Finding N is in all three boxes or none
        for i, n in enumerate(shown[0], 1):
            assert f"Finding {i} (review, routing, #review): {TEXT} {n}" in details(url)
        seen.append((shown[0], "Attempt 1" in details(url), len(query.get("findings", [""])[0].splitlines()),
                     "factory_sha" in query))
        assert "title" in query
        monkeypatch.setattr(selfeval, "MAX_URL", len(url) - 1)
    assert seen == [("ABC", True, 3, True), ("AB", True, 3, True), ("A", True, 3, True), ("A", False, 3, True),
                    ("", False, 3, True), ("", False, 2, True), ("", False, 1, True), ("", False, 0, True),
                    ("", False, 0, False)]


def test_link_counts_the_encoded_length_of_non_ascii_text(monkeypatch, plugin):
    text = "\u2019\u2014 " * 80  # 3 characters, 19 once URL-encoded
    data = {**STATS, "findings": [{**PUBLIC, **dict.fromkeys(selfeval.PUBLIC_FIELDS, text)}] * selfeval.MAX_FINDINGS}
    url, query = selfeval.report_link(data, TREE, SHA, guard(plugin))
    assert len(url) <= selfeval.MAX_URL and len(urlsplit(url).query) > 3000
    assert {details(url, key).count("Finding ") for key in selfeval.PUBLIC_FIELDS} == {query["observed"].count("Finding ")}


@pytest.mark.parametrize("data", [
    {"no_actionable_finding": True, "findings": [PRIVATE]},
    {"no_actionable_finding": False, "findings": []},
    {"no_actionable_finding": False, "findings": [{**PRIVATE, "kind": "arbitrary"}]},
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

    state = {"status": "paused", "agent_unavailable": "usage limit", "attempts": 5, "initial_attempts": 4,
             "target_build": "263.8311.190",
             "history": ["Review round at attempt 5: 1 concerns from 1 reviewer(s)",
                         "Review of attempt 5 by claude:opus:high (required): request_changes (1 concerns)\n"
                         "private plugin"]}
    out, stats_path = deliver(monkeypatch, tmp_path, state, evaluation=evaluate)
    stats = json.loads(stats_path.read_text(encoding="utf-8"))
    assert stats == {**STATS, "outcome": "paused", "attempts": 1, "stop": "coder_limit",
                     "target_build": "263.8311.190"}
    assert "builds=target+263.8311.190" in (out / "retro.md").read_text(encoding="utf-8")
    assert json.loads((out / "retro.json").read_text(encoding="utf-8"))["evaluation"]["findings"] == [PRIVATE]
    md = (out / "retro.md").read_text(encoding="utf-8")
    assert "Partial run." in md and "Same vendor as the coder." in md and "&lt;private note&gt;" in md
    assert "private+note" not in link(stats)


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


@pytest.mark.parametrize("bad_pointer", [
    {"evidence_pointer": "secret"}, {"evidence_pointer": "history:99"}, {"evidence_pointer": None},
    {"rule_pointer": "secret"}, {"rule_pointer": "docs/design.md#absent"}, {"rule_pointer": ["invalid"]},
])
def test_bad_pointer_drops_only_its_finding(monkeypatch, tmp_path, bad_pointer):
    result = selfeval.Evaluation.model_validate({"no_actionable_finding": False,
                                               "findings": [{**PRIVATE, **bad_pointer}, PRIVATE]})
    out, path = deliver(monkeypatch, tmp_path, {"status": "escalated", "history": ["one"]},
                        evaluation=lambda *args: result)
    retro = json.loads((out / "retro.json").read_text(encoding="utf-8"))
    assert retro["evaluation"] == {"no_actionable_finding": False, "findings": [PRIVATE]}
    assert "Omitted 1 finding" in retro["note"]
    assert json.loads(path.read_text(encoding="utf-8"))["findings"] == [PUBLIC]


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
    assert "nothing is published until you submit" in calls[-1][-2]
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


def test_provenance_reads_an_older_marker_and_round_trips_review_rounds_and_stop():
    old = {"base_sha": "b" * 40, "head_sha": "c" * 40, "factory_sha": SHA, "run_id": "1" * 32, "attempts": 1,
           "mode": "compat", "target_build": "263.1", "github_run_id": "5"}
    parsed = publish.parse_provenance(f"body\n\n<!-- {publish.PROVENANCE} {json.dumps(old)} -->")
    assert (parsed.review_rounds, parsed.stop) == (None, "")
    assert "review_rounds" not in parsed.render() and "stop" not in parsed.render()
    new = publish.Provenance(**old, review_rounds=0, stop="finished")
    assert publish.parse_provenance(new.render()) == new and '"review_rounds":0' in new.render()
    for bad in ({"review_rounds": -1}, {"review_rounds": True}, {"review_rounds": "2"}, {"stop": "x y"},
                {"stop": "a" * 33}, {"stop": "because"}):
        with pytest.raises(ValueError, match="invalid factory provenance"):
            publish.Provenance(**old, **bad)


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


def test_text_check_passes_an_honest_text(plugin):
    checks = guard(plugin)
    assert checks.problem(TEXT) == ""
    # "comment" is a changed file's name here, and an ordinary word; the setting is a term of design.md.
    assert checks.problem("A comment on attempt(s) 2 and 3 came from `FACTORY_REVIEWER` and/or the coder.") == ""
    for phrase in ("CI/CD", "I/O", "and/or", "Claude/Codex", "5h/7d", "main/master", "+43/-38 -> +167/-50",
                   "263.x", "2026.3", "e.g.", "i.e.", "resources", "GitHub", "annotator", "settings",
                   "color settings page", "The class is here.", "irrelevantword"):
        assert checks.problem(phrase) == "", phrase
    design = (TREE / "docs" / "design.md").read_text(encoding="utf-8")
    for term in re.findall(r"`[^`\n]+`", design):
        assert checks.problem(term) == "", term


@pytest.mark.parametrize("text, reason", [
    ("x" * 801, "over 800 characters"), ("x " * 320 + "coolplugin", "names the plugin"),
    ("two\nlines", "plain text"), ("zero\u200bwidth", "plain text"), ("\u0421yrillic", "plain text"), ("\x1b[31m", "plain text"),
    ("the value hunter2hunter2hunter2 leaked", "secret"), ("token ghp_0123456789abcdefghijABCDEFGHIJ", "secret"),
    ("the known pass-phrase-of-the-run", "secret"),
    ("ask me@example.com", "mention"), ("ping @someone-else", "mention"),
    ("see https://example.com", "link"), ("see www.example", "link"),
    ("```code```", "code"), ("calls `getUserData` twice", "code"), ("it calls foo(1)", "code"), ("a <b>tag</b>", "code"),
    ("[text](link)", "code"), ("an unpaired ` mark", "code"), ("see #12", "code"),
    ("*odd*", "code"), ("_odd_ ", "code"), ("[a](b)", "code"),
    ("in src/main", "path"), ("in /opt/tool", "path"), ("in some\\folder", "path"), ("edited Main.java", "path"),
    ("at example.com", "path"), ("in a/b/c", "path"),
    ("x.io", "path"), ("www.x.org", "link"), ("evil.example", "path"), ("evil-263.x", "path"),
    ("by Someone", "names the plugin"), ("the cool plugin failed", "names the plugin"), ("COOL-PLUGIN", "names the plugin"),
    ("the jdcrannotator class", "names the plugin"), ("the JDCR package", "names the plugin"),
    ("the acme code", "names the plugin"), ("the OldHelperType", "names the plugin"),
    ("Xylophonic", "names the plugin"), ("Kestral", "names the plugin"), ("Quokka? Moon!", "names the plugin"),
    ("++", "names the plugin"),
    ("lowerbeacon", "names the plugin"), ("Balera", "names the plugin"), ("BALERAs", "names the plugin"),
    ("Innersignal", "names the plugin"), ("Annotatedbeacon", "names the plugin"),
    ("Jdcr Annotator", "names the plugin"), ("JdcrAnnotators", "names the plugin"),
    ("JdcrAnnotator_impl", "names the plugin"), ("ColorSettingsPage", "names the plugin"),
    ("COOL__\u2013 \u2014PLUGIN", "names the plugin"), ("coolplugin", "names the plugin"),
])
def test_text_check_rejects(plugin, text, reason):
    assert reason in guard(plugin, ["pass-phrase-of-the-run"]).problem(text)


@pytest.mark.parametrize("length", [611, 755, 800])
def test_text_check_passes_an_overshoot_of_the_prompts_target(plugin, length):
    assert guard(plugin).problem(("word " * 160)[:length]) == ""


def test_stats_file_drops_whole_findings_from_the_last_to_stay_readable(monkeypatch, tmp_path, plugin):
    text = "\u2019" * selfeval.MAX_PUBLIC_FIELD
    findings = [selfeval.Finding(**{**PRIVATE, **dict.fromkeys(selfeval.PUBLIC_FIELDS, text)})] * selfeval.MAX_FINDINGS
    state = {"status": "escalated", "worktree": str(plugin), "history": ["x"],
             "timeline": [event()] * selfeval.MAX_EVENTS}
    _, path = deliver(monkeypatch, tmp_path, state, evaluation=lambda *a: selfeval.Evaluation(
        no_actionable_finding=False, findings=findings))
    saved = json.loads(path.read_text(encoding="utf-8"))["findings"]
    units = [tuple(f[key] for key in selfeval.PUBLIC_FIELDS) for f in saved]
    kept = units.count((text,) * 3)
    assert len(path.read_bytes()) <= selfeval.MAX_STATS_BYTES
    assert 0 < kept < len(findings) and units == [(text,) * 3] * kept + [("",) * 3] * (len(findings) - kept)


def test_evaluator_prompt_asks_for_the_target_length(monkeypatch, tmp_path):
    prompts = []
    deliver(monkeypatch, tmp_path, {"status": "escalated", "history": ["x"]},
            evaluation=lambda spec, prompt, timeout: prompts.append(prompt)
            or selfeval.Evaluation(no_actionable_finding=True, findings=[]))
    prompt = " ".join(prompts[0].split())
    assert "at most 300 characters" in prompt and "500 characters" not in prompt
    assert all(f"- {key}:" in prompt for key in selfeval.PUBLIC_FIELDS) and "public_text" not in prompt


@pytest.mark.parametrize("bad", ["observed", "cause", "proposal"])
def test_each_public_field_is_checked_on_its_own(plugin, bad):
    finding = selfeval.PublicFinding(**{**PUBLIC, **FIELDS, bad: "The JdcrAnnotator grew."})
    checked, reasons = selfeval.check_finding(finding, guard(plugin))
    assert reasons == {bad: "it names the plugin or something in it"}
    assert checked.model_dump() == {**PUBLIC, **FIELDS, bad: ""}


def test_fields_are_checked_together_for_a_split_name_or_their_length(plugin):
    # The repository is cool-plugin.
    split = selfeval.PublicFinding(**{**PUBLIC, **FIELDS, "observed": "The run was slow for the cool",
                                      "cause": "Plugin rules weren't clear."})
    checks = guard(plugin)
    assert checks.problem(split.observed) == checks.problem(split.cause) == ""
    checked, reasons = selfeval.check_finding(split, checks)
    assert set(reasons) == set(selfeval.PUBLIC_FIELDS) and not any(getattr(checked, k) for k in selfeval.PUBLIC_FIELDS)
    assert reasons["proposal"] == "together with the other fields, it names the plugin or something in it"
    long = selfeval.PublicFinding(**{**PUBLIC, **dict.fromkeys(selfeval.PUBLIC_FIELDS, "word " * 99 + "end.")})
    assert selfeval.check_finding(long, checks) == (long, {})  # 1500 together: only each field has a limit
    over = selfeval.PublicFinding(**{**PUBLIC, **FIELDS, "cause": "x" * (selfeval.MAX_PUBLIC_FIELD + 1)})
    assert selfeval.check_finding(over, checks)[1] == {"cause": "it is over 500 characters"}
    assert checks.problem("word " * 159 + "end.") == ""  # pr_eval's explanation keeps its 800


def test_a_secret_split_inside_a_word_across_fields_is_caught(plugin):
    split = selfeval.PublicFinding(**{**PUBLIC, **FIELDS, "observed": "The log showed pass-phrase",
                                      "cause": "-of-the-run in the output."})
    checks = guard(plugin, ["pass-phrase-of-the-run"])
    assert checks.problem(split.observed) == checks.problem(split.cause) == ""
    checked, reasons = selfeval.check_finding(split, checks)
    assert reasons == dict.fromkeys(selfeval.PUBLIC_FIELDS, "together with the other fields, it may hold a secret")
    assert not any(getattr(checked, k) for k in selfeval.PUBLIC_FIELDS)
    unknown = selfeval.PublicFinding(**{**PUBLIC, **FIELDS, "observed": "The log showed abcdefghij12345",
                                        "cause": "klmnopqrst67890 in the output."})
    plain = guard(plugin)
    assert plain.problem(unknown.observed) == plain.problem(unknown.cause) == ""
    checked2, reasons2 = selfeval.check_finding(unknown, plain)
    assert reasons2 == dict.fromkeys(selfeval.PUBLIC_FIELDS, "together with the other fields, it may hold a secret")
    assert not any(getattr(checked2, k) for k in selfeval.PUBLIC_FIELDS)


def test_text_check_fails_closed_without_the_plugins_names(tmp_path, plugin):
    git(plugin, "update-ref", "-d", publish.BASE_REF)
    for checks in (selfeval.Guard(), guard(None), guard(plugin), guard(tmp_path)):
        assert "couldn't be listed" in checks.problem(TEXT)


@pytest.mark.parametrize("cap", ["MAX_NAMES_DIFF", "MAX_NAMES"])
def test_name_caps_fail_closed(monkeypatch, plugin, cap):
    monkeypatch.setattr(selfeval, cap, 100 if cap == "MAX_NAMES_DIFF" else 2)
    assert "couldn't be listed" in guard(plugin).problem(TEXT)


def test_blank_lines_in_changed_blob_take_linear_time(monkeypatch, tmp_path):
    def output(_checkout, args, _limit, _timeout, _env):
        return {"merge-base": b"a" * 40 + b"\n", "diff": b"A\0Example.kt\0",
                "cat-file": b"\n" * 200_000 + b"package quietbeacon\n"}[args[0]]

    monkeypatch.setattr(selfeval, "_git_output", output)
    start = selfeval.time.monotonic()
    assert "quietbeacon" in selfeval._changed_names(tmp_path, "base", "head")
    assert selfeval.time.monotonic() - start < 5


def test_timeline_is_typed_and_hides_a_custom_command():
    state = {"timeline": [event("verify", attempt=0, blocking=1), event(coder="run-my-agent --key abc"),
                          event("review", concerns=["private one", "private two"]),
                          event("review", reviewer="claude:opus:medium", role="second", verdict="skipped", concerns=[],
                                quota={"5h": 60}),
                          {"event": "answer", "attempt": 2, "fixed": 1, "declined": 1, "unanswered": 0},
                          {"event": "other"}, None,
                          event(attempt=2, result="unfinished", stopped="usage_limit", lines=[0, 0])]}
    events = selfeval._timeline(state)
    assert [e.event for e in events] == ["verify", "attempt", "review", "review", "answer", "attempt"]
    text = "\n".join(selfeval._sentences(events, "coder_limit"))
    assert text == """The check before any new attempt found 1 blocking problem.
Attempt 1 (custom; quota used before it: 5h 19%, 7d 13%) committed +43/-38 lines and the whole branch changed +43/-38.
The required reviewer (codex:gpt-6.2-sol:high; quota used before it: 5h 19%, 7d 13%) of attempt 1 requested changes with 2 concerns.
The second reviewer (claude:opus:medium; quota used before it: 5h 60%) was skipped in the review of attempt 1.
Attempt 2 answered the review: 1 fixed, 1 declined, 0 unanswered.
Attempt 2 (claude:opus:high; quota used before it: 5h 19%, 7d 13%) hit a usage limit, and its edits were discarded.
The run stopped because the coder was at its usage limit."""


@pytest.mark.parametrize("spec, expected", [
    ("claude:claude-sonnet-4-5-20260101:high", "claude:claude-sonnet-4-5-20260101:high"),
    ("codex:gpt-6.2-mini:low", "codex:gpt-6.2-mini:low"), ("codex:gpt-6.2:medium", "codex:gpt-6.2:medium"),
    ("claude:JdcrAnnotator:high", "claude"), ("claude:opus:anything", "claude"),
    ("codex:gpt-6.2-evil.example:high", "codex"), ("codex:gpt-6.2:secret", "codex"),
    ("codex:gpt-6.2-unknown:high", "codex"), ("command with a secret", "custom"),
])
def test_model_specs_are_sanitised_in_compute_and_publish(spec, expected):
    assert selfeval._timeline({"timeline": [event(coder=spec)]})[0].coder == expected
    text = details(link({**STATS, "timeline": [event(coder=spec), event("review", reviewer=spec)]}))
    assert text.count(f"({expected}; quota") == 2


@pytest.mark.parametrize("state, outcome, stop", [
    ({}, "pr_opened", "finished"), ({}, "failed", "error"), ({}, "goal_not_met", "no_progress"),
    ({"attempts": 5, "agent_unavailable": "usage limit"}, "escalated", "coder_limit"),
    ({"attempts": 5}, "escalated", "attempts_used"),
    (HELD, "held_as_draft", "held_concerns"),
    ({"review_unavailable": "x"}, "escalated", "reviewer_failed"),
    ({"review_unavailable": "x", "reviewer_limit": {"cli": "codex"}}, "paused", "reviewer_limit"),
    ({"out_of_time": True}, "paused", "job_time"),
    ({"problems": [{"kind": "unverified"}]}, "escalated", "target_not_verified"),
])
def test_stop_reason(state, outcome, stop):
    assert selfeval._stop(state, outcome) == stop
    assert selfeval.ReportStats(**{**STATS, "stop": stop}).stop == stop


def test_checkpoint_without_a_timeline_still_evaluates_and_continues(tmp_path, monkeypatch):
    with SqliteSaver.from_conn_string(str(tmp_path / "f.sqlite")) as saver:
        graph = run.build_graph().compile(checkpointer=saver)
        config = {"configurable": {"thread_id": "old", "checkpoint_ns": ""}}
        old = empty_checkpoint()
        old["channel_values"] = {"history": ["before"], "attempts": 1}
        old["channel_versions"] = {"history": "1", "attempts": "1"}
        saver.put(config, old, {"source": "loop", "step": 1, "parents": {}}, old["channel_versions"])
        graph.update_state(config, {"timeline": [event()], "history": ["after"]}, as_node="fix")
        values = graph.get_state(config).values
        assert values["history"] == ["before", "after"] and values["timeline"] == [event()]
    prompts = []
    out, path = deliver(monkeypatch, tmp_path, {"status": "escalated", "history": ["before"]},
                        evaluation=lambda spec, prompt, timeout: prompts.append(prompt)
                        or selfeval.Evaluation(no_actionable_finding=True, findings=[]))
    assert "before" in prompts[0] and json.loads(path.read_text(encoding="utf-8"))["timeline"] == []


def test_evaluator_gets_every_reviews_concerns_under_a_cap(monkeypatch, tmp_path):
    concerns = [f"concern {n} " + "x" * 2000 for n in range(6)]
    reviews = [event("review", attempt=n, concerns=concerns) for n in range(1, 9)]
    shared = selfeval._reviews({"timeline": reviews}, [])
    assert len(shared) == 8 and all(len(c) == 500 for r in shared for c in r["concerns"])
    assert [len(c) for c in selfeval._reviews({"timeline": reviews[:1]}, [])[0]["concerns"]] == [1000] * 6
    prompts = []
    deliver(monkeypatch, tmp_path, {"status": "escalated", "timeline": [event(), *reviews]},
            evaluation=lambda spec, prompt, timeout: prompts.append(prompt)
            or selfeval.Evaluation(no_actionable_finding=True, findings=[]))
    assert all(f"concern {n} " in prompts[0] for n in range(6)) and '"review:8"' in prompts[0]
    assert "committed +43/-38 lines" in prompts[0]


def test_private_summary_shows_the_links_text_and_why_one_was_left_out(monkeypatch, tmp_path, plugin):
    findings = [selfeval.Finding(**{**PRIVATE, "counterfactual": "</pre> @all **x**", **FIELDS, **change})
                for change in ({}, {"observed": "The JdcrAnnotator grew."}, {"cause": "y" * 600})]
    state = {"status": "escalated", "worktree": str(plugin), "timeline": [event()], "history": ["x"]}
    out, path = deliver(monkeypatch, tmp_path, state, evaluation=lambda *a: selfeval.Evaluation(
        no_actionable_finding=False, findings=findings))
    md = (out / "retro.md").read_text(encoding="utf-8")
    stats = json.loads(path.read_text(encoding="utf-8"))
    assert [[f[key] for key in selfeval.PUBLIC_FIELDS] for f in stats["findings"]] == [
        [TEXT, CAUSE, PROPOSAL], ["", CAUSE, PROPOSAL], [TEXT, "", PROPOSAL]]
    assert "Its public observed text was left out: it names the plugin" in md
    assert "Its public cause text was left out: it is over 500 characters" in md
    url = md.rsplit("(", 1)[1].split(")")[0]
    assert TEXT in details(url) and selfeval.html.escape(details(url)) in md
    assert details(url, "cause").count(CAUSE) == 2 and details(url, "proposal").count(PROPOSAL) == 3
    assert "JdcrAnnotator" not in md and "&lt;/pre&gt; @all" in md and md.count("</pre>") == 4


def test_publish_rechecks_a_tampered_stats_file(monkeypatch, tmp_path, plugin):
    (tmp_path / "publish-intent.json").touch()
    path = tmp_path / selfeval.STATS_FILE
    monkeypatch.setattr(publish, "factory_sha", lambda tree: SHA)

    def carried(**change):
        path.write_text(json.dumps({**STATS, "timeline": [event()], **change}), encoding="utf-8")
        return details(selfeval.comment_url(tmp_path, TREE, "someone/cool-plugin", plugin))

    finding = lambda text: [{**PUBLIC, **FIELDS}, {**PUBLIC, "observed": text}]
    for bad_text in ("Look at JdcrAnnotator", "Look at @all"):
        text = carried(findings=finding(bad_text))
        assert "Attempt 1" in text and TEXT in text and "Finding 2" not in text
    assert "Attempt 1 (claude;" in carried(timeline=[event(coder="claude:JdcrAnnotator:high")])
    assert carried(findings=finding("x" * selfeval.MAX_STATS_BYTES)) == ""


def test_hub_main_notifies_with_checked_report(monkeypatch, tmp_path, plugin):
    (tmp_path / "publish-intent.json").touch()
    stats = {**STATS, "timeline": [event()], "findings": [{**PUBLIC, **FIELDS}]}
    path = tmp_path / selfeval.STATS_FILE
    path.write_text(json.dumps(stats), encoding="utf-8")
    monkeypatch.setattr(publish, "factory_sha", lambda tree: SHA)
    calls = []
    monkeypatch.setattr(hub, "run", lambda args, **kw: (calls.append(args) or 0, "", ""))
    monkeypatch.setenv("PLUGIN_REPO", "someone/cool-plugin")
    monkeypatch.setenv("STATUS", "escalated")
    monkeypatch.setenv("PR_URL", "https://github.com/someone/cool-plugin/pull/1")
    assert hub.main(["notify", str(tmp_path), str(TREE), str(plugin)]) == 0
    assert TEXT in details(calls[0][-2].split("[Report a factory run](")[1].split(")")[0])

    monkeypatch.setenv("STATUS", "handed_over")
    assert hub.main(["notify"]) == 0
    assert "@someone" in calls[1][-2] and "Report a factory run" not in calls[1][-2]
    path.write_text(json.dumps({**stats, "outcome": "handed_over", "stop": "handed_over"}), encoding="utf-8")
    hand_over = details(selfeval.comment_url(tmp_path, TREE, "someone/cool-plugin", None))
    assert "Attempt 1" in hand_over and "handed its paused pull request over" in hand_over and TEXT not in hand_over


def test_comment_link_leaves_no_markdown_or_mention(plugin):
    tricky = 'He said "stop) now" and it was odd.'
    url = link({**STATS, "findings": [{**PUBLIC, **dict.fromkeys(selfeval.PUBLIC_FIELDS, tricky)}]},
               checks=guard(plugin))
    assert all(tricky in details(url, key) for key in selfeval.PUBLIC_FIELDS)
    assert not set(url) & set('()[]<>*@`" ')
