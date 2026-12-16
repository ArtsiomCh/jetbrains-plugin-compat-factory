"""verify and review on a real git branch with a local bare remote; only the reviewer is faked."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

from factory import agents, nodes, publish, quota, routes
from factory.repo_ops import sh


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1]


@pytest.fixture
def branch_worktree(tmp_path: Path, monkeypatch):
    remote, wt = tmp_path / "remote.git", tmp_path / "wt"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(wt))
    (wt / "src").mkdir()
    (wt / "src" / "A.kt").write_text("val a = 1\n")
    (wt / "gradle.properties").write_text("pluginUntilBuild = 253.*\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "base")
    git(wt, "push", "-q", "origin", "main")
    git(wt, "checkout", "-q", "-b", "compat/263.1")
    (wt / "gradle.properties").write_text("pluginUntilBuild = 263.*\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "bump")
    monkeypatch.setenv("FACTORY_REVIEWER", "none")
    state = {"worktree": str(wt), "branch": "compat/263.1", "base_branch": "main",
             "target_version": "2026.3", "target_build": "263.1", "auto_gate": True}
    return state, wt


def test_review_is_given_the_branch_commit_messages(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    seen = {}
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, **k: seen.update(commits=commits, diff=diff)
                        or {"verdict": "approve", "concerns": [], "summary": ""})
    update = nodes.review(state)
    head = git(wt, "rev-parse", "--short", "HEAD").strip()
    assert seen["commits"] == f"commit {head}\nbump" and "gradle.properties" in seen["diff"]
    assert "platform_sources" not in update  # FACTORY_REVIEWER=none: guard checks need no sources


def test_review_rejects_build_output_the_coder_committed(branch_worktree, monkeypatch):
    """A Kotlin session marker reached a commit (2026-12-11); a commit made without stage_all (a
    maintainer's on a resumed PR) still could."""
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-astra:high")
    monkeypatch.setattr(agents, "_codex_review", lambda *a: pytest.fail("no model review past the guards"))
    (wt / ".kotlin" / "sessions").mkdir(parents=True)
    (wt / ".kotlin" / "sessions" / "kotlin-compiler-1.salive").write_text("")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "fix")
    review = nodes.review({**state, "attempts": 1})["review"]
    assert review["verdict"] == "request_changes"
    assert review["concerns"] == ["Build output or tool files added: .kotlin/sessions/kotlin-compiler-1.salive"]


def test_a_local_ready_pr_refuses_build_output_committed_after_the_review(branch_worktree, monkeypatch):
    """A commit made in the worktree at the human gate, then approve: CI's publish runs the guards on the
    published commit, so a local run must too. A draft still goes out."""
    state, wt = branch_worktree
    (wt / ".Kotlin" / "sessions").mkdir(parents=True)
    (wt / ".Kotlin" / "sessions" / "x.salive").write_text("")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "at the gate")
    monkeypatch.setattr(publish, "execute", lambda i: pytest.fail("no write"))
    state = {**state, "auto_gate": False, "review": {"verdict": "approve", "concerns": [], "summary": ""}}
    update = nodes.open_pr(state)
    assert update["status"] == publish.REFUSED and routes.after_open_pr(update) == "human_gate"
    assert nodes._refusal({**update, "history": ["x", *update["history"]]}).endswith(
        "Build output or tool files added: .Kotlin/sessions/x.salive")
    with pytest.raises(publish.Refused, match=r"\.Kotlin/sessions/x\.salive"):  # --auto-gate: no gate to go back to
        nodes.open_pr({**state, "auto_gate": True})
    monkeypatch.setattr(publish, "execute", lambda i: {"status": publish.status(i), "history": []})
    assert nodes._publish(state, nodes._new_pr(state, "t", "b", draft=True, done=""))["status"] == "escalated"


@pytest.mark.parametrize("second", ["reject", "approve"])
def test_a_refused_local_publish_goes_back_to_a_fresh_gate(branch_worktree, monkeypatch, tmp_path, capsys, second):
    """A refusal left open_pr pending: the next resume's action was ignored, and the earlier approve
    published whatever HEAD then was."""
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.types import Command
    sys.path.insert(0, str(Path(__file__).parent.parent))
    import run
    state, wt = branch_worktree
    writes = []
    monkeypatch.setattr(publish, "execute", lambda i: writes.append(i.sha)
                        or {"status": "pr_opened", "pr_url": "u", "history": []})
    with SqliteSaver.from_conn_string(str(tmp_path / "f.sqlite")) as saver:
        graph = run.build_graph().compile(checkpointer=saver)
        config = {"configurable": {"thread_id": "t"}}
        graph.update_state(config, {**state, "auto_gate": False, "status": "running", "history": [],
                                    "review": {"verdict": "approve", "concerns": [], "summary": ""}},
                           as_node="review")
        assert run.drive(graph, None, config, interactive=False) is None  # at the gate
        (wt / ".kotlin").mkdir()
        (wt / ".kotlin" / "x.salive").write_text("")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "at the gate")
        resume = lambda action: run.drive(graph, Command(resume={"action": action, "note": ""}), config,
                                          interactive=True)
        assert resume("approve") == publish.REFUSED and writes == []
        assert "status=publish_refused" in capsys.readouterr().err
        assert graph.get_state(config).next == ("human_gate",)
        git(wt, "rm", "-q", "-r", ".kotlin")
        git(wt, "commit", "-q", "-m", "drop it")
        head = git(wt, "rev-parse", "HEAD").strip()
        if second == "reject":
            assert resume("reject") == "rejected" and writes == []
            assert graph.get_state(config).values["history"][-2:] == ["Maintainer: reject", "Stopped by maintainer"]
        else:
            assert resume("approve") == "pr_opened" and writes == [head]


