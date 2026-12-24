"""verify and review on a real git branch with a local bare remote; only the reviewer is faked."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

from factory import agents, nodes, publish, quota, routes
from factory.graph import Runner
from factory.snapshots import database
from factory.repo_ops import sh


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1]


@pytest.fixture
def branch_worktree(tmp_path: Path, monkeypatch, bare_github):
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


def _reviewer(seen=None, verdicts=None, fail=None):
    """A fake agents.run_reviewer: verdicts maps a role to (verdict, [(kind, text)]); fail maps a role to an
    exception."""
    verdicts = verdicts or {}

    def run_reviewer(spec, role, diff, state, commits="", files=""):
        if seen is not None:
            seen.append({"spec": spec, "role": role, "diff": diff, "commits": commits, "files": files})
        if fail and role in fail:
            raise fail[role]
        verdict, concerns = verdicts.get(role, ("approve", []))
        return {"verdict": verdict, "summary": f"{role} summary", "reviewer": spec, "role": role,
                "concerns": [{"kind": k, "text": t} for k, t in concerns], "stats": ""}
    return run_reviewer


@pytest.mark.parametrize("oversized", [False, True])
def test_injected_runner_uses_real_worker_and_formal_review(branch_worktree, monkeypatch, oversized):
    from test_runtime import DESIGN, Script
    from factory import providers

    state, wt = branch_worktree
    state.update(orchestrator="codex", auto_gate=False, agent_roles={providers.REVIEWER: "claude"})
    monkeypatch.setenv("FACTORY_REVIEWER", "claude")
    monkeypatch.setenv("FACTORY_SECOND_REVIEWER", "none")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(quota, "read", lambda *a: quota.Quota())
    prompts, seen, verified = [], [], []

    def verify(s):
        verified.append(nodes.head_sha(wt))
        return dict(build_ok=len(verified) > 1, problems=[], verified_sha=verified[-1])

    monkeypatch.setattr(nodes, "verify", verify)
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy", prompts=prompts))
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(seen))
    if oversized:
        monkeypatch.setattr(agents, "MAX_DIFF_CHARS", 20)
    script = Script("consult", DESIGN, "implement", "review", "finish")
    runner = Runner(state, "verify", sessions=script)
    runner.prepared()
    runner.run()
    assert runner.step == "human_gate" and runner.state["charged_attempts"] == 1
    assert len(verified) == 2 and verified[0] != verified[1] == runner.head
    assert len(prompts) == 1 and "private design" in prompts[0] and "private design" not in str(state)
    if oversized:
        assert not seen and "oversized" in state["review_unavailable"]
    else:
        assert len(seen) == 1 and "src/New.kt" in seen[0]["diff"]
        assert state["reviewed_sha"] == runner.head


def test_review_is_given_the_branch_commit_messages(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:sol:medium")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(quota, "read", lambda spec, role="": quota.Quota())
    seen = []
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(seen))
    nodes.review({**state, "attempts": 1})
    head = git(wt, "rev-parse", "--short", "HEAD").strip()
    assert seen[0]["commits"] == f"commit {head}\nbump" and "gradle.properties" in seen[0]["diff"]


def test_review_rejects_build_output_the_coder_committed(branch_worktree, monkeypatch):
    """A Kotlin session marker reached a commit (2026-12-11); a commit made without stage_all (a
    maintainer's on a resumed PR) still could. The guards block before any reviewer runs."""
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-astra:high")
    monkeypatch.setattr(nodes, "run_reviewer", lambda *a: pytest.fail("no model review past the guards"))
    (wt / ".kotlin" / "sessions").mkdir(parents=True)
    (wt / ".kotlin" / "sessions" / "kotlin-compiler-1.salive").write_text("")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "fix")
    update = nodes.review({**state, "attempts": 1})
    assert update["review"] == {} and [p["kind"] for p in update["problems"]] == ["guard"]
    assert update["problems"][0]["text"] == "Build output or tool files added: .kotlin/sessions/kotlin-compiler-1.salive"
    assert routes.after_review({**state, "attempts": 1, **update}) == "fix"
    assert routes.after_review({**state, "attempts": 5, **update}) == "escalate"


def test_verify_blocks_on_the_guards_before_and_after_the_review(branch_worktree):
    state, wt = branch_worktree
    state["verify_cmd"] = [sys.executable, "-c", "pass"]
    (wt / ".kotlin").mkdir()
    (wt / ".kotlin" / "x.salive").write_text("")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "fix")
    update = nodes.verify({**state, "attempts": 1})
    guard = [p for p in update["problems"] if p["kind"] == "guard"]
    assert guard and guard[0]["text"].endswith(".kotlin/x.salive")
    assert "start_problems" not in update or all(p["kind"] != "guard" for p in update["start_problems"])
    reviewed = {**state, "build_ok": True, "problems": guard, "attempts": 2,
                "review": {"reviews": [], "concerns": []}, "answers": {}}
    assert routes.after_verify(reviewed) == "fix"  # a guard violation after the review is repaired too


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


