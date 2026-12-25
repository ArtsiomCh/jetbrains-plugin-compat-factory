import json
import re
import sys
from pathlib import Path
from typing import get_args
from urllib.parse import parse_qs, quote_plus, urlsplit

import pytest
import yaml
from factory.graph import Runner
from factory.snapshots import database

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
    """A worktree of someone/cool-plugin, which _run_guard reads the repository from."""
    wt = tmp_path / "plugin"
    git(tmp_path, "init", "-q", "-b", "main", str(wt))
    git(wt, "remote", "add", "origin", "https://github.com/someone/cool-plugin.git")
    return wt


@pytest.fixture(autouse=True)
def no_hub(monkeypatch):
    """Tests run on GitHub Actions too, where the hub would be this repository."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)


def guard(secrets=()):
    return selfeval.public_guard("someone/cool-plugin", "someone/private-hub", list(secrets))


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


ESCALATION = dict(event="coordinator", phase="verify", route="fix", action="escalate", detail="unsafe_change")
FALLBACK = dict(ESCALATION, action="fallback", detail="escalation requested")


def test_only_explicit_escalation_is_friction_on_clean_run():
    legacy = "Coordinator escalation requested. Continuing on the Python route"
    assert selfeval.has_friction({"history": [legacy]}, "pr_opened", 1)
    assert selfeval.has_friction({"timeline": [ESCALATION]}, "pr_opened", 1)
    for state in ({}, {"history": [legacy + "\nprivate"]}, {"timeline": [dict(FALLBACK, detail="limit")]},
                  {"timeline": [dict(ESCALATION, action="consult", detail="received 0/2 valid proposals")]}):
        assert not selfeval.has_friction(state, "pr_opened", 1)


@pytest.mark.parametrize("bad", [
    {"phase": "private"}, {"route": "private"}, {"action": "private"}, {"detail": "private"},
    {"origin": {"message": "private"}}, {"detail": None}, {"extra": "private"},
    {"action": "consult", "detail": "received 3/2 valid proposals"},
    {"action": "grill", "detail": "accepted 1, rejected 1, missing 1"},
    {"action": "fallback", "detail": "private"}, {"action": "advice", "detail": "yes"},
])
def test_untrusted_coordinator_data_never_reaches_report(bad):
    timeline = [ESCALATION | bad]
    assert selfeval._timeline({"timeline": [*timeline, {}, None, {"event": "coordinator"}]}) == []
    assert not selfeval.has_friction({"timeline": timeline}, "pr_opened", 1)
    assert link({**STATS, "timeline": timeline}) == hub.REPORT_FORM


def test_cutoff_retains_check_without_inventing_attempt_chronology():
    timeline = [ESCALATION, FALLBACK, event(), event("verify", blocking=1), event(attempt=2),
                event("verify", attempt=2)] + [event("verify", attempt=2)] * (selfeval.MAX_EVENTS - 5)
    events = selfeval._timeline({"timeline": timeline})
    assert [e.event for e in events[:4]] == ["coordinator", "coordinator", "verify", "attempt"]
    sentences = selfeval._sentences(events, "")
    assert sentences[1] == "The check found 1 blocking problem."
    assert sentences[3] == "The check after attempt 2 found no blocking problems."


def test_escalation_survives_event_and_link_limits():
    timeline = [ESCALATION, FALLBACK] + [event()] * selfeval.MAX_EVENTS
    events = selfeval._timeline({"timeline": timeline})
    assert len(events) == selfeval.MAX_EVENTS
    url = link({**STATS, "timeline": [e.model_dump() for e in events]})
    assert len(url) <= selfeval.MAX_URL
    assert "escalate unsafe_change" in details(url) and "Python fallback" in details(url)
    assert selfeval.LEFT_OUT_LINK in details(url)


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


def test_private_attempts_survive_a_later_round_without_leaking_into_stats():
    origin = {"triggers": ["review"], "commit": SHA, "message": "Queue work\n\nWhy\n\nFactory-Attempt: 1",
              "reviewed_sha": "b" * 40, "review_trusted": False,
              "concerns": [{"n": 1, "kind": "tests", "reviewer": "required", "text": "<details>secret</details>Cover"}],
              "answers": {"1": {"status": "fixed", "text": "<!--secret--><details>why</details>Queued"}}}
    state = {"timeline": [event(origin=origin), event(attempt=2, result="unfinished", origin={"triggers": ["build"]}),
                          event(attempt=3, origin=None)], "answers": {"1": {"status": "declined", "text": "later"}}}
    entries = selfeval._attempts(state, ["secret"])
    assert set(entries) == {"attempt:1", "attempt:2"} and "commit" not in entries["attempt:2"]
    assert entries["attempt:1"]["review"][0]["status"] == "fixed"
    assert all(s not in str(entries) for s in ("secret", "later"))
    assert "Cover" in str(entries) and "Queued" in str(entries)
    assert not selfeval.supported("attempt:1", entries)
    earlier, later = selfeval._reviews(state, ["secret"], {"attempt:2": entries["attempt:2"]})
    assert earlier["attempt"] == 1 and "Cover" in earlier["requests"]["1"]
    assert "Queued" in earlier["answers"]["1"] and "secret" not in str(earlier)
    assert later["requests"] == {} and "later" in later["answers"]["1"]
    assert selfeval._reviews(state, ["secret"], entries) == [later]
    assert selfeval._timeline(state)[0].model_dump() == event()
    entries["transcript:1"] = "attempt-1\nI chose a queue"
    assert selfeval.supported("demonstrated attempt:1,transcript:1", entries)
    assert not selfeval.supported("demonstrated attempt:1", entries)
    assert not selfeval.supported("inferred attempt:2", entries)
    assert selfeval.supported("unknown attempt:2", entries)
    entries["transcript:1"] = "attempt-2\ndifferent attempt"
    assert not selfeval.supported("demonstrated attempt:1,transcript:1", entries)
    restored = {"review": {"concerns": origin["concerns"]}, "answers": origin["answers"]}
    review, answers = selfeval._reviews(restored, ["secret"])
    assert review["attempt"] == "unknown" and "Cover" in review["concerns"][0]
    assert "Queued" in answers["answers"]["1"] and "secret" not in str(answers)


def test_attempt_evidence_in_prompt_but_only_finding_prose_in_report(monkeypatch, tmp_path):
    origin = {"triggers": ["revise"], "commit": "c" * 40, "note": "Private note",
              "message": "Queue work\n\nWhy\n\nFactory-Attempt: 1\nFactory-Trigger: revise"}

    def evaluate(spec, prompt, timeout):
        assert "Private note" in prompt and "Queue work" in prompt and "attempt:1" in prompt
        finding = {**PRIVATE, "observed": "The coder likely chose a queue on attempt 1.",
                   "evidence_pointer": "inferred attempt:1"}
        return selfeval.Evaluation(no_actionable_finding=False, findings=[selfeval.Finding(**finding)])

    _, path = deliver(monkeypatch, tmp_path, {"status": "escalated", "timeline": [event(origin=origin)]},
                      evaluation=evaluate)
    public = path.read_text(encoding="utf-8")
    assert "coder likely chose a queue" in public
    assert all(s not in public for s in ("Private note", "Queue work", "attempt:1", origin["commit"]))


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
    one = link(STATS) + quote_plus(f"\n{selfeval.LEFT_OUT_LINK[:-1]}: 1 more finding]")
    monkeypatch.setattr(selfeval, "MAX_URL", len(one))
    assert link({**STATS, "findings": [PUBLIC, PUBLIC]}) == one
    monkeypatch.setattr(selfeval, "MAX_URL", len(selfeval.REPORT_FORM))
    assert link(STATS) == selfeval.REPORT_FORM


def test_link_drops_whole_findings_from_the_last_then_the_timeline_then_rows(monkeypatch):
    data = {**STATS, "timeline": [event()],
            "findings": [{**PUBLIC, **{key: f"{text} {n}" for key, text in FIELDS.items()}} for n in "ABC"]}
    seen, marker = [], selfeval.LEFT_OUT_LINK
    while (url := link(data, checks=guard())) != selfeval.REPORT_FORM:
        assert len(url) <= selfeval.MAX_URL
        query = parse_qs(urlsplit(url).query)
        shown = ["".join(n for n in "ABC" if f"{text} {n}" in details(url, key)) for key, text in FIELDS.items()]
        assert len(set(shown)) == 1, shown  # Finding N is in all three boxes or none
        for i, n in enumerate(shown[0], 1):
            assert f"Finding {i} (review, routing, #review): {TEXT} {n}" in details(url)
        rows = query.get("findings", [""])[0].splitlines()
        listed = [row for row in rows if row.startswith("review |")]
        # What was cut leaves a marker: each listed finding's texts, the timeline, the rows.
        if cut := [str(i) for i in range(len(shown[0]) + 1, len(listed) + 1)]:
            line = f"Finding{'s' * (len(cut) > 1)} {', '.join(cut)}: {marker}"
            assert all(details(url, key).endswith(line) for key in FIELDS)
        if "factory_sha" in query and "Attempt 1" not in details(url):
            assert details(url).startswith(marker)
        if listed and len(listed) < 3:
            assert rows[-1] == f"{marker[:-1]}: {3 - len(listed)} more finding{'s' * (len(listed) == 1)}]"
        seen.append((shown[0], "Attempt 1" in details(url), len(listed), "factory_sha" in query))
        assert "title" in query
        monkeypatch.setattr(selfeval, "MAX_URL", len(url) - 1)
    assert seen == [("ABC", True, 3, True), ("AB", True, 3, True), ("A", True, 3, True), ("A", False, 3, True),
                    ("", False, 3, True), ("", False, 2, True), ("", False, 1, True), ("", False, 0, True),
                    ("", False, 0, False)]


def test_link_counts_the_encoded_length_of_non_ascii_text(monkeypatch):
    text = "\u2019\u2014 " * 80  # 3 characters, 19 once URL-encoded
    data = {**STATS, "findings": [{**PUBLIC, **dict.fromkeys(selfeval.PUBLIC_FIELDS, text)}] * selfeval.MAX_FINDINGS}
    url, query = selfeval.report_link(data, TREE, SHA, guard())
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
    with database(db) as conn:
        for thread in ("wanted", "unrelated"):
            Runner({"history": [thread], "status": "escalated"}, "end", conn, thread).save()
    assert selfeval.checkpoint(db, "wanted")["history"] == ["wanted"]
    with pytest.raises(ValueError):
        selfeval.checkpoint(db, "unknown")


def test_local_login_probe_only_gets_codex(monkeypatch):
    monkeypatch.delenv("FACTORY_CODEX_AVAILABLE", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("CODEX_HOME", "private")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "claude-test")

    def probe(cmd, *, env, timeout):
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in env and "CODEX_HOME" in env
        return 0, "", ""

    monkeypatch.setattr(selfeval, "run", probe)
    assert selfeval.codex_available()


@pytest.mark.parametrize("spec", ["claude:opus:high", "codex:sol:high"])
def test_cli_is_read_only_without_github_access(monkeypatch, spec):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "claude-test")
    monkeypatch.setenv("OPENAI_API_KEY", "codex-test")
    result = {"no_actionable_finding": False, "findings": [PRIVATE]}
    monkeypatch.setenv("GH_TOKEN", "credential-only-for-the-parent")
    monkeypatch.setenv("GITHUB_OUTPUT", "workflow-command-file")

    def invoke(cmd, *, env, cwd, timeout, input):
        assert "GH_TOKEN" not in env and "GITHUB_OUTPUT" not in env
        assert ("CLAUDE_CODE_OAUTH_TOKEN" in env) == (cmd[0] == "claude")
        assert ("OPENAI_API_KEY" in env) == (cmd[0] == "codex")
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


@pytest.mark.parametrize("text", [
    TEXT, CAUSE, PROPOSAL,
    "`ReadAction.nonBlocking(...)` returned null, so `a && b` -> c; see `CoroutineScope.launch {}`.",
    "The coder edited src/main/kotlin/Foo.kt and plugin.xml (i.e. 2 files), then ran ./gradlew verifyPlugin.",
    "Builds 263.x and 2026.3 differ: x * y <= z, a | b, #review, [rule], _private_, ~ and \\ stay.",
    "Unicode stays: caf\u00e9, \u00fcber, \u03c0 \u2248 3.14, \u65e5\u672c\u8a9e, \u2014 \u2018quotes\u2019 \U0001f600.",
    "Commits 0123abc, 0123456789abcdef and " + "0123456789" * 4 + " stay, as does " + "ab" * 32 + ".",
    "Identifiers stay: Base64EncodedValue123, intellij-platform-gradle-plugin-2-x, kotlin_stdlib_jdk8_version.",
    "A mention @someone-else, a link https://example.com/a?b=c and me@example.com stay for the reviewer.",
])
def test_guard_keeps_technical_prose(text):
    assert guard().clean([text]) == [text]


@pytest.mark.parametrize("text, cleaned", [
    ("the known pass-phrase-of-the-run leaked", "the known [redacted] leaked"),
    ("a known hex " + "fe" * 20 + " too", "a known hex [redacted] too"),
    ("token ghp_0123456789abcdefghijABCDEFGHIJ here", "token [redacted] here"),
    ("value Xy7Qp2Lm9Rt4Vb8Nc1Kd6Ws3Ja5 here", "value [redacted] here"),
    ("see https://github.com/someone/cool-plugin/pull/3.", "see https://github.com/[redacted]/pull/3."),
    ("in Someone / Cool-Plugin and someone/private-hub", "in [redacted] and [redacted]"),
    ("the private-hub repo, cool-plugin and src/private-hub/a.py stay",
     "the private-hub repo, cool-plugin and src/private-hub/a.py stay"),
    ("two\nlines\r\n\n\n\nkept", "two\nlines\n\nkept"),
    ("bidi \u202egnp.exe\u202c, zero\u200bwidth, tag\U000e0041 and \x1b[31m gone", "bidi gnp.exe, zerowidth, tag and [31m gone"),
    ("a\ttab  and   spaces", "a tab and spaces"),
])
def test_guard_redacts_in_place_and_removes_invisible_characters(text, cleaned):
    assert guard(["pass-phrase-of-the-run", "fe" * 20]).clean([text]) == [cleaned]


def test_guard_shortens_at_a_sentence_then_a_word_with_an_ellipsis():
    limit, ellipsis = selfeval.MAX_PUBLIC_TEXT, selfeval.ELLIPSIS
    assert selfeval.PUBLIC_TEXT_TARGET == 400 and limit == 700
    sentences = "This is one sentence of the text. " * 30
    cut = selfeval.shorten(sentences)
    assert len(cut) <= limit and cut.endswith(f"text. {ellipsis}") and cut.count("sentence") == len(cut) // 34
    words = "word " * 200
    assert selfeval.shorten(words) == "word " * 139 + "word" + ellipsis
    assert selfeval.shorten("x" * 800) == "x" * (limit - 1) + ellipsis
    assert selfeval.shorten("y" * limit) == "y" * limit
    assert [len(t) for t in guard().clean([sentences, words, "z" * 900])] == [len(cut), limit, limit]


def test_a_secret_or_name_split_across_fields_is_redacted_in_each():
    observed, cause, proposal = guard(["pass-phrase-of-the-run"]).clean(
        ["The log showed pass-phrase", "-of-the-run in the output, from someone/", "cool-plugin."])
    assert (observed, cause, proposal) == ("The log showed [redacted]", "[redacted] in the output, from [redacted]",
                                           "[redacted].")
    first, second = guard().clean(["The log showed Xy7Qp2Lm9Rt4V", "b8Nc1Kd6Ws3Ja5 in the output."])
    assert (first, second) == ("The log showed [redacted]", "[redacted] in the output.")
    finding = selfeval.PublicFinding(**{**PUBLIC, **FIELDS, "observed": "From someone/", "cause": "cool-plugin."})
    (lead,), (cleaned,) = selfeval.clean_findings([finding], guard(), "The explanation.")
    assert lead == "The explanation." and (cleaned.observed, cleaned.cause) == ("From [redacted]", "[redacted].")


def test_a_split_match_stops_at_the_texts_it_spans():
    sha, token = "0123456789abcdef" * 2 + "01234567", "ghp_0123456789abcdefghijABCDEFGHIJ"
    # An unrelated next text neither hides a name nor joins a token.
    assert guard().clean(["From someone/co", "ol-plugin", "Fix it"]) == ["From [redacted]", "[redacted]", "Fix it"]
    assert guard().clean(["The cause: Reason", f"{token} leaked"]) == ["The cause: Reason", "[redacted] leaked"]
    assert guard().clean([f"Fixed in {sha}", "Next step: verify."]) == [f"Fixed in {sha}", "Next step: verify."]
    assert guard().clean(["someone/cool-plugin", "Next"]) == ["[redacted]", "Next"]
    assert guard().clean([f"leaked {token}", "Next step"]) == ["leaked [redacted]", "Next step"]
    # Split secrets still match, the known one whatever it looks like.
    assert guard().clean(["token ghp_0123456789", "abcdefghijABCDEFGHIJ here"]) == ["token [redacted]",
                                                                                   "[redacted] here"]
    assert guard(["fe" * 20]).clean(["hex " + "fe" * 10, "fe" * 10 + "Next"]) == ["hex [redacted]", "[redacted]Next"]
    assert guard().clean(["a Xy7Qp2Lm9", "Rt4Vb8N", "c1Kd6Ws3Ja5 b"]) == ["a [redacted]", "[redacted]", "[redacted] b"]


def test_a_multiline_text_keeps_its_words_whole():
    text = "The coder edited\nPluginStartupActivity across\ntwo lines, then\nverification failed."
    assert guard().clean([text, "Next: check the\nwording."]) == [text, "Next: check the\nwording."]


@pytest.mark.parametrize("text, cleaned", [
    ("\u00e9someone/cool-plugin\u00e9", "\u00e9[redacted]\u00e9"),
    ("\u306fsomeone/private-hub\u306f", "\u306f[redacted]\u306f"),
    ("\u00absomeone/cool-plugin\u00bb", "\u00ab[redacted]\u00bb"),
])
def test_names_next_to_unicode_letters_are_redacted(text, cleaned):
    assert guard().clean([text]) == [cleaned]


def test_a_guard_without_repositories_still_redacts_secrets():
    checks = selfeval.public_guard("not a repo", "", ["pass-phrase-of-the-run"])
    assert checks.repos == ()
    assert checks.clean(["pass-phrase-of-the-run in someone/cool-plugin"]) == ["[redacted] in someone/cool-plugin"]


def test_stats_file_marks_whole_findings_left_out_from_the_last_to_stay_readable(monkeypatch, tmp_path, plugin):
    text = "\u2019" * selfeval.MAX_PUBLIC_TEXT
    findings = [selfeval.Finding(**{**PRIVATE, **dict.fromkeys(selfeval.PUBLIC_FIELDS, text)})] * selfeval.MAX_FINDINGS
    state = {"status": "escalated", "worktree": str(plugin), "history": ["x"],
             "timeline": [event()] * selfeval.MAX_EVENTS}
    _, path = deliver(monkeypatch, tmp_path, state, evaluation=lambda *a: selfeval.Evaluation(
        no_actionable_finding=False, findings=findings))
    saved = json.loads(path.read_text(encoding="utf-8"))["findings"]
    units = [tuple(f[key] for key in selfeval.PUBLIC_FIELDS) for f in saved]
    kept = units.count((text,) * 3)
    assert len(path.read_bytes()) <= selfeval.MAX_STATS_BYTES
    assert 0 < kept < len(findings)
    assert units == [(text,) * 3] * kept + [(selfeval.LEFT_OUT_FILE,) * 3] * (len(findings) - kept)


def test_orchestration_rules_reach_evaluator(monkeypatch, tmp_path):
    prompts = []
    deliver(monkeypatch, tmp_path, {"status": "escalated", "history": ["x"]},
            evaluation=lambda spec, prompt, timeout: prompts.append(prompt)
            or selfeval.Evaluation(no_actionable_finding=True, findings=[]))
    excerpt = prompts[0].split("docs/design.md#orchestration\n", 1)[1].split("\n\n", 1)[0]
    assert all(term in excerpt.lower() for term in ("python", "escalation", "fallback", "advice",
                                                    "critique", "confirmation"))


def test_evaluator_prompt_asks_for_the_target_length(monkeypatch, tmp_path):
    prompts = []
    deliver(monkeypatch, tmp_path, {"status": "escalated", "history": ["x"]},
            evaluation=lambda spec, prompt, timeout: prompts.append(prompt)
            or selfeval.Evaluation(no_actionable_finding=True, findings=[]))
    prompt = " ".join(prompts[0].split())
    assert "at most 400 characters; a longer one is shortened" in prompt and "rules is dropped" not in prompt
    assert all(f"- {key}:" in prompt for key in selfeval.PUBLIC_FIELDS) and "public_text" not in prompt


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
    with database(str(tmp_path / "f.sqlite")) as db:
        Runner({"history": ["before"], "attempts": 1}, "verify", db, "old").save()
        runner = Runner.load(db, "old")
        monkeypatch.setattr("factory.nodes.verify", lambda state: {"timeline": [event()], "history": ["after"],
                                                                   "build_ok": True, "has_changes": False})
        monkeypatch.setattr("factory.nodes.no_changes", lambda state: {})
        runner.run()
        values = Runner.load(db, "old").state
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


def test_private_summary_shows_the_links_cleaned_text(monkeypatch, tmp_path, plugin):
    findings = [selfeval.Finding(**{**PRIVATE, "counterfactual": "</pre> @all **x**", **FIELDS, **change})
                for change in ({}, {"observed": "The someone/cool-plugin build grew."}, {"cause": "y" * 800})]
    state = {"status": "escalated", "worktree": str(plugin), "timeline": [event()], "history": ["x"]}
    out, path = deliver(monkeypatch, tmp_path, state, evaluation=lambda *a: selfeval.Evaluation(
        no_actionable_finding=False, findings=findings))
    md = (out / "retro.md").read_text(encoding="utf-8")
    stats = json.loads(path.read_text(encoding="utf-8"))
    assert [[f[key] for key in selfeval.PUBLIC_FIELDS] for f in stats["findings"]] == [
        [TEXT, CAUSE, PROPOSAL], ["The [redacted] build grew.", CAUSE, PROPOSAL],
        [TEXT, "y" * (selfeval.MAX_PUBLIC_TEXT - 1) + selfeval.ELLIPSIS, PROPOSAL]]
    assert "left out" not in md
    url = md.rsplit("(", 1)[1].split(")")[0]
    assert TEXT in details(url) and selfeval.html.escape(details(url)) in md
    assert details(url, "cause").count(CAUSE) == 2 and details(url, "proposal").count(PROPOSAL) == 3
    assert "cool-plugin" not in md and "&lt;/pre&gt; @all" in md and md.count("</pre>") == 4


def test_publish_recleans_a_tampered_stats_file(monkeypatch, tmp_path):
    (tmp_path / "publish-intent.json").touch()
    path = tmp_path / selfeval.STATS_FILE
    monkeypatch.setattr(publish, "factory_sha", lambda tree: SHA)
    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/private-hub")

    def carried(**change):
        path.write_text(json.dumps({**STATS, "timeline": [event()], **change}), encoding="utf-8")
        return details(selfeval.comment_url(tmp_path, TREE, "someone/cool-plugin"))

    text = carried(findings=[{**PUBLIC, **FIELDS}, {**PUBLIC, "observed": "Look at someone/cool-plugin and someone/private-hub"
                                                                          "\u202e, with `JdcrAnnotator`."}])
    assert "Attempt 1" in text and TEXT in text
    assert "Finding 2 (review, routing, #review): Look at [redacted] and [redacted], with `JdcrAnnotator`." in text
    assert "Attempt 1 (claude;" in carried(timeline=[event(coder="claude:JdcrAnnotator:high")])
    assert carried(findings=[{**PUBLIC, "observed": "x" * selfeval.MAX_STATS_BYTES}]) == ""


def test_hub_main_notifies_with_a_cleaned_report(monkeypatch, tmp_path):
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
    assert hub.main(["notify", str(tmp_path), str(TREE)]) == 0
    assert TEXT in details(calls[0][-2].split("[Report a factory run](")[1].split(")")[0])
    assert hub.main(["notify", str(tmp_path), str(TREE), "extra"]) == 2

    monkeypatch.setenv("STATUS", "handed_over")
    assert hub.main(["notify"]) == 0
    assert "@someone" in calls[1][-2] and "Report a factory run" not in calls[1][-2]


@pytest.mark.parametrize("text, shown", [
    ("ping @someone and @org/team, not me@example.com", "ping `@someone` and `@org/team`, not me@example.com"),
    ("refs #12, gh-3, o/r#4 and o/r@abcdef1", "refs `#12`, `gh-3`, `o/r#4` and `o/r@abcdef1`"),
    ("see https://github.com/o/r/issues/4#issuecomment-1.", "see `https://github.com/o/r/issues/4#issuecomment-1`."),
    ("https://example.com/a#12 and src/factory/x.py stay", "https://example.com/a#12 and src/factory/x.py stay"),
    ("keep `@Override` and ``a ` #1``, not @x", "keep `@Override` and ``a ` #1``, not `@x`"),
    ("a `span over\n@two lines` then @x", "a `span over\n@two lines` then `@x`"),
    ("one\n\n@two\n- #3 `open\n- close` @four", "one\n\n`@two`\n- `#3` \\`open\n- close\\` `@four`"),
    ("an unpaired `@someone", "an unpaired \\``@someone`"),
    ("`a`@x`b` and \\@y", "`a` `@x` `b` and \\\\`@y`"),
    ("```kotlin\n@Test fun a() = #1\n```\nby @x", "```kotlin\n@Test fun a() = #1\n```\nby `@x`"),
    ("cut:\n~~~\n@Test", "cut:\n~~~\n@Test\n~~~"),
    ("\\# Heading stays <T> **x**", "\\# Heading stays \\<T> **x**"),
    ("List<String> <!-- x --> \\<T> \\\\<T>", "List\\<String> \\<!-- x --> \\<T> \\\\\\<T>"),
    ("<details>@x `<T>`\n```\n<T>\n```", "\\<details>`@x` `<T>`\n```\n<T>\n```"),
    ("_@someone_, __@org/team__ and me_@example.com", "_`@someone`_, __`@org/team`__ and me_@example.com"),
    ("_#12_ __gh-3__ _o/r#4_ _o/r@abcdef1_", "_`#12`_ __`gh-3`__ _`o/r#4`_ _`o/r@abcdef1`_"),
    ("_o_x/r_y#4_ a_gh-3_b", "_`o_x/r_y#4`_ a_gh-3_b"),
    ("a `code\n@x`", "a `code\n@x`"),
    *((f"a `\n{indent}## @x `\n@y `", f"a \\`\n{indent}## `@x` \\`\n`@y` \\`")
      for indent in ("", " ", "  ", "   ")),
    ("a `\n>b` @x", "a \\`\n>b\\` `@x`"),
    *((f"a `\n{line}\nb` @x", f"a \\`\n{line}\nb\\` `@x`")
      for line in ("***", "___", "- - -", "_ _ _", "---", "--", "===")),
])
def test_neutralize_puts_only_references_in_code_spans(text, shown):
    assert selfeval.neutralize(text) == shown
    assert selfeval.neutralize(shown) == shown


def test_the_form_neutralizes_each_findings_texts_and_keeps_paragraphs():
    finding = {**PUBLIC, "observed": "Ask @someone about #12.\n\nThen stop.", "cause": "```\n@Test\n```",
               "proposal": "Use `@JvmStatic`."}
    url = link({**STATS, "findings": [finding]}, checks=guard())
    assert details(url).endswith("): Ask `@someone` about `#12`.\n\nThen stop.")
    assert details(url, "cause").endswith("):\n```\n@Test\n```")
    assert details(url, "proposal").endswith("): Use `@JvmStatic`.")
    _, fields = selfeval.fit_link({}, [], "", "Why: @someone")
    assert fields["observed"] == "Why: `@someone`"


def test_comment_link_leaves_no_markdown_or_mention():
    tricky = 'He said "stop) now" and it was odd.'
    url = link({**STATS, "findings": [{**PUBLIC, **dict.fromkeys(selfeval.PUBLIC_FIELDS, tricky)}]}, checks=guard())
    assert all(tricky in details(url, key) for key in selfeval.PUBLIC_FIELDS)
    assert not set(url) & set('()[]<>*@`" ')