def test_a_full_review_gets_the_branch_file_list(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    seen = {}
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, **k: seen.update(k)
                        or {"verdict": "approve", "concerns": [], "summary": ""})
    nodes.review(state)
    assert seen["previous"] is None and seen["files"] == "M\tgradle.properties" and seen["added"] == []
    git(wt, "mv", "src/A.kt", "debug.log")  # an R100 with renames: the reviewer looks for A
    git(wt, "commit", "-q", "-m", "move")
    nodes.review(state)
    assert seen["files"].splitlines() == ["A\tdebug.log", "M\tgradle.properties", "D\tsrc/A.kt"]


def test_a_bump_only_change_skips_the_model_review(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-astra:high")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: pytest.fail("no sources for a bump"))
    monkeypatch.setattr(agents, "_codex_review", lambda *a: pytest.fail("no model review for a bump"))
    review = nodes.review(state)["review"]
    assert review["verdict"] == "approve" and "version bump" in review["summary"]

    reviewed = []
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(agents, "_codex_review", lambda *a: reviewed.append(1) or agents.Review(
        verdict="approve", summary="ok", stats="1k in"))
    assert nodes.review({**state, "attempts": 1})["review"]["verdict"] == "approve" and reviewed  # an agent ran
    (wt / "gradle.properties").write_text("pluginUntilBuild = 263.*\nkotlin.stdlib.default.dependency = false\n")
    git(wt, "commit", "-qam", "more than the bump, in the same file")
    update = nodes.review(state)
    assert len(reviewed) == 2
    assert update["history"][-1].splitlines()[:2] == ["Review of attempt 0 by codex:gpt-6.2-astra:high: approve "
                                                      "(0 concerns)", "Usage: 1k in"]


def test_a_failed_first_build_keeps_the_first_verifier_notices(branch_worktree):
    state, wt = branch_worktree
    build = {"kind": "build", "text": "compile error", "source": "gradle"}
    state.update(start_problems=[build], verify_cmd=[sys.executable, "-c", "\n".join([
        "import os",
        "d = 'build/reports/pluginVerifier/IU-263.1/plugins/p/1'",
        "os.makedirs(d, exist_ok=True)",
        "open(d + '/deprecated-usages.txt', 'w').write('use A\\n')"])])
    update = nodes.verify(state)
    assert [p["text"] for p in update["start_problems"]] == ["compile error", "use A"]
    assert "start_problems" not in nodes.verify({**state, **update})  # set once it has notices


def test_review_verdict_stands_until_the_commits_or_reasons_change(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    reviews = iter([{"verdict": "request_changes", "concerns": ["A.kt:1 wrong"], "summary": ""},
                    {"verdict": "approve", "concerns": [], "summary": ""},
                    {"verdict": "request_changes", "concerns": ["reason doesn't hold"], "summary": ""}])
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, **k: next(reviews))
    state = {**state, **nodes.review(state)}
    again = nodes.review(state)  # a second look must not approve the rejected diff
    assert set(again) == {"history", "review_unavailable", "reviewer_limit"}
    assert "(request_changes) stands" in again["history"][0]
    (wt / "src" / "A.kt").write_text("val a = 2\n")
    git(wt, "commit", "-qam", "change")
    state = {**state, **nodes.review(state)}
    assert state["review"]["verdict"] == "approve"
    state["leftover_reasons"] = {"use A": "missing on 233"}  # a reason-only retry reaches the reviewer
    assert nodes.review(state)["review"]["verdict"] == "request_changes"


def test_a_re_review_sees_what_changed_since_a_rejection(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    state["attempts"] = 1
    seen = []
    verdicts = iter([{"verdict": "request_changes", "concerns": ["A.kt:1 wrong"], "summary": "", "model_reviewed": True},
                     {"verdict": "request_changes", "concerns": ["still"], "summary": "", "model_reviewed": False},
                     {"verdict": "approve", "concerns": [], "summary": "", "model_reviewed": True},
                     {"verdict": "approve", "concerns": [], "summary": "", "model_reviewed": True}])
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, previous=None, **k:
                        seen.append(previous) or next(verdicts))

    def commit(text):
        (wt / "src" / "A.kt").write_text(text)
        git(wt, "commit", "-qam", text)

    state = {**state, **nodes.review(state)}
    assert seen[-1] is None  # the first review sees the whole branch
    commit("val a = 2\n")
    state = {**state, **nodes.review(state)}
    assert seen[-1].concerns == ["A.kt:1 wrong"] and "+val a = 2" in seen[-1].since
    assert "gradle.properties" not in seen[-1].since and "gradle.properties" in seen[-1].files
    assert "src/A.kt" in seen[-1].touched and "gradle.properties" not in seen[-1].touched
    assert state["earlier_concerns"] == ["A.kt:1 wrong"]
    commit("val a = 3\n")  # the last verdict was the guards' alone: no model saw the branch then
    state = {**state, **nodes.review(state)}
    assert seen[-1] is None and state["earlier_concerns"] == []
    state["review"] = {"verdict": "request_changes", "concerns": ["x"], "model_reviewed": True}
    git(wt, "commit", "-q", "--amend", "-m", "rewritten")  # reviewed commit no longer in the branch
    nodes.review(state)
    assert seen[-1] is None and len(seen) == 4


def test_a_re_review_falls_back_to_a_full_one(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    seen = []
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, previous=None, **k:
                        seen.append(previous) or {"verdict": "request_changes", "concerns": ["c"], "summary": "",
                                                  "model_reviewed": True})
    state = {**state, "attempts": 1, **nodes.review({**state, "attempts": 1})}
    (wt / "src" / "Big.kt").write_text("x" * (nodes.MAX_DIFF_CHARS + 1))  # a cut re-review would judge part
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "big")
    state = {**state, **nodes.review(state)}
    assert seen[-1] is None
    assert state["concern_counts"] == [1]  # a full review starts a new stall series
    git(wt, "checkout", "-q", "-b", "side", "main")  # a merge brings in commits that aren't the coder's
    (wt / "src" / "Other.kt").write_text("class Other\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "upstream")
    git(wt, "checkout", "-q", "compat/263.1")
    git(wt, "merge", "-q", "--no-edit", "side")
    nodes.review(state)
    assert seen[-1] is None and len(seen) == 3


def _codex_limits(weekly: float, week_elapsed: float, short: float = 10) -> quota.Quota:
    now, week = time.time(), 7 * 24 * 60
    windows = (("5h", quota._Window(short, now + 3600, False, 300)),
               ("7d", quota._Window(weekly, now + (1 - week_elapsed / 100) * week * 60, False, week)))
    return quota.Quota(max(weekly, short), False, f"5h {short}%, 7d {weekly}%", long=windows[1:], windows=windows)


def test_the_coders_open_question_picks_the_deep_reviewer_for_one_review(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:sol")
    monkeypatch.setenv("FACTORY_REVIEWER_DEEP", "codex:astra")
    monkeypatch.setenv("FACTORY_REVIEWER_FALLBACK", "codex:luna")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    limits = {"now": _codex_limits(20, 50)}
    monkeypatch.setattr(quota, "codex_quota", lambda: limits["now"])
    calls = []

    def review_diff(diff, st, commits, previous=None, reviewer=None, **k):
        calls.append((reviewer, previous is not None))
        return {"verdict": "request_changes", "concerns": ["A.kt:1 wrong"], "summary": "", "model_reviewed": True}

    monkeypatch.setattr(nodes, "review_diff", review_diff)

    def commit(text):
        (wt / "src" / "A.kt").write_text(text)
        git(wt, "commit", "-qam", text)

    state = {**state, "attempts": 1, **nodes.review({**state, "attempts": 1})}
    assert calls == [("codex:sol", False)]  # no question: the main model
    assert any("reviewer codex:sol (no open question from the coder)" in h for h in state["history"])
    commit("val a = 2\n")
    state = {**state, "deep_review_question": "Does Foo.kt:3 run under the read lock its caller takes?"}
    state = {**state, **nodes.review(state)}
    # One review, on the deep model, still focused on what changed: the stall series goes on.
    assert calls[1:] == [("codex:astra", True)] and state["concern_counts"] == [1, 1]
    assert any("reviewer codex:astra (the coder's open question)" in h for h in state["history"])
    commit("val a = 3\n")
    limits["now"] = _codex_limits(70, 50)  # the week spent ahead of its pace
    state = {**state, **nodes.review(state)}
    assert calls[2:] == [("codex:sol", True)]
    assert any("the coder's open question, but 7d 70% used at 50% of its window, ahead of pace" in h
               for h in state["history"])
    commit("val a = 4\n")
    limits["now"] = _codex_limits(96, 99)
    nodes.review(state)
    assert calls[3:] == [("codex:luna", True)]


@pytest.mark.parametrize("line", [
    "deep-review: Is X on the EDT?", "`deep-review:` Is X on the EDT?", "- deep-review: Is X on the EDT?",
    "**deep-review:** Is X on the EDT?", "  > Deep-Review:   Is X   on the EDT?",
])
def test_split_notes_finds_the_question_however_it_is_marked_up(line):
    assert agents.split_notes(f"- a fact\n{line}\n- another") == ("- a fact\n- another", "Is X on the EDT?")


def test_split_notes_drops_an_empty_marker_and_ignores_the_word_elsewhere():
    assert agents.split_notes("deep-review:\n- why a deep-review: line is missing") == (
        "- why a deep-review: line is missing", "")


@pytest.mark.parametrize("env, limits, expected, why", [
    ({}, (20, 50), "codex:sol", "no FACTORY_REVIEWER_DEEP"),                          # an older workflow copy
    ({"FACTORY_REVIEWER_DEEP": "codex:astra"}, (96, 99), "codex:luna", "7d at 96%"),  # near a limit
    ({"FACTORY_REVIEWER_DEEP": "codex:astra", "FACTORY_REVIEWER_FALLBACK": ""}, (96, 99), "codex:sol", "7d at 96%"),
])
def test_pick_reviewer_with_a_question_but_no_deep_tier(monkeypatch, env, limits, expected, why):
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:sol")
    monkeypatch.setenv("FACTORY_REVIEWER_FALLBACK", "codex:luna")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(quota, "codex_quota", lambda: _codex_limits(*limits))
    notes = []
    spec, _ = nodes._pick_reviewer({"deep_review_question": "Is X on the EDT?"}, notes)
    assert spec == expected and notes[0].endswith(f"reviewer {expected} ({why})")


def test_a_new_question_on_an_unchanged_branch_gets_a_review(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(quota, "codex_quota", lambda: quota.Quota())
    calls = []
    monkeypatch.setattr(nodes, "review_diff", lambda *a, **k: calls.append(1) or
                        {"verdict": "request_changes", "concerns": ["c"], "summary": "", "model_reviewed": True})
    state = {**state, "attempts": 1, **nodes.review({**state, "attempts": 1})}
    nodes.review(state)
    assert len(calls) == 1  # nothing new: the verdict stands
    nodes.review({**state, "deep_review_question": "Is X on the EDT?"})
    assert len(calls) == 2


def test_an_attempts_question_replaces_the_last_one_and_leaves_the_notes(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    notes = "- Foo.kt:3 runs on a pooled thread\ndeep-review: Is   Foo.kt:9's lambda called on the EDT?\n"
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Fix A\n\nWhy.", notes=notes))
    update = nodes.fix({**state, "deep_review_question": "an earlier one"})
    assert update["deep_review_question"] == "Is Foo.kt:9's lambda called on the EDT?"
    assert "deep-review" not in update["coder_notes"] and "pooled thread" in update["coder_notes"]
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Fix A\n\nWhy.", notes="- nothing open\n"))
    assert nodes.fix({**state, **update})["deep_review_question"] == ""
    # A discarded attempt's question was about edits that are gone.
    monkeypatch.setattr(nodes, "run_coding_agent", _agent(None, stopped="turn limit", notes=notes))
    assert nodes.fix({**state, **update})["deep_review_question"] == ""


def _agent(write=None, stopped="", session="", commit=False, wrapped=False, notes=None, prompts=None):
    def run(worktree, prompt, read_dirs=(), target_ide=None, wrap_up="", wrap_up_writes=(), spec=None, timeout=None):
        msg_file = next(w for w in prompt.split() if w.startswith(".factory-commit-msg-"))
        if prompts is not None:
            prompts.append(prompt)
        (Path(worktree) / "src" / "A.kt").write_text("val a = 2\n")
        (Path(worktree) / "src" / "New.kt").write_text("class New\n")
        if write is not None:
            (Path(worktree) / msg_file).write_text(write)
        notes_file = next(w for w in prompt.split() if w.startswith(".factory-notes-"))
        if notes is not None:
            (Path(worktree) / notes_file).write_text(notes)
        if commit:  # a coder with git access, as codex --full-auto has
            git(worktree, "add", "src", *([notes_file] if notes is not None else []))
            git(worktree, "commit", "-qm", "wip")
        return agents.AgentRun(1 if stopped else 0, "summary", stopped, session, "12 turns", wrapped)
    return run


@pytest.mark.parametrize("agent, recovered, committed", [
    (_agent("Guard the read\n\nCalled from the EDT, so it needs a read action."), None, True),
    (_agent("Guard the read\n\nwhy", stopped="turn limit", session="s"), None, False),    # capped
    (_agent("Guard the read\n\nwhy", stopped="error_during_execution"), None, False),     # failed mid-run
    (_agent("Guard the read\n\nwhy", stopped="timeout", commit=True), None, False),       # its own commit too
    (_agent(None, commit=True), None, False),                                            # own commit, no why
    (_agent("Guard the read\n\nwhy", commit=True), None, True),                          # folded into ours
    (_agent("Guard the read", session="s"), "Guard the read\n\nAsked again: why.", True),  # recovered
    (_agent(None, session="s"), "", False),                                              # recovery failed
    (_agent("Guard the read"), None, False),                                             # no session to ask
])
def test_fix_commits_only_finished_work_with_a_what_and_why(branch_worktree, monkeypatch, agent, recovered, committed):
    state, wt = branch_worktree
    before = git(wt, "rev-parse", "HEAD").strip()
    (wt / "build").mkdir()  # build output the repo doesn't ignore: a discard keeps it
    (wt / "build" / "report.txt").write_text("verified IU-263.1\n")
    monkeypatch.setattr(nodes, "run_coding_agent", agent)
    asked = []
    monkeypatch.setattr(nodes, "recover_commit_message", lambda w, s, diff, spec: asked.append(diff) or (recovered, False))
    update = nodes.fix(state)
    assert bool(asked) == (recovered is not None)
    assert asked == [] or "val a = 2" in asked[0]  # the staged diff
    head = git(wt, "rev-parse", "HEAD").strip()
    assert (head != before) == committed
    assert git(wt, "rev-list", "--count", f"{before}..HEAD").strip() == ("1" if committed else "0")
    assert git(wt, "status", "--porcelain", "--", "src") == ""  # nothing half-done left behind
    assert (wt / "build" / "report.txt").exists()
    log = next(h for h in update["history"] if h.startswith("Agent attempt 1:"))
    assert log.splitlines()[-1] == "Usage: 12 turns"  # off the first line, which the PR body shows
    if committed:
        message = git(wt, "log", "-1", "--format=%B").strip()
        assert message.splitlines()[0] == "Guard the read" and message.endswith("Factory-Attempt: 1")
        assert len([ln for ln in message.splitlines() if ln.strip()]) >= 3  # subject, why, trailer
    else:
        assert "discarded" in log and (wt / "src" / "A.kt").read_text() == "val a = 1\n"


@pytest.mark.parametrize("stopped, outcome", [
    ("", "committed after a turn-limit wrap-up: Guard the read"),
    ("timeout", "unfinished (turn limit, then the wrap-up: timeout), edits discarded"),
])
def test_fix_logs_a_wrap_up(branch_worktree, monkeypatch, stopped, outcome):
    state, wt = branch_worktree
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy", stopped=stopped, wrapped=True))
    update = nodes.fix(state)
    assert any(h.startswith(f"Agent attempt 1: exit {1 if stopped else 0}, {outcome}") for h in update["history"])


@pytest.mark.parametrize("stopped, commit", [("", False), ("", True), ("turn limit", False)])
def test_the_coders_notes_reach_the_next_attempt_but_never_the_branch(branch_worktree, monkeypatch, stopped, commit):
    state, wt = branch_worktree
    before = git(wt, "rev-parse", "HEAD").strip()
    prompts = []
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy", stopped=stopped, commit=commit,
                                                          notes="Utils.kt:12 runs on the EDT\n", prompts=prompts))
    update = nodes.fix(state)
    discarded = ", whose edits were discarded" if stopped else ""
    assert update["coder_notes"] == f"From attempt 1{discarded}:\nUtils.kt:12 runs on the EDT"
    assert "factory-notes" not in git(wt, "log", "--name-only", "--format=", f"{before}..HEAD")
    assert not list(wt.glob(".factory-notes-*")) and "factory-notes" not in git(wt, "status", "--porcelain")
    state = {**state, **update}
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("x\n\ny", prompts=prompts))  # writes no notes
    update = nodes.fix(state)
    assert "Notes from an earlier attempt" in prompts[1] and "Utils.kt:12 runs on the EDT" in prompts[1]
    assert "coder_notes" not in update  # the earlier notes stay


def test_the_timeline_records_each_attempt_verify_and_review(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    reading = quota.Quota(40.0, windows=(("5h", quota._Window(40.4, None, False, 300)), ("7d", quota._Window(
        float("nan"), None, False, 10080))))
    monkeypatch.setattr(quota, "read", lambda spec, role="": reading)
    monkeypatch.setenv("FACTORY_AGENT", "claude:opus:medium")
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy"))
    update = nodes.fix(state)
    committed = {"event": "attempt", "attempt": 1, "coder": "claude:opus:medium", "result": "committed", "stopped": "",
                 "lines": [2, 1], "branch_lines": [3, 2], "quota": {"5h": 40}}
    assert update["timeline"] == [committed]
    assert any(h.startswith("Agent attempt 1: exit 0, committed: Guard the read (+2/-1)") for h in update["history"])
    state = {**state, "attempts": 1}
    for stopped, kind in (("usage limit", "usage_limit"), ("exit 3", "error"), ("turn limit", "turn_limit")):
        monkeypatch.setattr(nodes, "run_coding_agent", _agent("x\n\ny", stopped=stopped))
        assert nodes.fix(state)["timeline"] == [{**committed, "attempt": 2, "result": "unfinished", "stopped": kind,
                                                "lines": [0, 0]}]
    monkeypatch.setenv("FACTORY_AGENT_CMD", "my-agent --key private")
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("x\n\ny"))  # writes what the branch has
    assert nodes.fix(state)["timeline"] == [{**committed, "attempt": 2, "coder": "custom", "result": "no_changes",
                                            "lines": [0, 0], "quota": {}}]
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:sol:medium")
    monkeypatch.setattr(nodes, "review_diff", lambda *a, **k: {
        "verdict": "request_changes", "concerns": ["one", "two"], "summary": "", "model_reviewed": True})
    assert nodes.review(state)["timeline"] == [{"event": "review", "attempt": 1, "reviewer": "codex:sol:medium",
                                               "verdict": "request_changes", "concerns": ["one", "two"],
                                               "quota": {"5h": 40}}]
    script = "import sys; sys.exit(1)"
    assert nodes.verify({**state, "verify_cmd": [sys.executable, "-c", script]})["timeline"] == [
        {"event": "verify", "attempt": 1, "blocking": 1}]


def test_fix_survives_a_failed_line_count(branch_worktree, monkeypatch):
    from factory import repo_ops
    real = repo_ops.sh_stdout
    monkeypatch.setattr(repo_ops, "sh_stdout", lambda cmd, *a, **k: (_ for _ in ()).throw(RuntimeError("git"))
                        if "--numstat" in cmd else real(cmd, *a, **k))
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy"))
    update = nodes.fix(branch_worktree[0])
    assert update["timeline"][0]["lines"] == [] and "committed: Guard the read\n" in update["history"][-2]


def test_fix_logs_the_coders_tool_use(branch_worktree, monkeypatch, tmp_path):
    state, wt = branch_worktree
    sid = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
    session = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "D--wt" / f"{sid}.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]}}) + "\n")
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path / "artifact"))
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy", session=sid))
    log = next(h for h in nodes.fix(state)["history"] if h.startswith("Agent attempt 1:"))
    assert log.splitlines()[-2:] == ["Usage: 12 turns", "Tools: Read 1"]
    assert (tmp_path / "artifact" / "attempt-1" / f"{sid}.jsonl").exists()