@pytest.mark.parametrize("second", ["reject", "approve", "restore_then_reject"])
def test_a_refused_local_publish_goes_back_to_a_fresh_gate(branch_worktree, monkeypatch, tmp_path, capsys, second):
    """A refusal left open_pr pending: the next resume's action was ignored, and the earlier approve
    published whatever HEAD then was."""
    from factory.repo_ops import SetupError
    sys.path.insert(0, str(Path(__file__).parent.parent))
    import run
    state, wt = branch_worktree
    writes = []
    monkeypatch.setattr(publish, "execute", lambda i: writes.append(i.sha)
                        or {"status": "pr_opened", "pr_url": "u", "history": []})
    with database(str(tmp_path / "f.sqlite")) as db:
        runner = run.Runner({**state, "remote": "origin", "remote_identity": "example/plugin",
                             "auto_gate": False, "status": "running", "history": [],
                             "review": {"verdict": "approve", "concerns": [], "summary": ""}},
                            "human_gate", db, "t")
        runner.prepared()
        assert run.drive(runner, None, interactive=False) is None
        if second == "restore_then_reject":
            git(wt, "remote", "set-url", "origin", "https://github.com/other/plugin")
        else:
            (wt / ".kotlin").mkdir()
            (wt / ".kotlin" / "x.salive").write_text("")
            git(wt, "add", "-A")
            git(wt, "commit", "-q", "-m", "at the gate")
        def resume(action):
            return run.drive(run.Runner.load(db, "t"), {"action": action, "note": ""}, interactive=True)

        if second == "restore_then_reject":
            assert resume("approve") == publish.REFUSED
            assert "status=publish_refused" in capsys.readouterr().err
            git(wt, "remote", "set-url", "origin", str(tmp_path / "remote.git"))
        else:
            with pytest.raises(SetupError, match="HEAD"):
                resume("approve")
            git(wt, "rm", "-q", "-r", ".kotlin")
            git(wt, "commit", "-q", "-m", "drop it")
        assert run.Runner.load(db, "t").step == "human_gate"
        if second == "approve":
            with pytest.raises(SetupError, match="HEAD"):
                resume("approve")
        else:
            assert resume("reject") == "rejected"
            assert run.Runner.load(db, "t").state["history"][-2:] == ["Maintainer: reject", "Stopped by maintainer"]
        assert writes == []


def test_a_full_review_gets_the_branch_file_list(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:sol:medium")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(quota, "read", lambda spec, role="": quota.Quota())
    seen = []
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(seen))
    nodes.review({**state, "attempts": 1})
    assert seen[-1]["files"] == "M\tgradle.properties"
    git(wt, "mv", "src/A.kt", "debug.log")  # an R100 with renames: the reviewer looks for A
    git(wt, "commit", "-q", "-m", "move")
    nodes.review({**state, "attempts": 1})
    assert seen[-1]["files"].splitlines() == ["A\tdebug.log", "M\tgradle.properties", "D\tsrc/A.kt"]


def test_a_bump_only_change_skips_the_model_review(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-astra:high")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: pytest.fail("no sources for a bump"))
    monkeypatch.setattr(nodes, "run_reviewer", lambda *a: pytest.fail("no model review for a bump"))
    update = nodes.review(state)
    assert "version bump" in update["review"]["guards_only"] and routes.round_done({**state, **update})
    assert routes.after_review({**state, **update}) == "open_pr"

    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(quota, "read", lambda spec, role="": quota.Quota())
    seen = []
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(seen))
    assert nodes.review({**state, "attempts": 1})["review"]["reviews"] and seen  # an agent ran
    (wt / "gradle.properties").write_text("pluginUntilBuild = 263.*\nkotlin.stdlib.default.dependency = false\n")
    git(wt, "commit", "-qam", "more than the bump, in the same file")
    update = nodes.review(state)
    assert len(seen) == 2
    assert "Review round at attempt 0: 0 concerns from 1 reviewer(s)" in update["history"]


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


def _codex_limits(weekly: float, short: float = 10, limited: bool = False) -> quota.Quota:
    windows = (("5h", quota._Window(short, None, limited)), ("7d", quota._Window(weekly, None, False)))
    return quota.Quota(max(weekly, short), limited, f"5h {short:.0f}%, 7d {weekly:.0f}%", windows=windows)


@pytest.fixture
def two_reviewers(branch_worktree, monkeypatch):
    """CI with a Codex login: codex required, claude second; both quotas readable."""
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:sol:medium")
    monkeypatch.setenv("FACTORY_REVIEWER_FALLBACK", "codex:luna:high")
    monkeypatch.setenv("FACTORY_REVIEWER_SECOND", "claude:opus:medium")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    readings = {"codex": _codex_limits(20), "claude": _codex_limits(30)}
    monkeypatch.setattr(quota, "read", lambda spec, role="": readings[spec.split(":")[0]])
    (wt / "src" / "A.kt").write_text("val a = 2\n")
    git(wt, "commit", "-qam", "attempt 1")
    return {**state, "attempts": 1}, wt, readings


def test_both_reviewers_approve_and_the_pr_goes_ready(two_reviewers, monkeypatch):
    state, wt, _ = two_reviewers
    seen = []
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(seen))
    update = nodes.review(state)
    assert sorted((s["spec"], s["role"]) for s in seen) == [("claude:opus:medium", "second"),
                                                            ("codex:sol:medium", "required")]
    state = {**state, **update}
    assert update["review"]["concerns"] == [] and update["reviewed_sha"] == git(wt, "rev-parse", "HEAD").strip()
    assert [e["role"] for e in update["timeline"]] == ["required", "second"]
    assert routes.after_review(state) == "open_pr" and nodes.held_reason(state) is None
    state = {**state, "problems": [], "build_ok": True}
    assert routes.after_verify(state) == "open_pr"  # no second round


def test_concerns_from_both_reviewers_are_numbered_with_their_reviewer(two_reviewers, monkeypatch):
    state, wt, _ = two_reviewers
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(verdicts={
        "required": ("request_changes", [("correctness", "A.kt:1 lost the guard")]),
        "second": ("request_changes", [("tests", "no test for A"), ("other", "rename b")])}))
    update = nodes.review(state)
    assert update["review"]["concerns"] == [
        {"n": 1, "reviewer": "codex:sol:medium", "kind": "correctness", "text": "A.kt:1 lost the guard"},
        {"n": 2, "reviewer": "claude:opus:medium", "kind": "tests", "text": "no test for A"},
        {"n": 3, "reviewer": "claude:opus:medium", "kind": "other", "text": "rename b"}]
    assert "Review round at attempt 1: 3 concerns from 2 reviewer(s)" in update["history"]
    state = {**state, **update}
    assert routes.owes_answer(state) and routes.after_review(state) == "fix"
    assert routes.after_review({**state, "attempts": 5}) == "open_pr"  # no attempt left: shown unanswered