def test_fix_keeps_edits_made_before_the_attempt(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    (wt / "src" / "A.kt").write_text("val a = 3  // maintainer\n")
    (wt / "src" / "Note.kt").write_text("// maintainer\n")
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("x\n\ny", stopped="turn limit"))
    update = nodes.fix(state)
    assert any("Committed edits found in the worktree" in h for h in update["history"])
    assert (wt / "src" / "A.kt").read_text() == "val a = 3  // maintainer\n" and (wt / "src" / "Note.kt").exists()
    assert git(wt, "log", "-1", "--format=%s").startswith("Keep edits made in the worktree before agent attempt 1")


LIMIT = "You've hit your usage limit. Upgrade to Pro or try again at 3:20 PM."


def _reviewed_once(state, wt):
    """The branch after attempt 1, its review requesting changes, and attempt 2's commit."""
    (wt / "src" / "A.kt").write_text("val a = 2\n")
    git(wt, "commit", "-qam", "attempt 1")
    sha = git(wt, "rev-parse", "HEAD").strip()
    (wt / "src" / "A.kt").write_text("val a = 3\n")
    git(wt, "commit", "-qam", "attempt 2")
    return {**state, "attempts": 2, "reviewed": sha + "{}", "reviewed_sha": sha, "review": {
        "verdict": "request_changes", "summary": "two problems", "concerns": ["A.kt:1 cancellation"],
        "model_reviewed": True}}