def test_one_reviewers_concerns(two_reviewers, monkeypatch):
    state, wt, _ = two_reviewers
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(verdicts={
        "second": ("request_changes", [("compatibility", "breaks on 233")])}))
    update = nodes.review(state)
    assert [c["reviewer"] for c in update["review"]["concerns"]] == ["claude:opus:medium"]
    assert [r["verdict"] for r in update["review"]["reviews"]] == ["approve", "request_changes"]


@pytest.mark.parametrize("claude, why", [
    (_codex_limits(51), "7d 51% used, over 50%"),
    (_codex_limits(10, short=60), "5h 60% used, over 50%"),
    (_codex_limits(10, short=100, limited=True), "at its usage limit (5h 100%, 7d 10%)"),
])
def test_a_second_reviewer_over_its_quota_is_skipped(two_reviewers, monkeypatch, claude, why):
    state, wt, readings = two_reviewers
    readings["claude"] = claude
    seen = []
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(seen))
    update = nodes.review(state)
    assert [s["role"] for s in seen] == ["required"]
    assert update["review"]["skipped"] == f"claude:opus:medium: {why}"
    assert f"Second reviewer claude:opus:medium skipped: {why}" in update["history"]
    assert update["timeline"][-1]["verdict"] == "skipped"
    body = nodes._pr_body({**state, **update}, "header")
    assert f"- Second reviewer skipped: claude:opus:medium: {why}" in body
    assert routes.after_review({**state, **update}) == "open_pr"  # the run goes on


def test_a_failing_second_reviewer_is_skipped(two_reviewers, monkeypatch):
    state, wt, _ = two_reviewers
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(fail={"second": RuntimeError("claude failed (1):\nexit 1")}))
    update = nodes.review(state)
    assert update["review_unavailable"] == "" and len(update["review"]["reviews"]) == 1
    assert update["review"]["skipped"] == "claude:opus:medium: it failed (exit 1)"
    assert "Second reviewer claude:opus:medium skipped: it failed (exit 1)" in update["history"]


def test_the_second_reviewer_is_off_when_unset(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "claude:opus:high")
    monkeypatch.delenv("FACTORY_REVIEWER_SECOND", raising=False)
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(quota, "read", lambda spec, role="": quota.Quota())
    seen = []
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(seen))
    update = nodes.review({**state, "attempts": 1})
    assert [s["role"] for s in seen] == ["required"] and update["review"]["skipped"] == ""


def test_a_required_reviewer_near_its_limit_uses_the_fallback_and_at_it_pauses(two_reviewers, monkeypatch):
    state, wt, readings = two_reviewers
    readings["codex"] = _codex_limits(96)
    seen = []
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(seen))
    update = nodes.review(state)
    assert ("codex:luna:high", "required") in [(s["spec"], s["role"]) for s in seen]
    assert "Reviewer fallback: codex:luna:high" in update["history"]
    readings["codex"] = _codex_limits(10, short=100, limited=True)
    monkeypatch.setattr(nodes, "run_reviewer", lambda *a: pytest.fail("no call at the limit"))
    update = nodes.review(state)
    assert update["review_unavailable"].startswith("codex is at its usage limit")
    assert "review" not in update and routes.after_review({**state, **update}) == "pause"


def test_a_failed_required_review_sets_the_seconds_aside(two_reviewers, monkeypatch):
    state, wt, _ = two_reviewers
    monkeypatch.setattr(nodes, "REVIEW_RETRY_WAIT", 0)
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(fail={"required": RuntimeError("codex failed (1):\nboom")},
                                                         verdicts={"second": ("approve", [])}))
    update = nodes.review(state)
    assert update["review_unavailable"] == "the reviewer failed: boom" and "review" not in update
    assert any(h.startswith("The second reviewer's review is set aside") for h in update["history"])
    assert routes.after_review({**state, **update}) == "escalate"