@pytest.mark.parametrize("failures, calls, unavailable", [
    ([RuntimeError(f"codex reviewer failed (1):\n{LIMIT}\n[stderr tail]")], 1, LIMIT),  # not retried
    ([RuntimeError("codex reviewer failed (1):\nstream disconnected")] * 2, 2, "stream disconnected"),
    ([FileNotFoundError("review.json")] * 2, 2, "review.json"),           # exited 0 without a verdict
    ([RuntimeError("codex reviewer failed (1):\nstream disconnected")], 2, ""),  # the retry worked
])
def test_a_failed_review_escalates_with_the_commits(branch_worktree, monkeypatch, failures, calls, unavailable):
    state, wt = branch_worktree
    state = _reviewed_once(state, wt)
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-astra:high")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(nodes, "REVIEW_RETRY_WAIT", 0)
    raised = iter(failures)

    def codex(*a):
        if (e := next(raised, None)) is not None:
            raise e
        return agents.Review(verdict="approve", summary="ok")

    seen = []
    monkeypatch.setattr(agents, "_codex_review", lambda *a: seen.append(1) or codex(*a))
    update = nodes.review(state)
    assert len(seen) == calls
    if not unavailable:
        assert update["review"]["verdict"] == "approve" and update["review_unavailable"] == ""
        return
    assert unavailable in update["review_unavailable"] and "review" not in update and "reviewed" not in update
    assert update["history"][-1].startswith(f"Review of attempt 2: not run, the reviewer failed: {unavailable}")
    state = {**state, **update}
    if unavailable == LIMIT:  # a usage limit resets: the work waits in a paused draft
        assert update["reviewer_limit"] == {"cli": "codex", "resets_at": None}
        assert routes.after_review(state) == "pause"
        state = {**state, "reviewer_limit": None}
    assert routes.after_review(state) == "escalate"  # never fix: nothing would check it
    assert routes.after_review({**state, "auto_gate": False}) == "human_gate"
    assert routes.after_gate({"decision": {"action": "retry_review"}}) == "review"
    pushed = []
    monkeypatch.setattr(publish, "_push_and_pr", lambda i, lease=None: pushed.append((i.title, i.body, i.draft)) or "u")
    assert nodes.escalate(state)["status"] == "escalated"
    title, body, draft = pushed[0]
    assert draft and title == "[needs human] Compatibility with 2026.3"
    assert f"didn't run (the reviewer failed: {unavailable}" in body and "**Review:** not run - the reviewer" in body
    sha = state["reviewed_sha"][:7]
    assert f"**The last review that ran** (at {sha}): request_changes - two problems\n- A.kt:1 cancellation" in body


def test_reviewer_quota_picks_the_model_or_skips_the_call(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    state = _reviewed_once(state, wt)
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-sol:high")
    monkeypatch.setenv("FACTORY_REVIEWER_FALLBACK", "codex:gpt-6-luna:high")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: pytest.fail("no sources for a review that won't run"))
    monkeypatch.setattr(quota, "codex_quota", lambda: quota.Quota(100, True, "5h 100%, at the limit"))
    monkeypatch.setattr(nodes, "review_diff", lambda *a, **k: pytest.fail("no call at the limit"))
    update = nodes.review(state)
    assert update["review_unavailable"] == "codex is at its usage limit: 5h 100%, at the limit"

    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(quota, "codex_quota", lambda: _codex_limits(40, 50, short=96))
    seen = {}
    monkeypatch.setattr(nodes, "review_diff", lambda *a, reviewer=None, **k: seen.update(reviewer=reviewer) or
                        {"verdict": "approve", "concerns": [], "summary": ""})
    update = nodes.review(state)
    assert seen["reviewer"] == "codex:gpt-6-luna:high"
    assert ("Codex quota before the review: 5h 96%, 7d 40%; reviewer codex:gpt-6-luna:high (5h at 96%)"
            in update["history"])


@pytest.mark.parametrize("earlier_work", [False, True])
def test_a_coder_at_its_usage_limit_ends_the_fixing(branch_worktree, monkeypatch, tmp_path, earlier_work):
    state, wt = branch_worktree
    if earlier_work:
        (wt / "src" / "B.kt").write_text("val b = 1\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", "attempt 1")
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path / "artifact"))
    stopped = _agent("x\n\ny", stopped=agents.USAGE_LIMIT)

    def limited(*a, **k):
        run = stopped(*a, **k)
        run.output = "You've hit your limit · resets 3pm (UTC)"
        return run

    monkeypatch.setattr(nodes, "run_coding_agent", limited)
    state = {**state, "attempts": 1, **nodes.fix({**state, "attempts": 1})}
    assert state["agent_unavailable"] == "claude usage limit: You've hit your limit · resets 3pm (UTC)"
    patch = (tmp_path / "artifact" / "attempt-2" / "edits.patch").read_text(encoding="utf-8")
    assert "+val a = 2" in patch and "+class New" in patch
    assert (wt / "src" / "A.kt").read_text() == "val a = 1\n"  # the branch gets none of it
    log = next(h for h in state["history"] if h.startswith("Agent attempt 2:"))
    assert "edits discarded (kept as attempt-2/edits.patch in the coder-transcripts artifact)" in log
    assert state["work_to_ship"] == earlier_work
    if earlier_work:
        assert routes.after_fix(state) == "verify"
        state["problems"] = [{"kind": "compatibility", "text": "x", "source": "s"}]
        assert routes.after_verify({**state, "build_ok": True}) == "pause"  # no attempt 3 now; later
        assert routes.after_verify({**state, "build_ok": True, "auto_gate": False}) == "escalate"
    else:
        assert routes.after_fix(state) == "agent_unavailable"  # a bump-only draft would block later runs
        assert nodes.agent_unavailable(state)["status"] == "agent_unavailable"