def _agent(write=None, stopped="", session="", commit=False, wrapped=False, notes=None, prompts=None):
    def run(worktree, prompt, read_dirs=(), target_ide=None, wrap_up="", wrap_up_writes=(), spec=None, timeout=None, attempt=1):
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
        if commit:  # a coder with git access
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
        assert message.splitlines()[0] == "Guard the read" and message.endswith(
            "Factory-Attempt: 1\nFactory-Trigger: unknown")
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
    reading = quota.Quota(40.0, windows=(("5h", quota._Window(40.4, None, False)), ("7d", quota._Window(
        float("nan"), None, False))))
    monkeypatch.setattr(quota, "read", lambda spec, role="": reading)
    monkeypatch.setenv("FACTORY_AGENT", "claude:opus:medium")
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy"))
    update = nodes.fix(state)
    committed = {"event": "attempt", "attempt": 1, "coder": "claude:opus:medium", "result": "committed", "stopped": "",
                 "lines": [2, 1], "branch_lines": [3, 2], "quota": {"5h": 40}}
    committed["origin"] = {"triggers": ["unknown"]}
    assert update["timeline"] == [{**committed, "origin": {
        **committed["origin"], "commit": nodes.head_sha(wt),
        "message": "Guard the read\n\nwhy\n\nFactory-Attempt: 1\nFactory-Trigger: unknown"}}]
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
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(nodes, "run_reviewer", _reviewer(verdicts={
        "required": ("request_changes", [("correctness", "one"), ("other", "two")])}))
    assert nodes.review(state)["timeline"] == [{"event": "review", "attempt": 1, "reviewer": "codex:sol:medium",
                                               "role": "required", "verdict": "request_changes",
                                               "concerns": ["[correctness] one", "[other] two"],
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
    runner = Runner(state, "fix")
    runner.prepared()
    (wt / "src" / "A.kt").write_text("val a = 3  // maintainer\n")
    (wt / "src" / "Note.kt").write_text("// maintainer\n")
    monkeypatch.setattr(nodes, "run_coding_agent", lambda *a, **k: pytest.fail("launched"))
    with pytest.raises(nodes.SetupError, match="changed"):
        runner.run()
    assert (wt / "src" / "A.kt").read_text() == "val a = 3  // maintainer\n" and (wt / "src" / "Note.kt").exists()
    assert git(wt, "log", "-1", "--format=%s").strip() == "bump"


def test_tracking_fast_forward_keeps_comparisons_pinned(branch_worktree):
    state, wt = branch_worktree
    runner = Runner(state, "verify")
    runner.prepared()
    git(wt, "checkout", "-q", "main")
    git(wt, "commit", "--allow-empty", "-qm", "upstream")
    git(wt, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(wt, "checkout", "-q", state["branch"])
    runner.check()
    assert nodes._tracking(state) == runner.base
    git(wt, "update-ref", "refs/remotes/origin/main", "HEAD")
    with pytest.raises(nodes.SetupError, match=f"expected {runner.base}.*found {runner.head}"):
        runner.check()


def test_recovery_rejects_another_clone_at_the_same_head(branch_worktree, tmp_path, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setattr(nodes, "verify", lambda state: pytest.fail("substituted checkout"))
    with database(str(tmp_path / "run.db")) as db:
        runner = Runner(state, "verify", db, "t")
        runner.prepared()
        original = wt.rename(tmp_path / "original")
        git(tmp_path, "clone", "-q", str(original), str(wt))
        assert nodes.head_sha(wt) == runner.head
        assert git(wt, "branch", "--show-current").strip() == state["branch"]
        with pytest.raises(nodes.SetupError, match="Checkout identity changed"):
            Runner.load(db, "t").run()


@pytest.mark.parametrize("change", ["local", "timeout", "head", "branch"])
def test_verify_leftovers_never_ship(branch_worktree, tmp_path, monkeypatch, change):
    state, wt = branch_worktree
    intent = tmp_path / "intent.json"
    state.update(attempts=1, has_changes=True, run_id="a" * 32)
    if change != "local":
        state.update(from_prep=True, intent_file=str(intent))

    def verify(state):
        if change == "head":
            git(wt, "commit", "--allow-empty", "-qm", "unexpected")
        if change == "branch":
            git(wt, "checkout", "-qb", "other")
        (wt / "unknown").write_text("keep")
        (wt / "gradle.properties").write_text("modified")
        return {"out_of_time": True, "work_to_ship": True}

    monkeypatch.setattr(nodes, "verify", verify)
    with database(str(tmp_path / "run.db")) as db:
        runner = Runner(state, "verify", db, "t")
        runner.prepared()
        if change == "timeout":
            runner.run()
            assert publish.load(intent).sha == runner.head
            assert Runner.load(db, "t").state["status"] == publish.PENDING
        else:
            with pytest.raises(nodes.SetupError, match={"head": "HEAD expected", "branch": "branch expected",
                                                       "local": "found edits"}[change]):
                runner.run()
            assert not intent.exists()
            assert Runner.load(db, "t").step == "verify"
        assert (wt / "unknown").read_text() == "keep"
        assert (wt / "gradle.properties").read_text() == "modified"
        assert not git(wt, "diff", "--cached")


@pytest.mark.parametrize("change", ["local", "only_pass", "only_fail", "head", "sha", "dirty"])
def test_completed_verification_preserves_local_files(branch_worktree, tmp_path, monkeypatch, change, capsys):
    import run

    state, wt = branch_worktree
    state.update(auto_gate=False, verify_only=change.startswith("only"))
    if change in ("head", "sha", "dirty"):
        state.update(from_prep=True, intent_file=str(tmp_path / "intent.json"))

    def verify(state):
        assert change != "dirty"
        if change == "head":
            git(wt, "commit", "--allow-empty", "-qm", "unexpected")
        (wt / "unknown").write_text("keep")
        (wt / "gradle.properties").write_text("modified")
        return {"build_ok": change == "only_pass", "problems": [], "history": ["completed"],
                "verified_sha": "wrong" if change == "sha" else nodes.head_sha(wt)}

    monkeypatch.setattr(nodes, "verify", verify)
    monkeypatch.setattr(nodes, "fix", lambda state: pytest.fail("launched"))
    with database(str(tmp_path / "run.db")) as db:
        runner = Runner(state, "verify", db, "t")
        runner.prepared()
        if change == "dirty":
            (wt / "unknown").write_text("keep")
        if state["verify_only"]:
            verdict = "verified" if change == "only_pass" else "verify_problems"
            assert run.drive(runner, None, False) == verdict
            assert f"status={verdict}" in capsys.readouterr().out
        else:
            error = {"local": "Verification saved.*resume --thread t", "head": "HEAD expected",
                     "sha": "Verification commit", "dirty": "found edits"}[change]
            with pytest.raises(nodes.SetupError, match=error):
                runner.run()
            saved = Runner.load(db, "t")
            if change == "local":
                assert saved.step == "fix" and saved.state["verified_sha"] == runner.head
                assert saved.state["history"] == ["completed"]
                with pytest.raises(nodes.SetupError, match="found edits"):
                    saved.run()
            else:
                assert saved.step == "verify"
        assert (wt / "unknown").read_text() == "keep"
        if change != "dirty":
            assert (wt / "gradle.properties").read_text() == "modified"


def test_returned_commit_is_saved_before_checkout_refusal(branch_worktree, tmp_path, monkeypatch):
    state, wt = branch_worktree

    def fix(state):
        state["_reserve"](1, 0)
        assert Runner.load(db, "t").state["keep_goal_prev"]
        git(wt, "commit", "--allow-empty", "-qm", "finished")
        (wt / "unknown").write_text("keep")
        return {"attempt_result": "committed", "attempts": 1, "charged_attempts": 1,
                "timeline": [{"origin": {"commit": nodes.head_sha(wt)}}]}

    monkeypatch.setattr(nodes, "fix", fix)
    state.update(also_fix=["deprecated"], goal_sha=nodes.head_sha(wt), goal_prev=5, goal_count=3)
    with database(str(tmp_path / "run.db")) as db:
        runner = Runner(state, "fix", db, "t")
        runner.prepared()
        with pytest.raises(nodes.SetupError, match="found edits"):
            runner.run()
        saved = Runner.load(db, "t")
        assert saved.step == "verify" and saved.head == nodes.head_sha(wt)
        assert saved.state["attempt_result"] == "committed"


def test_interrupted_worker_keeps_edits_and_spends_the_reserved_attempt(branch_worktree, tmp_path, monkeypatch):
    state, wt = branch_worktree
    state.update(attempts=2, charged_attempts=1, max_fix_attempts=2)
    path = str(tmp_path / "run.db")

    def crash(*args, **kwargs):
        (wt / "partial").write_text("keep")
        raise KeyboardInterrupt

    monkeypatch.setattr(nodes, "run_coding_agent", crash)
    with database(path) as db:
        runner = Runner(state, "fix", db, "t")
        runner.prepared()
        with pytest.raises(KeyboardInterrupt):
            runner.run()
    with database(path) as db:
        runner = Runner.load(db, "t")
        assert runner.step == "verify" and runner.state["attempts"] == 3
        assert runner.state["charged_attempts"] == 2 and not routes.attempts_left(runner.state)
        with pytest.raises(nodes.SetupError, match="changed"):
            runner.run()
        assert (wt / "partial").read_text() == "keep"


def test_restart_after_push_uses_saved_intent_and_existing_pr(branch_worktree, tmp_path, monkeypatch):
    state, wt = branch_worktree
    path = str(tmp_path / "run.db")
    monkeypatch.setattr(publish, "head_prs", lambda *a: [])

    def crash(*args, **kwargs):
        raise KeyboardInterrupt

    real = publish.sh_stdout
    monkeypatch.setattr(publish, "sh_stdout", lambda cmd, **kw: crash() if cmd[0] == "gh" else real(cmd, **kw))
    with database(path) as db:
        runner = Runner(state, "open_pr", db, "t")
        runner.prepared()
        with pytest.raises(KeyboardInterrupt):
            runner.run()
    head = git(wt, "rev-parse", "HEAD").strip()
    assert git(wt, "rev-parse", "origin/compat/263.1").strip() == head
    monkeypatch.setattr(publish, "head_prs", lambda *a: [{"headRefName": state["branch"],
                                                         "headRefOid": head, "url": "u"}])
    with database(path) as db:
        runner = Runner.load(db, "t")
        assert runner.pending["intent"]["sha"] == head
        runner.run()
        assert runner.state["pr_url"] == "u" and Runner.load(db, "t").pending is None


LIMIT = "You've hit your usage limit. Upgrade to Pro or try again at 3:20 PM."


def _reviewed_once(state, wt):
    """The branch after attempt 1, its review round with one concern, and attempt 2's answer commit."""
    (wt / "src" / "A.kt").write_text("val a = 2\n")
    git(wt, "commit", "-qam", "attempt 1")
    sha = git(wt, "rev-parse", "HEAD").strip()
    (wt / "src" / "A.kt").write_text("val a = 3\n")
    git(wt, "commit", "-qam", "attempt 2")
    return {**state, "attempts": 2, "reviewed_sha": sha, "answers": {"1": {"status": "fixed", "text": "guarded"}},
            "review": {"reviews": [{"reviewer": "codex:sol:high", "role": "required", "verdict": "request_changes",
                                    "summary": "two problems"}], "skipped": "",
                       "concerns": [{"n": 1, "reviewer": "codex:sol:high", "kind": "correctness",
                                     "text": "A.kt:1 cancellation"}]}}


@pytest.mark.parametrize("failures, calls, unavailable", [
    ([RuntimeError(f"codex reviewer failed (1):\n{LIMIT}\n[stderr tail]")], 1, LIMIT),  # not retried
    ([RuntimeError("codex reviewer failed (1):\nstream disconnected")] * 2, 2, "stream disconnected"),
    ([FileNotFoundError("review.json")] * 2, 2, "review.json"),           # exited 0 without a verdict
    ([RuntimeError("codex reviewer failed (1):\nstream disconnected")], 2, ""),  # the retry worked
])
def test_a_failed_review_escalates_with_the_commits(branch_worktree, monkeypatch, failures, calls, unavailable):
    """A retry_review whose round fails: the earlier round's record stays for the PR."""
    state, wt = branch_worktree
    state = _reviewed_once(state, wt)
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-astra:high")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(quota, "read", lambda spec, role="": quota.Quota())
    monkeypatch.setattr(nodes, "REVIEW_RETRY_WAIT", 0)
    raised = iter(failures)
    seen = []
    ok = _reviewer()

    def run_reviewer(*a):
        seen.append(1)
        if (e := next(raised, None)) is not None:
            raise e
        return ok(*a)

    monkeypatch.setattr(nodes, "run_reviewer", run_reviewer)
    update = nodes.review(state)
    assert len(seen) == calls
    if not unavailable:
        assert update["review"]["concerns"] == [] and update["review_unavailable"] == ""
        assert update["answers"] is None  # a new round owes its own answer
        return
    assert unavailable in update["review_unavailable"] and "review" not in update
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
    monkeypatch.setattr(publish, "_push_and_pr", lambda i, lease=None, **kwargs: pushed.append((i.title, i.body, i.draft)) or "u")
    assert nodes.escalate(state)["status"] == "escalated"
    title, body, draft = pushed[0]
    assert draft and title == "[needs human] Compatibility with 2026.3"
    assert f"**Review:** not run - the reviewer failed: {unavailable}" in body
    sha = state["reviewed_sha"][:7]
    assert f"**Review round** (at {sha}):\n- codex:sol:high (required): request_changes - two problems" in body
    assert "1. [correctness] (codex:sol:high) A.kt:1 cancellation\n   - **fixed**: guarded" in body
    assert "**Commits after the review** (no reviewer saw them):" in body and "attempt 2" in body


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
    assert state["attempts"] == 2 and state["charged_attempts"] == 1  # discarded at the limit: not charged
    assert "; not charged to the attempts" in log
    if earlier_work:
        assert routes.after_fix(state) == "pause"  # no new commit: a verify would check the last one again
        assert routes.after_fix({**state, "auto_gate": False}) == "verify"
        state["problems"] = [{"kind": "compatibility", "text": "x", "source": "s"}]
        assert routes.after_verify({**state, "build_ok": True, "auto_gate": False}) == "escalate"
    else:
        assert routes.after_fix(state) == "agent_unavailable"  # a bump-only draft would block later runs
        assert nodes.agent_unavailable(state)["status"] == "agent_unavailable"


def test_codex_failure_event_pauses_without_charging_the_attempt(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_AGENT", "codex:gpt-6.2-sol:medium")
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setattr(quota, "claude_quota", lambda: pytest.fail("unexpected Claude probe"))
    (wt / "src" / "B.kt").write_text("val b = 1\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "earlier work")

    def limited(cmd, **kwargs):
        assert cmd[:5] == ["codex", "exec", "--sandbox", "workspace-write", "--json"]
        (wt / "src" / "A.kt").write_text("unfinished")
        return 1, json.dumps({"type": "turn.failed", "error": {"message": "You've hit your usage limit"}}), ""

    monkeypatch.setattr(agents, "run", limited)
    update = nodes.fix({**state, "attempts": 1})
    assert update["coder_limit"]["cli"] == "codex" and update["charged_attempts"] == 1
    assert (wt / "src" / "A.kt").read_text() == "val a = 1\n"
    assert routes.after_fix({**state, **update}) == "pause"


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
REJECTED = {"reviews": [], "skipped": "",
            "concerns": [{"n": 1, "reviewer": "codex:x", "kind": "correctness", "text": "A.kt:1 wrong"}]}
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
    origin = update["timeline"][0]["origin"]
    assert origin["triggers"] == ["revise"] and origin["note"] == "rename it"
    assert origin["message"].endswith("Factory-Trigger: revise")


@pytest.mark.parametrize("round_ran", [True, False])
def test_revise_fixes_and_verifies_without_a_review(branch_worktree, round_ran):
    """revise: fix, verify, back to the gate; retry_review: a new round."""
    state, wt = branch_worktree
    state = {**(_reviewed_once(state, wt) if round_ran else {**state, "attempts": 1}), "auto_gate": False}
    revised = {**state, "decision": {"action": "revise", "note": "n"}, "revised": True}
    assert routes.after_gate(revised) == "fix"
    assert routes.after_verify({**revised, "attempts": 3, "build_ok": True, "problems": []}) == "human_gate"
    assert not routes.removal_round({**revised, "also_fix": ["deprecated"]})
    assert routes.after_gate({"decision": {"action": "retry_review"}}) == "review"


@pytest.mark.parametrize("auto_gate, end", [(True, "open_pr"), (False, "human_gate")])
def test_the_runner_ends_the_fixing_from_verify(monkeypatch, auto_gate, end):
    """answer -> verify -> open_pr (CI) and revise -> verify -> human_gate (local): the routes aren't
    enough, verify needs the edges too."""
    reached = []
    monkeypatch.setattr(nodes, "fix", lambda state: {"answers": {}} if auto_gate else {})
    monkeypatch.setattr(nodes, "verify", lambda state: {"build_ok": True, "problems": []})
    monkeypatch.setattr(nodes, "open_pr", lambda state: reached.append("open_pr") or {"status": "pr_opened"})
    start = {"auto_gate": auto_gate, "review": {"concerns": CONCERNS}, "answers": None}
    if not auto_gate:
        start.update(answers={}, revised=True, decision={"action": "revise"})
    runner = Runner(start, "fix")
    runner.run()
    if runner.step == "human_gate":
        reached.append("human_gate")
    assert reached == [end]


def test_a_gate_from_before_the_review_round_resumes(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    state = {**state, "review": {"verdict": "approve", "concerns": ["A.kt:1 old"], "summary": "ok"}}
    shown = [nodes.gate_prompt(state)]
    update = nodes.human_gate(state, {"action": "approve"})
    assert "- reviewer (required): approve - ok" in shown[0]["review"]
    assert "1. [other] (reviewer) A.kt:1 old" in shown[0]["review"]
    after = {**state, **update}
    assert not routes.owes_answer(after) and nodes.held_reason(after) is None


def test_a_legacy_zero_concern_approval_keeps_its_reviewer_and_summary(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    state = {**state, "review": {"reviewer": "codex:gpt-6.2-sol:medium", "verdict": "approve",
                                 "concerns": [], "summary": "clean fix"}}
    shown = [nodes.gate_prompt(state)]
    update = nodes.human_gate(state, {"action": "approve"})
    expected = "- codex:gpt-6.2-sol:medium (required): approve - clean fix"
    assert expected in shown[0]["review"]
    after = {**state, **update}
    assert expected in nodes._pr_body(after, "Compat update")
    assert not routes.owes_answer(after) and nodes.held_reason(after) is None


def test_a_guard_failing_retry_review_after_a_revise_reviews_the_repair(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    state = {**state, "attempts": 1, "auto_gate": False, "review": {"concerns": []}, "answers": {}}
    for action in ("revise", "retry_review"):
        state.update(nodes.human_gate(state, {"action": action}))
    (wt / ".kotlin").mkdir()
    (wt / ".kotlin" / "x.salive").write_text("")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "at the gate")
    state["revised"] = True  # a gate checkpointed before retry_review reset it: review() resets it too
    state.update(nodes.review(state))
    assert routes.after_review(state) == "fix"
    state.update(attempts=2, build_ok=True, problems=[])  # fix, then verify
    assert routes.after_verify(state) == "review"


def test_the_answer_stays_nested_under_concern_10(branch_worktree):
    state, wt = branch_worktree
    concerns = [{**CONCERNS[1], "n": n} for n in range(1, 11)]
    lines = nodes._review_lines({**state, "review": {"concerns": concerns}, "answers": {}})
    ten = next(i for i, line in enumerate(lines) if line.startswith("10. "))
    assert lines[ten + 1] == "    - **unanswered**" and lines[ten - 1] == "   - **unanswered**"


def test_the_failure_reason_skips_codex_startup_lines():
    e = RuntimeError("codex reviewer failed (124):\nReading prompt from stdin...\n[timed out after 1800 s]")
    assert nodes._failure_reason(e) == "[timed out after 1800 s]"
    e = RuntimeError(f"codex reviewer failed (1):\nReading prompt from stdin...\n{LIMIT}")
    assert nodes._failure_reason(e) == LIMIT


def test_bump_preserves_line_endings_and_skips_noop_writes(tmp_path, monkeypatch):
    props = tmp_path / "gradle.properties"
    props.write_bytes(b"pluginUntilBuild = 253.*\r\nother=value\n")
    state = dict(worktree=str(tmp_path), target_build="263.1", target_version="2026.3")
    monkeypatch.setattr(nodes, "commit_all", lambda *a: True)
    nodes.bump_versions(state)
    assert props.read_bytes() == b"pluginUntilBuild = 263.*\r\nother=value\n"
    monkeypatch.setattr(Path, "write_bytes", lambda *a: pytest.fail("no-op write"))
    nodes.bump_versions(state)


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


# ---------------------------------------------------------------- the answer to the round

CONCERNS = [{"n": 1, "reviewer": "codex:sol:medium", "kind": "correctness", "text": "A.kt:1 lost the guard"},
            {"n": 2, "reviewer": "claude:opus:medium", "kind": "other", "text": "rename a"}]


def _answering(answers=None, raw=None, change=True):
    """A coder that writes the answers file the prompt names (answers: a list, raw: the file's text)."""
    def run(worktree, prompt, *a, **k):
        msg_file = next(w for w in prompt.split() if w.startswith(".factory-commit-msg-"))
        answers_file = next(w for w in prompt.split() if w.startswith(".factory-answers-"))
        if change:
            (Path(worktree) / "src" / "A.kt").write_text("val a = 3\n")
            (Path(worktree) / msg_file).write_text("Guard A\n\nThe caller needs it.")
        text = raw if raw is not None else json.dumps(answers)
        (Path(worktree) / answers_file).write_text(text, encoding="utf-8")
        return agents.AgentRun(0, "summary", "", "", "", False)
    return run


def _owing(state):
    return {**state, "attempts": 1, "review": {"reviews": [], "skipped": "", "concerns": CONCERNS},
            "reviewed_sha": "", "answers": None}


def test_resumed_answer_also_repairs_build(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    before = nodes.head_sha(wt)
    monkeypatch.setattr(nodes, "run_coding_agent", _answering([{"concern": 1, "answer": "fixed", "detail": "guard"}]))
    update = nodes.fix({**_owing(state), "initial_attempts": 1, "reviewed_sha": before, "review_trusted": False,
                        "problems": [{"kind": "build", "text": "compile failed"}], "build_ok": False})
    origin = update["timeline"][0]["origin"]
    assert origin["triggers"] == ["build", "review"]
    assert origin["reviewed_sha"] == before and not origin["review_trusted"]
    assert origin["concerns"] == CONCERNS and origin["answers"] == update["answers"]
    assert origin["commit"] == nodes.head_sha(wt) != before
    assert git(wt, "log", "-1", "--format=%B").strip().endswith("Factory-Attempt: 2\nFactory-Trigger: build,review")
    assert nodes._triggers({**state, "decision": {"action": "revise"}}) == ["revise"]


@pytest.mark.parametrize("given, raw, change, expected", [
    ([{"concern": 1, "answer": "fixed", "detail": "added the guard; GuardTest covers it"},
      {"concern": 2, "answer": "declined", "detail": "cosmetic"}], None, True,
     {"1": ("fixed", "added the guard; GuardTest covers it"), "2": ("declined", "cosmetic")}),
    ([{"concern": 1, "answer": "fixed", "detail": "guarded"}], None, True,       # one missing
     {"1": ("fixed", "guarded"), "2": ("unanswered", "")}),
    (None, "{not json", True, {"1": ("unanswered", ""), "2": ("unanswered", "")}),  # malformed
    ([{"concern": 1, "answer": "maybe", "detail": "x"}, {"concern": 2, "answer": "declined", "detail": ""},
      {"concern": 9, "answer": "fixed", "detail": "x"}], None, True,               # invalid entries
     {"1": ("unanswered", ""), "2": ("unanswered", "")}),
    ([{"concern": 1, "answer": "fixed", "detail": "guarded"},                      # nothing changed: no fix
      {"concern": 2, "answer": "declined", "detail": "cosmetic"}], None, False,
     {"1": ("unanswered", "claimed fixed, but the attempt committed nothing: guarded"), "2": ("declined", "cosmetic")}),
])
def test_one_attempt_answers_every_concern(branch_worktree, monkeypatch, given, raw, change, expected):
    state, wt = branch_worktree
    monkeypatch.setattr(nodes, "run_coding_agent", _answering(given, raw, change))
    update = nodes.fix(_owing(state))
    assert {n: (a["status"], a["text"]) for n, a in update["answers"].items()} == expected
    assert not list(wt.glob(".factory-answers-*"))  # read and deleted, never committed
    assert ".factory-answers" not in git(wt, "show", "--stat", "HEAD")
    answer = next(e for e in update["timeline"] if e["event"] == "answer")
    assert answer["fixed"] + answer["declined"] + answer["unanswered"] == 2
    assert any(h.startswith("Answers of attempt 2 to the review:") for h in update["history"])
    after = {**_owing(state), **update, "build_ok": True, "problems": []}
    assert not routes.owes_answer(after) and routes.after_verify(after) == "open_pr"  # no second round


def test_an_answer_attempt_that_is_discarded_still_owes_it(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("x\n\ny", stopped="turn limit"))
    update = nodes.fix(_owing(state))
    assert "answers" not in update and routes.owes_answer({**_owing(state), **update})
    origin = update["timeline"][0]["origin"]
    assert "review" in origin["triggers"] and origin["concerns"] == CONCERNS
    assert not {"answers", "commit", "message"} & origin.keys()


def test_the_answer_prompt_numbers_each_concern_with_its_reviewer(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    prompts = []
    monkeypatch.setattr(nodes, "run_coding_agent", lambda wt_, prompt, *a, **k: prompts.append(prompt)
                        or _answering([])(wt_, prompt, *a, **k))
    nodes.fix(_owing(state))
    assert "1. [correctness] (codex:sol:medium) A.kt:1 lost the guard" in prompts[0]
    assert "2. [other] (claude:opus:medium) rename a" in prompts[0]
    assert "Declining is right for a cosmetic, speculative or out-of-scope concern" in prompts[0]


@pytest.mark.parametrize("read, expected", [
    ("[]", {}), ("null", {}), ('{"concern": 1}', {}),
    ('[{"concern": "1", "answer": "fixed", "detail": " done "}, {"concern": 1, "answer": "declined", "detail": "x"}]',
     {"1": {"status": "fixed", "text": "done"}}),                     # the first answer per number counts
    ('[{"concern": 1, "answer": "declined", "detail": 3}]', {}),
    ('[{"concern": 1e999, "answer": "fixed", "detail": "d"}, {"concern": true, "answer": "fixed", "detail": "d"}]', {}),
])
def test_read_answers(tmp_path, read, expected):
    path = tmp_path / ".factory-answers-x.json"
    path.write_text(read, encoding="utf-8")
    assert agents.read_answers(path, 2) == expected and not path.exists()


# ---------------------------------------------------------------- drafts held for a human

def _published(monkeypatch):
    seen = []
    monkeypatch.setattr(publish, "execute", lambda i: seen.append(i) or {"status": publish.status(i), "history": []})
    return seen


@pytest.mark.parametrize("kind, status, held", [
    ("correctness", "declined", True), ("compatibility", "unanswered", True), ("correctness", "fixed", False),
    ("tests", "declined", False), ("other", "unanswered", False),
])
def test_an_open_correctness_or_compatibility_concern_holds_the_pr(branch_worktree, monkeypatch, kind, status, held):
    state, wt = branch_worktree
    seen = _published(monkeypatch)
    concern = {"n": 1, "reviewer": "codex:sol", "kind": kind, "text": "A.kt:1 x"}
    update = nodes.open_pr({**state, "attempts": 2, "review": {"reviews": [], "concerns": [concern]},
                            "answers": {"1": {"status": status, "text": "why"}}})
    assert seen[0].draft is held and seen[0].held is held
    assert update["status"] == ("held_as_draft" if held else "pr_opened")
    if held:
        assert seen[0].body.startswith("Draft for a human review: a correctness or compatibility concern was "
                                       "declined or left unanswered (concern 1). Check that, then mark it ready.")
    assert f"1. [{kind}] (codex:sol) A.kt:1 x\n   - **{status}**: why" in seen[0].body
    local = nodes.open_pr({**state, "auto_gate": False, "review": {"concerns": [concern]},
                           "answers": {"1": {"status": status, "text": "why"}}})
    assert local["status"] == "pr_opened" and not seen[-1].draft  # locally the gate showed it and approved


def test_a_held_resumed_pr_stays_a_draft(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    concern = {"n": 1, "reviewer": "codex:sol", "kind": "correctness", "text": "A.kt:1 x"}
    intents = []
    monkeypatch.setattr(nodes, "_publish", lambda st, intent, **u: intents.append(intent) or
                        {"status": publish.status(intent)})
    update = nodes.open_pr({**state, "resume": {"number": 7, "url": "u", "head": "h"},
                            "review": {"reviews": [], "concerns": [concern]}, "answers": None})
    assert update["status"] == "held_as_draft" and not intents[0].ready


# ---------------------------------------------------------------- cleanup and resume after the round

@pytest.mark.parametrize("count, route", [(1, "open_pr"), (3, "cleanup_done"), (4, "cleanup_done")])
def test_a_cleanup_answer_that_reverts_removals_ships_only_real_progress(count, route):
    """The round's answer may revert replacements: some left below the baseline ship, none (or more) don't,
    and no new removal round starts."""
    state = {"auto_gate": True, "also_fix": ["deprecated"], "goal_baseline": 3, "goal_count": count, "attempts": 2,
             "build_ok": True, "problems": [], "review": {"concerns": CONCERNS},
             "answers": {"1": {"status": "fixed", "text": "t"}, "2": {"status": "declined", "text": "d"}}}
    assert not routes.removal_round(state)
    assert routes.after_verify(state) == route


@pytest.mark.parametrize("restored, route", [
    ({}, "review"),                                                          # paused before the round
    ({"review": {"concerns": CONCERNS}, "answers": None}, "fix"),            # after it, the answer owed
    ({"review": {"concerns": CONCERNS}, "answers": {"1": {"status": "fixed", "text": "t"},
                                                    "2": {"status": "declined", "text": "d"}}}, "open_pr"),
    ({"review": {"concerns": []}, "answers": None}, "open_pr"),              # it approved: publish
])
def test_a_resumed_run_continues_from_its_round(restored, route):
    state = {"auto_gate": True, "attempts": 2, "charged_attempts": 1, "build_ok": True, "problems": [],
             "has_changes": True, **restored}
    assert routes.after_verify(state) == route


def test_a_resumed_untrusted_round_says_so(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    intents = []
    monkeypatch.setattr(nodes, "_publish", lambda st, intent, **u: intents.append(intent) or
                        {"status": publish.status(intent)})
    nodes.open_pr({**state, "resume": {"number": 7, "url": "u", "head": "h"}, "review_trusted": False,
                   "review": {"reviews": [], "concerns": []}, "answers": {}})
    assert "doesn't prove a reviewer wrote it" in intents[0].body