def test_coder_quota_picks_the_model_or_skips_the_attempt(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setattr(quota, "claude_quota", lambda: quota.Quota(100, True, "5h 100%, at the limit"))
    monkeypatch.setattr(nodes, "run_coding_agent", lambda *a, **k: pytest.fail("no attempt at the limit"))
    monkeypatch.setattr(nodes, "platform_sources", lambda s: pytest.fail("no sources for an attempt that won't run"))
    update = nodes.fix({**state, "decision": {"action": "revise", "note": "keep me"}})
    assert "attempts" not in update  # none launched: a resumed run keeps the whole budget
    assert update["agent_unavailable"] == "claude usage limit: 5h 100%, at the limit"
    assert update["coder_limit"] == {"cli": "claude", "resets_at": None}
    assert "Agent attempt 1: not started, claude is at its usage limit" in update["history"]
    assert "decision" not in update  # the maintainer's note isn't used up
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})

    monkeypatch.setenv("FACTORY_AGENT_FALLBACK", "claude:sonnet:high")
    monkeypatch.setattr(quota, "claude_quota", lambda: quota.Quota(95, False, "5h 95%"))
    seen = {}
    agent = _agent("Guard the read\n\nwhy")
    monkeypatch.setattr(nodes, "run_coding_agent", lambda *a, spec=None, **k: seen.update(spec=spec) or agent(*a, **k))
    update = nodes.fix(state)
    assert seen["spec"] == "claude:sonnet:high" and update["agent_unavailable"] == ""
    assert any(h.startswith("Claude quota before agent attempt 1: 5h 95%; coder claude:sonnet:high")
               for h in update["history"])


@pytest.fixture
def retry_coder(monkeypatch):
    """CI's coder: medium first, high after a failed verify or a revise; never the developer's own FACTORY_* settings."""
    monkeypatch.setenv("FACTORY_AGENT", "claude:opus:medium")
    monkeypatch.setenv("FACTORY_AGENT_RETRY", "claude:opus:high")
    monkeypatch.delenv("FACTORY_AGENT_FALLBACK", raising=False)
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.delenv("FACTORY_QUOTA_THRESHOLD", raising=False)  # the log names the default


BUILD = [{"kind": "build", "text": "compile failed", "source": "gradle"}]
CLEAN = {"build_ok": True, "problems": []}
REJECTED = {"verdict": "request_changes", "concerns": ["A.kt:1 wrong"], "summary": "", "model_reviewed": True}
LEFT = {"kind": "deprecated", "text": "x", "source": "s"}


@pytest.mark.parametrize("state, expected", [
    ({"attempts": 0, "build_ok": False, "problems": BUILD}, "claude:opus:medium"),  # a failing baseline
    ({"attempts": 1, "build_ok": False, "problems": []}, "claude:opus:high"),  # a failed verify
    ({"attempts": 1, "build_ok": True, "problems": [{"kind": "compatibility", "text": "x", "source": "s"}]},
     "claude:opus:high"),
    ({"attempts": 1, **CLEAN, "review": REJECTED, "reviewed_sha": "abc123", "verified_sha": "abc123"},
     "claude:opus:medium"),  # a rejection raises nothing
    ({"attempts": 1, **CLEAN, "decision": {"action": "revise", "note": "n"}}, "claude:opus:high"),
    ({"attempts": 1, "build_ok": True, "problems": [LEFT], "also_fix": ["deprecated"]},
     "claude:opus:medium"),  # a cleanup round: usages left is progress
    ({"attempts": 2, **CLEAN}, "claude:opus:medium"),
])
def test_the_retry_spec_follows_a_failed_verify_or_a_revise(retry_coder, state, expected):
    assert nodes.coder_spec(state) == expected


def test_without_the_setting_every_attempt_runs_the_coder(retry_coder, monkeypatch):
    monkeypatch.delenv("FACTORY_AGENT_RETRY")
    assert nodes.coder_spec({"attempts": 1, "build_ok": False, "problems": BUILD,
                             "decision": {"action": "revise", "note": "n"}}) == "claude:opus:medium"


def _spec_seen(monkeypatch, write="x\n\ny"):
    seen = {}
    agent = _agent(write)
    monkeypatch.setattr(nodes, "run_coding_agent", lambda *a, spec=None, **k: seen.update(spec=spec) or agent(*a, **k))
    return seen


def test_the_first_attempt_runs_the_coder_though_the_baseline_fails(branch_worktree, monkeypatch, retry_coder):
    state, wt = branch_worktree
    seen = _spec_seen(monkeypatch)
    update = nodes.fix({**state, "build_ok": False, "problems": BUILD})
    assert seen["spec"] == "claude:opus:medium"
    assert "Claude quota before agent attempt 1: unknown; coder claude:opus:medium" in update["history"]


def test_a_failed_verify_runs_the_retry_spec_and_the_log_says_so(branch_worktree, monkeypatch, retry_coder):
    state, wt = branch_worktree
    seen = _spec_seen(monkeypatch)
    update = nodes.fix({**state, "attempts": 1, "build_ok": False, "problems": BUILD})
    assert seen["spec"] == "claude:opus:high" and update["attempts"] == 2
    assert "Claude quota before agent attempt 2: unknown; coder claude:opus:high (retry spec)" \
        in update["history"]


def test_the_retry_spec_reaches_the_coders_command_line(branch_worktree, monkeypatch, retry_coder):
    state, wt = branch_worktree
    cmds = []
    monkeypatch.setattr(agents, "run", lambda cmd, **k: cmds.append(cmd) or (0, "", ""))
    nodes.fix({**state, "attempts": 1, "build_ok": False, "problems": BUILD})
    assert cmds[0][cmds[0].index("--model") + 1:cmds[0].index("--effort") + 2] == ["opus", "--effort", "high"]


def test_the_quota_fallback_replaces_the_retry_spec(branch_worktree, monkeypatch, retry_coder):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_AGENT_FALLBACK", "claude:sonnet:high")
    monkeypatch.setattr(quota, "claude_quota", lambda: quota.Quota(80, False, "5h 80%"))
    seen = _spec_seen(monkeypatch)
    update = nodes.fix({**state, "attempts": 1, "build_ok": False, "problems": BUILD})
    assert seen["spec"] == "claude:sonnet:high"
    assert ("Claude quota before agent attempt 2: 5h 80%; coder claude:sonnet:high instead of claude:opus:high "
            "(at 75% of a window)") in update["history"]
    monkeypatch.setattr(quota, "claude_quota", lambda: quota.Quota(100, True, "5h 100%, at the limit"))
    monkeypatch.setattr(nodes, "run_coding_agent", lambda *a, **k: pytest.fail("no attempt at the limit"))
    update = nodes.fix({**state, "attempts": 1, "build_ok": False, "problems": BUILD})
    assert "attempts" not in update and update["agent_unavailable"] == "claude usage limit: 5h 100%, at the limit"
    assert "Agent attempt 2: not started, claude is at its usage limit" in update["history"]


@pytest.mark.parametrize("after, spec, attempts", [
    # review -> fix: a rejected review with a clean verify stays on the coder, in a compat run...
    ({"attempts": 1, **CLEAN, "review": REJECTED}, "claude:opus:medium", 2),
    # ... and in a cleanup round
    ({"attempts": 2, "build_ok": True, "problems": [LEFT], "also_fix": ["deprecated"], "review": REJECTED},
     "claude:opus:medium", 3),
    ({"attempts": 2, "build_ok": False, "problems": BUILD, "review": REJECTED}, "claude:opus:high", 3),
    ({"attempts": 1, **CLEAN, "decision": {"action": "revise", "note": "n"}}, "claude:opus:high", 2),
])
def test_the_spec_after_a_rejection_or_a_revise(branch_worktree, monkeypatch, retry_coder, after, spec, attempts):
    state, wt = branch_worktree
    seen = _spec_seen(monkeypatch)
    update = nodes.fix({**state, **after})
    assert seen["spec"] == spec and update["attempts"] == attempts


def test_message_recovery_at_the_usage_limit_ends_the_fixing(branch_worktree, monkeypatch, retry_coder):
    state, wt = branch_worktree
    monkeypatch.setattr(nodes, "run_coding_agent", _agent(None, session="s"))
    recovery_specs = []
    monkeypatch.setattr(nodes, "recover_commit_message", lambda w, s, diff, spec: recovery_specs.append(spec) or ("", True))
    update = nodes.fix({**state, "attempts": 1, "build_ok": False, "problems": BUILD})
    assert recovery_specs == ["claude:opus:high"]
    assert update["agent_unavailable"] == "claude usage limit" and update["work_to_ship"] is False


def test_a_codex_fallback_runs_without_claudes_session_flags(monkeypatch):
    monkeypatch.setattr(agents, "builtin_claude", agents.builtin_claude)
    seen = []
    monkeypatch.setattr(agents, "run", lambda cmd, **k: seen.append(cmd) or (0, "done", ""))
    agents.run_coding_agent(".", "fix it", spec="codex:gpt-6.2-sol:high", wrap_up="w")
    assert seen[0][:2] == ["codex", "exec"] and "--session-id" not in seen[0]


def test_a_failed_patch_save_still_discards(branch_worktree, monkeypatch, tmp_path):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path / "artifact"))
    monkeypatch.setattr(nodes.transcripts, "keep_patch", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("x\n\ny", stopped="turn limit"))
    log = next(h for h in nodes.fix(state)["history"] if h.startswith("Agent attempt 1:"))
    assert "not kept" in log and (wt / "src" / "A.kt").read_text() == "val a = 1\n"
    assert not (wt / "src" / "New.kt").exists()


def test_a_binary_edit_is_kept_whole(branch_worktree, monkeypatch, tmp_path):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path / "artifact"))
    stopped = _agent("x\n\ny", stopped="timeout")

    def with_icon(worktree, *a, **k):
        Path(worktree, "src", "icon.png").write_bytes(bytes(range(256)))
        return stopped(worktree, *a, **k)

    monkeypatch.setattr(nodes, "run_coding_agent", with_icon)
    nodes.fix(state)
    patch = tmp_path / "artifact" / "attempt-1" / "edits.patch"
    git(wt, "apply", str(patch))
    assert (wt / "src" / "icon.png").read_bytes() == bytes(range(256))


def test_a_revise_after_a_failed_review_starts_afresh(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    state = {**_reviewed_once(state, wt), "review_unavailable": "the reviewer failed: x",
             "decision": {"action": "revise", "note": "rename it"}}
    prompts = []
    agent = _agent("Rename it\n\nwhy")
    monkeypatch.setattr(nodes, "run_coding_agent", lambda wt_, prompt, *a, **k: prompts.append(prompt) or agent(wt_, prompt, *a, **k))
    update = nodes.fix(state)
    assert update["review_unavailable"] == ""  # the next review or verify decides again
    assert "A.kt:1 cancellation" not in prompts[0] and "rename it" in prompts[0]


def test_the_failure_reason_skips_codex_startup_lines():
    e = RuntimeError("codex reviewer failed (124):\nReading prompt from stdin...\n[timed out after 1800 s]")
    assert nodes._failure_reason(e) == "[timed out after 1800 s]"
    e = RuntimeError(f"codex reviewer failed (1):\nReading prompt from stdin...\n{LIMIT}")
    assert nodes._failure_reason(e) == LIMIT


def test_bump_commit_says_what_and_why(branch_worktree):
    state, wt = branch_worktree
    (wt / "gradle.properties").write_text("pluginUntilBuild = 253.*\n")
    git(wt, "commit", "-qam", "older range")
    nodes.bump_versions(state)
    message = git(wt, "log", "-1", "--format=%B").strip()
    assert message.startswith("Widen compatibility to 2026.3 (263.1)\n\npluginUntilBuild 253.* -> 263.*\n\nSo ")


def test_a_clean_build_without_a_target_report_escalates(branch_worktree):
    state, wt = branch_worktree
    state["verify_cmd"] = [sys.executable, "-c", "pass"]  # exit 0, but no report for 263.1
    state = {**state, **nodes.verify(state)}
    assert [p["kind"] for p in state["problems"]] == ["unverified"]
    assert routes.after_verify(state) == "escalate"  # attempts left, none spent on it
