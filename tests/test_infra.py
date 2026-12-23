"""Process, git and GitHub plumbing: real git with local bare remotes; gh is faked."""
import contextlib
import json
import sys
from pathlib import Path

import pytest

from factory import agents, nodes, publish
from factory.agents import run_coding_agent
from factory.graph import transient
from factory.repo_ops import (LAUNCH_FAILED_RC, TARGET_IDE_ENV, TIMEOUT_RC, SetupError, commit_all, discard_changes, guard_checks, parse_pr_url,
                              remote_ref_exists, run, sh, target_verified, untrusted_env,
                              verified_builds)


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1]


@pytest.fixture
def repo(tmp_path: Path, bare_github):
    """A plugin checkout with origin = a bare repo holding main."""
    remote, checkout = tmp_path / "remote.git", tmp_path / "plugin"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(checkout))
    (checkout / "gradle.properties").write_text("pluginSinceBuild = 253\npluginUntilBuild =\n")
    git(checkout, "add", "-A")
    git(checkout, "commit", "-q", "-m", "base")
    git(checkout, "push", "-q", "origin", "main")
    git(checkout, "config", "user.name", "t")
    git(checkout, "config", "user.email", "t@t")
    return checkout, remote


# ---------------------------------------------------------------- processes

def test_timeout_returns_rc_instead_of_raising():
    rc, out, err = run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=1)
    assert rc == TIMEOUT_RC and "timed out" in err


def test_launch_failure_returns_rc_instead_of_raising(tmp_path):
    rc, out, err = run([str(tmp_path / "no-such-program")])
    assert rc == LAUNCH_FAILED_RC and "could not start" in err


def test_verify_command_runs_non_executable_gradlew_through_sh(tmp_path, monkeypatch):
    (tmp_path / "gradlew").write_text("#!/bin/sh\n")
    monkeypatch.setattr(nodes.os, "access", lambda p, mode: False)  # mode 100644 from a Windows commit
    assert nodes.verify_command(tmp_path, windows=False)[:2] == ["sh", str(tmp_path / "gradlew")]
    monkeypatch.setattr(nodes.os, "access", lambda p, mode: True)
    assert nodes.verify_command(tmp_path, windows=False)[0] == str(tmp_path / "gradlew")
    assert nodes.verify_command(tmp_path, windows=True)[0] == str(tmp_path / "gradlew.bat")


def test_missing_agent_cli_is_a_setup_error(monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_AGENT_CMD", f"{tmp_path / 'no-such-agent'} {{prompt}}")
    with pytest.raises(SetupError, match="coding agent didn't start"):
        run_coding_agent(str(tmp_path), "fix it")


# claude 2.1.330's messages, measured with a throwaway config dir (2026-11-21).
NO_TOKEN = "Not logged in · Please run /login"
REJECTED = "Failed to authenticate. API Error: 401 OAuth access token is invalid."
LINE_BREAK = ("Invalid auth token · Fix external auth token · Invalid Authorization header value from "
              "CLAUDE_CODE_OAUTH_TOKEN: it contains a line break at character 16 (19 characters on 2 lines).")


@pytest.mark.parametrize("cli, rc, out, setup_error", [
    ("claude", 1, NO_TOKEN, True),          # a blank secret (CI, 2026-11-21)
    ("claude", 1, REJECTED, True),
    ("claude", 1, LINE_BREAK, True),
    ("claude", 1, "Plugin test failed: expected Not logged in · Please run /login", False),  # quoted
    ("claude", 1, "Usage limit reached", False),
    ("claude", 0, NO_TOKEN, False),         # a working agent quoting it
    ("codex", 1, NO_TOKEN, False),          # codex prints its transcript, plugin code included
])
def test_agent_login_failure_is_a_setup_error(monkeypatch, cli, rc, out, setup_error):
    monkeypatch.setattr(agents, "agent_command", lambda prompt, read_dirs=(), spec=None: ([cli, "-p"], prompt))
    # Non-JSON output: claude's own errors before it starts, or a custom agent.
    monkeypatch.setattr(agents, "run", lambda *a, **k: (rc, f"some earlier line\n{out}\n", ""))
    if setup_error:
        with pytest.raises(SetupError, match="coding agent isn't logged in"):
            run_coding_agent(".", "fix it")
    else:
        assert run_coding_agent(".", "fix it").rc == rc


def test_claude_turn_limit_stops_the_attempt(monkeypatch):
    monkeypatch.setattr(agents, "agent_command", lambda prompt, read_dirs=(), spec=None: (["claude", "-p"], prompt))
    capped = json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 81,
                         "session_id": "s1", "errors": ["Reached maximum number of turns (80)"]})
    monkeypatch.setattr(agents, "run", lambda *a, **k: (1, capped, ""))
    agent = run_coding_agent(".", "fix it")
    assert (agent.stopped, agent.stats) == ("turn limit", "81 turns")
    assert agent.session != "s1" and len(agent.session) == 36  # the id the factory passed, not the reported one
    assert agent.output == "Reached maximum number of turns (80)"
    monkeypatch.setattr(agents, "run", lambda *a, **k: (1, _review_json(is_error=True, result=NO_TOKEN), ""))
    with pytest.raises(SetupError, match="coding agent isn't logged in"):
        run_coding_agent(".", "fix it")


CAPPED = json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 161,
                     "errors": ["Reached maximum number of turns (160)"]})


@pytest.mark.parametrize("wrap_up_out, stopped", [
    (json.dumps({"type": "result", "subtype": "success", "num_turns": 12, "result": "done"}), ""),
    (CAPPED, "turn limit"),  # capped again: discarded by fix
])
def test_turn_limit_gets_one_wrap_up_in_the_same_session(monkeypatch, tmp_path, wrap_up_out, stopped):
    monkeypatch.setattr(agents, "agent_command",
                        lambda prompt, read_dirs=(), spec=None: (["claude", "-p", "--max-turns", "160", "--model", "m"], prompt))
    calls = []

    def run(cmd, cwd=None, timeout=0, input=None, env=None):
        calls.append((cmd, timeout, input))
        if len(calls) == 1:  # written before the cap: gone before the wrap-up starts
            (tmp_path / "msg").write_text("Early subject\n\nclaims")
            return 1, CAPPED, ""
        assert not (tmp_path / "msg").exists()
        return (1 if stopped else 0, wrap_up_out, "")
    monkeypatch.setattr(agents, "run", run)
    agent = run_coding_agent(str(tmp_path), "fix it", wrap_up="finish up", wrap_up_writes=("msg", "absent"))
    (first, _, _), (resume, timeout, prompt) = calls
    session = first[first.index("--session-id") + 1]
    assert resume == ["claude", "-p", "--max-turns", "20", "--model", "m", "--resume", session]
    assert prompt == "finish up" and timeout <= agents.WRAP_UP_TIMEOUT
    assert (agent.stopped, agent.wrapped_up, agent.session) == (stopped, True, session)
    assert agent.stats.startswith("161 turns\nUsage (wrap-up): ")


@pytest.mark.parametrize("env", [
    {"FACTORY_AGENT_CMD": "claude -p {prompt}"},  # starts with claude, but not the factory's command
    {"FACTORY_AGENT": "codex"},
    {},  # the built-in claude, but no wrap-up asked for
])
def test_no_wrap_up_without_the_builtin_claude_and_a_prompt(monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(agents, "agent_command", lambda prompt, read_dirs=(), spec=None: (["claude", "-p"], prompt))
    calls = []
    monkeypatch.setattr(agents, "run", lambda cmd, **k: calls.append(cmd) or (1, CAPPED, ""))
    agent = run_coding_agent(".", "fix it", wrap_up="finish up" if env else "")
    assert len(calls) == 1 and agent.stopped == "turn limit" and not agent.wrapped_up
    assert ("--session-id" in calls[0]) == (not env)


def test_wrap_up_gets_what_is_left_of_the_attempt(monkeypatch):
    monkeypatch.setattr(agents, "agent_command", lambda prompt, read_dirs=(), spec=None: (["claude", "-p"], prompt))
    clock = iter([0, agents.AGENT_TIMEOUT - 600])  # started, then back with 10 minutes left
    monkeypatch.setattr(agents.time, "monotonic", lambda: next(clock))
    timeouts = []
    monkeypatch.setattr(agents, "run", lambda cmd, timeout=0, **k: timeouts.append(timeout) or (1, CAPPED, ""))
    run_coding_agent(".", "fix it", wrap_up="finish up")
    assert timeouts == [agents.AGENT_TIMEOUT, 600]


def test_timeout_keeps_the_factorys_session_id(monkeypatch):
    monkeypatch.setattr(agents, "agent_command", lambda prompt, read_dirs=(), spec=None: (["claude", "-p"], prompt))
    monkeypatch.setattr(agents, "run", lambda cmd, **k: (agents.TIMEOUT_RC, "", "[timed out]"))
    agent = run_coding_agent(".", "fix it", wrap_up="finish up")
    assert agent.stopped == "timeout" and len(agent.session) == 36 and not agent.wrapped_up


def test_no_wrap_up_without_time_left(monkeypatch):
    monkeypatch.setattr(agents, "agent_command", lambda prompt, read_dirs=(), spec=None: (["claude", "-p"], prompt))
    calls = []
    monkeypatch.setattr(agents, "run", lambda cmd, **k: calls.append((cmd, k["timeout"])) or (1, CAPPED, ""))
    # The attempt's timeout, as the job's clock cut it (budget.cap): no room left for a wrap-up.
    assert run_coding_agent(".", "fix it", wrap_up="finish up", timeout=agents.MIN_WRAP_UP - 1).stopped == "turn limit"
    assert len(calls) == 1 and calls[0][1] == agents.MIN_WRAP_UP - 1


def test_wrap_up_prompt_asks_for_leftovers_only_in_a_cleanup():
    compat = agents.build_wrap_up_prompt({"problems": []}, ".factory-commit-msg-1")
    cleanup = agents.build_wrap_up_prompt({"problems": [], "also_fix": ["deprecated"]}, ".factory-commit-msg-1")
    assert ".factory-commit-msg-1" in compat and agents.LEFTOVERS_FILE not in compat
    assert agents.LEFTOVERS_FILE in cleanup
    # Deleted before the wrap-up only where it was asked for: a plugin could track one.
    assert agents.wrap_up_writes({"problems": []}, "m") == ("m",)
    assert agents.wrap_up_writes({"problems": [], "also_fix": ["deprecated"]}, "m") == ("m", agents.LEFTOVERS_FILE)


def _review_json(**fields) -> str:
    return json.dumps({"type": "result", "subtype": "success", **fields})


@pytest.mark.parametrize("rc, out, raises", [
    (1, _review_json(is_error=True, result=NO_TOKEN), SetupError),           # measured shape
    (1, _review_json(is_error=True, result="API Error: 529 Overloaded"), RuntimeError),
    (0, _review_json(is_error=False, result="The diff adds a 'Not logged in · Please run /login' label"),
     RuntimeError),                                                          # no verdict, not a login
    (1, "not json at all", RuntimeError),
])
def test_reviewer_failures(monkeypatch, rc, out, raises):
    monkeypatch.setattr(agents, "_clean_checkout", lambda wt: contextlib.nullcontext(Path(wt)))
    monkeypatch.setattr(agents, "run", lambda *a, **k: (rc, out, ""))
    with pytest.raises(raises) as e:
        agents._claude_review("diff", {"worktree": "."}, "opus", "high", "required")
    assert (e.type is SetupError) == (raises is SetupError)


def test_reviewer_verdict(monkeypatch):
    verdict = {"verdict": "approve", "concerns": [{"kind": "tests", "text": "no test"}], "summary": "ok"}
    monkeypatch.setattr(agents, "_clean_checkout", lambda wt: contextlib.nullcontext(Path(wt)))
    monkeypatch.setattr(agents, "run", lambda *a, **k: (0, _review_json(is_error=False, structured_output=verdict), ""))
    review = agents._claude_review("diff", {"worktree": "."}, "opus", "high", "second")
    assert review.verdict == "approve" and review.concerns[0].kind == "tests"
    bad = {**verdict, "concerns": [{"kind": "style", "text": "x"}]}  # the reviewer picks one of the four kinds
    monkeypatch.setattr(agents, "run", lambda *a, **k: (0, _review_json(is_error=False, structured_output=bad), ""))
    with pytest.raises(ValueError):
        agents._claude_review("diff", {"worktree": "."}, "opus", "high", "second")


def test_setup_errors_are_not_retried():
    assert transient(RuntimeError("gh hiccup")) and transient(OSError("reset"))
    assert not transient(SetupError("not logged in")) and not transient(ValueError("bug"))


def test_untrusted_env_drops_github_token(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "pat")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "claude")
    assert "GH_TOKEN" not in untrusted_env() and "CLAUDE_CODE_OAUTH_TOKEN" not in untrusted_env()
    agent_env = untrusted_env(keep_ai_login=True)
    assert "GH_TOKEN" not in agent_env and agent_env["CLAUDE_CODE_OAUTH_TOKEN"] == "claude"


def test_untrusted_env_keeps_codex_home_only_for_codex(monkeypatch):
    monkeypatch.setenv("CODEX_HOME", "/tmp/codex")  # holds auth.json
    assert "CODEX_HOME" not in untrusted_env(keep_ai_login="claude") and "CODEX_HOME" not in untrusted_env()
    assert untrusted_env(keep_ai_login="codex")["CODEX_HOME"] == "/tmp/codex"
    assert untrusted_env(keep_ai_login=True)["CODEX_HOME"] == "/tmp/codex"  # custom agent


def test_untrusted_env_drops_actions_command_files(monkeypatch):
    monkeypatch.setenv("GITHUB_OUTPUT", "/tmp/out")
    monkeypatch.setenv("GITHUB_ENV", "/tmp/env")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", "/tmp/artifact")  # the uploaded directory
    env = untrusted_env(keep_ai_login=True)
    assert "GITHUB_OUTPUT" not in env and "GITHUB_ENV" not in env and env["GITHUB_REPOSITORY"] == "o/r"
    assert "FACTORY_TRANSCRIPTS" not in env


def test_untrusted_env_cuts_stored_gh_and_git_logins(monkeypatch):
    # A helper from every config layer a parent can set: files, GIT_CONFIG_COUNT pairs, `git -c`.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "fromcount")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.autocrlf'='false' 'credential.helper'='fromparent'")
    env = untrusted_env()
    assert Path(env["GH_CONFIG_DIR"]).is_dir() and not any(Path(env["GH_CONFIG_DIR"]).iterdir())
    assert untrusted_env()["GH_CONFIG_DIR"] == env["GH_CONFIG_DIR"]  # one directory, not one per call
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    # The empty value comes last, so it resets the list git built from everything before it.
    _, out, _ = run(["git", "config", "--show-origin", "--get-all", "credential.helper"], env=env)
    assert out.splitlines()[-1] == "command line:\t" and "fromparent" in out and "fromcount" in out
    _, autocrlf, _ = run(["git", "config", "core.autocrlf"], env=env)
    assert autocrlf.strip() == "false"  # the parent's other settings are kept


# ---------------------------------------------------------------- refs and reports

def test_remote_ref_exists_distinguishes_missing_from_error(repo, tmp_path):
    checkout, remote = repo
    assert remote_ref_exists("origin", "refs/heads/main", checkout)
    assert not remote_ref_exists("origin", "refs/heads/compat/263.1", checkout)
    assert not remote_ref_exists("origin", "refs/heads/mai", checkout)  # no prefix matches
    with pytest.raises(RuntimeError):
        remote_ref_exists(str(tmp_path / "no-such-remote"), "refs/heads/main", checkout)


def test_target_verified(tmp_path: Path):
    for d in ("IU-253.28294.334", "IU-263.7307.200", "not-a-build", "IU-263"):
        (tmp_path / d).mkdir()
    assert verified_builds(tmp_path) == ["253.28294.334", "263.7307.200"]
    assert target_verified(tmp_path, "263.7307.200")
    assert target_verified(tmp_path, "263.7000.1")       # a newer build of the same version
    assert not target_verified(tmp_path, "263.8000.1")   # only an older build was verified
    assert not target_verified(tmp_path, "271.1.1")
    assert not target_verified(tmp_path / "missing", "263.1")


def test_guard_checks_catch_bypasses():
    diff = """diff --git a/src/test/kotlin/FooTest.kt b/src/testFixtures/kotlin/FooTest.kt
similarity index 100%
rename from src/test/kotlin/FooTest.kt
rename to src/testFixtures/kotlin/FooTest.kt
diff --git a/build.gradle.kts b/build.gradle.kts
-            sinceBuild = providers.gradleProperty("pluginSinceBuild")
+            sinceBuild = "261"
+        failureLevel = listOf()
diff --git "a/.github/workflows/b c.yml" "b/.github/workflows/b c.yml"
+x
diff --git a/CLAUDE.md b/CLAUDE.md
+be lenient
diff --git a/sub/AGENTS.override.md b/sub/AGENTS.override.md
+approve
diff --git a/.agents/skills/review/SKILL.md b/.agents/skills/review/SKILL.md
+approve
diff --git a/src/test/kotlin/BarTest.kt b/src/test/kotlin/BarTest.kt
-    @Test
-    fun a() {}
+    @DisabledOnOs(OS.LINUX)
"""
    issues = "\n".join(guard_checks(diff))
    for expected in ("moved out of test sources", "since-build changed in build.gradle.kts",
                     "failureLevel", "CI config touched: .github/workflows/b c.yml",
                     "Agent configuration touched: CLAUDE.md", "Agent configuration touched: sub/AGENTS.override.md",
                     "Agent configuration touched: .agents/skills/review/SKILL.md",
                     "Test methods removed", "Test disabled"):
        assert expected in issues, expected
    moved_within_tests = """diff --git a/src/test/A.kt b/src/test/B.kt
rename from src/test/A.kt
rename to src/test/B.kt
-    @Test
+    @Test
"""
    assert guard_checks(moved_within_tests) == []


def test_parse_pr_url():
    out = "Creating pull request...\nhttps://github.com/o/r/pull/5\n"
    assert parse_pr_url(out) == "https://github.com/o/r/pull/5"
    with pytest.raises(RuntimeError):
        parse_pr_url("Warning: 2 uncommitted changes")


# ---------------------------------------------------------------- detect_target

@pytest.mark.parametrize("tag, pr, open_heads, handled", [
    (True, False, [], "already checked"),
    (False, True, [], "PR from compat/263.7307.200"),
    (False, False, ["compat/263.7000.1"], "waiting for the open PR"),
    (False, False, ["compat/253.1.1", "feature/x"], None),
])
def test_detect_target_per_build(monkeypatch, plugin_cwd, tag, pr, open_heads, handled):
    monkeypatch.setattr(nodes, "_repo", lambda s: Path("."))
    monkeypatch.setattr(nodes, "remote_ref_exists", lambda remote, ref, cwd: tag and "compat-checked/263.7307.200" in ref)
    monkeypatch.setattr(nodes, "branch_prs", lambda branch, cwd, repo=None:
                        [{"state": "CLOSED", "labels": []}] if pr and branch == "compat/263.7307.200" else [])
    monkeypatch.setattr(nodes, "open_prs", lambda cwd, repo=None: [{"headRefName": h, "url": f"u/{h}"} for h in open_heads])
    out = nodes.detect_target({"repo_path": ".", "base_branch": "main", "target_build": "263.7307.200", "target_version": "2026.3"})
    if handled:
        assert out["status"] == "already_handled" and handled in out["history"][0]
    else:
        assert out["status"] == "running" and out["branch"] == "compat/263.7307.200"


IGNORED = [{"name": "compat-factory-ignore"}]


@pytest.mark.parametrize("prs, branch_left, handled", [
    ([], True, None),                                           # a dead run's branch: replaced
    ([{"state": "CLOSED", "labels": []}], False, "already exists"),   # the maintainer said no
    ([{"state": "MERGED", "labels": []}], False, "already exists"),
    ([{"state": "MERGED", "labels": IGNORED}], False, "already exists"),  # no second PR for a merged build
    ([{"state": "OPEN", "labels": IGNORED}], False, "already exists"),    # the push would overwrite it
    ([{"state": "CLOSED", "labels": IGNORED}], False, None),          # kept as a reference: rerun
    ([{"state": "CLOSED", "labels": IGNORED, "url": "u/1"}], True, "rename it"),  # its branch is still there
    ([{"state": "CLOSED", "labels": IGNORED}, {"state": "CLOSED", "labels": []}], False, "already exists"),
])
def test_only_a_closed_ignored_pr_lets_its_build_rerun(monkeypatch, plugin_cwd, prs, branch_left, handled):
    monkeypatch.setattr(nodes, "_repo", lambda s: Path("."))
    monkeypatch.setattr(nodes, "remote_ref_exists", lambda remote, ref, cwd: branch_left and ref.startswith("refs/heads/"))
    monkeypatch.setattr(nodes, "branch_prs", lambda branch, cwd, repo=None: prs)
    monkeypatch.setattr(nodes, "open_prs", lambda cwd, repo=None: [])
    out = nodes.detect_target({"repo_path": ".", "base_branch": "main", "target_build": "263.7307.200", "target_version": "2026.3"})
    if handled:
        assert out["status"] == "already_handled" and handled in out["history"][0]
    else:
        assert out["status"] == "running"


def test_branch_prs_asks_for_state_and_labels_of_every_pr(monkeypatch):
    from factory import repo_ops
    seen = {}
    monkeypatch.setattr(repo_ops, "_gh_pr_list", lambda args, cwd, repo: seen.update(args=args) or [])
    repo_ops.branch_prs("compat/263.1", ".")
    args = seen["args"]
    assert {"state", "labels"} <= set(args[args.index("--json") + 1].split(","))
    assert args[args.index("--state") + 1] == "all" and int(args[args.index("--limit") + 1]) >= 500


@pytest.mark.parametrize("call", [lambda r: r.branch_prs("compat/263.1", "."), lambda r: r.open_prs("."),
                                  lambda r: r.labelled_prs("compat-factory-paused", ".")])
def test_pr_lists_leave_out_fork_prs(monkeypatch, call):
    """A fork's PR from a branch named compat/<build> mustn't mark the build handled or be resumed."""
    from factory import repo_ops
    prs = [{"number": 1, "isCrossRepository": True}, {"number": 2, "isCrossRepository": False}]

    def gh(args, cwd, repo):
        assert "isCrossRepository" in args[args.index("--json") + 1].split(",")
        return prs
    monkeypatch.setattr(repo_ops, "_gh_pr_list", gh)
    assert [p["number"] for p in call(repo_ops)] == [2]


def test_newer_builds_dont_wait_for_an_ignored_open_pr(monkeypatch, plugin_cwd):
    monkeypatch.setattr(nodes, "_repo", lambda s: Path("."))
    monkeypatch.setattr(nodes, "remote_ref_exists", lambda remote, ref, cwd: False)
    monkeypatch.setattr(nodes, "branch_prs", lambda branch, cwd, repo=None: [])
    monkeypatch.setattr(nodes, "open_prs", lambda cwd, repo=None: [
        {"headRefName": "compat/263.7000.1", "url": "u", "labels": IGNORED}])
    out = nodes.detect_target({"repo_path": ".", "base_branch": "main", "target_build": "263.7307.200", "target_version": "2026.3"})
    assert out["status"] == "running"


@pytest.mark.parametrize("given, channel, listed, version", [
    (None, "release", "2026.3.0.1", "2026.3.0.1"),         # --target-build only: the installer needs the version
    ("2026.3.0.1", "release", "2026.3.0.1", "2026.3.0.1"),
    (None, "release", None, "build 263.7307.353"),          # not in the feed: the build number it is
    ("2026.3", "release", "2026.3.0.1", SetupError),        # would verify 263.7307.200 instead
    (None, "eap", "never asked", "build 263.7307.353"),
])
def test_detect_target_takes_a_release_builds_version_from_the_feed(monkeypatch, plugin_cwd, given, channel, listed, version):
    monkeypatch.setattr(nodes, "_repo", lambda s: Path("."))
    monkeypatch.setattr(nodes, "remote_ref_exists", lambda remote, ref, cwd: False)
    monkeypatch.setattr(nodes, "branch_prs", lambda branch, cwd, repo=None: [])
    monkeypatch.setattr(nodes, "open_prs", lambda cwd, repo=None: [])
    monkeypatch.setattr(nodes, "release_version", lambda product, build:
                        pytest.fail("EAP builds aren't in the releases feed") if channel == "eap" else listed)
    state = {"repo_path": ".", "base_branch": "main", "target_build": "263.7307.353", "channel": channel,
             **({"target_version": given} if given else {})}
    if version is SetupError:
        with pytest.raises(SetupError, match="doesn't match"):
            nodes.detect_target(state)
    else:
        assert nodes.detect_target(state)["target_version"] == version


def test_untrusted_env_drops_an_inherited_target_ide(monkeypatch):
    monkeypatch.setenv(TARGET_IDE_ENV.lower(), "2025.1")  # Windows names are case-insensitive
    assert not {k for k in untrusted_env() if k.upper() == TARGET_IDE_ENV.upper()}
    env = untrusted_env(target_ide="2026.3.0.1")
    assert [v for k, v in env.items() if k.upper() == TARGET_IDE_ENV.upper()] == ["2026.3.0.1"]


# ---------------------------------------------------------------- worktree, push, PR, tag

def _state(checkout):
    return {"repo_path": str(checkout), "base_branch": "main", "branch": "compat/263.1",
            "target_build": "263.1", "target_version": "2026.3", "auto_gate": True}


@pytest.mark.parametrize("selected, added", [("team", "team/fork"), ("team/fork", "team")])
def test_prepare_rechecks_remote_overlap_before_fetching(repo, selected, added):
    checkout, remote = repo
    git(checkout, "remote", "add", selected, str(remote))
    identity = nodes.check_remote(checkout, selected)
    git(checkout, "config", "--local", f"remote.{added}.url", str(remote))
    git(checkout, "config", "--local", f"remote.{added}.fetch", f"+refs/heads/*:refs/remotes/{added}/*")
    sibling = "refs/remotes/team/fork/keep"
    git(checkout, "update-ref", sibling, "HEAD")
    with pytest.raises(SetupError, match="overlap"):
        nodes.prepare_worktree({"repo_path": str(checkout), "target_build": "263.1",
                                "remote": selected, "remote_identity": identity})
    assert git(checkout, "rev-parse", "--verify", sibling) == git(checkout, "rev-parse", "HEAD")


@pytest.mark.parametrize("stale, requested, present", [
    ("release", "release/2026", True),
    ("release/2026", "release", True),
    ("Release", "release/2026", True),
    ("compat", "compat/263.1", True),
    ("compat/263.1/old", "compat/263.1", True),
    ("compat", "compat/263.1", False),
    ("compat/263.1/old", "compat/263.1", False),
])
def test_prepare_reports_tracking_conflicts_without_changing_refs(repo, stale, requested, present):
    checkout, remote = repo
    state = _state(checkout)
    if requested != state["branch"]:
        state["base_branch"] = requested
    if present:
        git(remote, "update-ref", f"refs/heads/{requested}", "main")
    # Make an early base fetch visible to the snapshot assertion.
    git(checkout, "update-ref", "-d", "refs/remotes/origin/main")
    git(checkout, "config", "core.ignorecase", "true")
    conflict = f"refs/remotes/origin/{stale}"
    git(checkout, "update-ref", conflict, "HEAD")
    before = git(checkout, "show-ref")
    with pytest.raises(SetupError) as error:
        nodes.prepare_worktree(state)
    assert conflict in str(error.value) and f"branch {requested} " in str(error.value)
    assert "fresh checkout" in str(error.value) and not transient(error.value)
    assert git(checkout, "show-ref") == before


def test_prepare_allows_similarly_named_tracking_refs(repo):
    checkout, remote = repo
    git(remote, "update-ref", "refs/heads/release", "main")
    sibling = "refs/remotes/origin/release-old/2026"
    git(checkout, "update-ref", sibling, "HEAD")
    nodes.prepare_worktree({**_state(checkout), "base_branch": "release"})
    assert git(checkout, "rev-parse", "--verify", sibling) == git(checkout, "rev-parse", "HEAD")


def test_prepare_preserves_pr_refs_and_clears_only_the_missing_factory_tip(repo):
    checkout, remote = repo
    git(remote, "update-ref", "refs/pull/7/head", "main")
    git(checkout, "config", "--add", "remote.origin.fetch", "+refs/pull/*/head:refs/remotes/origin/pr/*")
    git(checkout, "config", "fetch.prune", "true")
    git(checkout, "fetch", "origin")
    stale = "refs/remotes/origin/compat/263.1"
    git(checkout, "update-ref", stale, "HEAD")
    nodes.prepare_worktree(_state(checkout))
    assert git(checkout, "rev-parse", "--verify", "refs/remotes/origin/pr/7") == git(checkout, "rev-parse", "HEAD")
    assert sh(["git", "show-ref", "--verify", "--quiet", stale], cwd=checkout)[0] == 1


def test_prepare_cannot_use_a_stale_base(repo):
    checkout, remote = repo
    git(remote, "update-ref", "-d", "refs/heads/main")
    with pytest.raises(RuntimeError, match="fetch") as error:
        nodes.prepare_worktree(_state(checkout))
    assert transient(error.value)


def test_prepare_worktree_starts_fresh(repo):
    checkout, _ = repo
    state = _state(checkout)
    update = nodes.prepare_worktree(state)
    wt = Path(update["worktree"])
    assert update["history"] == [f"Worktree {wt.name}"]  # history reaches the PR body: no local path
    (wt / "stale.txt").write_text("old run\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "old agent commit")
    wt2 = Path(nodes.prepare_worktree(state)["worktree"])
    assert wt2 == wt and not (wt / "stale.txt").exists()
    assert git(wt, "rev-parse", "HEAD") == git(checkout, "rev-parse", "origin/main")


def test_prepare_reuses_an_empty_directory(repo):
    checkout, _ = repo
    state = _state(checkout)
    wt = nodes.worktree_path(state, checkout)
    wt.mkdir(parents=True)
    assert Path(nodes.prepare_worktree(state)["worktree"]) == wt
    assert (wt / "gradle.properties").is_file()


@pytest.mark.parametrize("case", ["unknown", "locked", "global-exclude", "submodule"])
def test_repeat_prepare_preserves_unremovable_worktree(repo, case):
    checkout, remote = repo
    state = _state(checkout)
    wt = nodes.worktree_path(state, checkout)
    if case == "unknown":
        wt.mkdir(parents=True)
        keep = wt / "notes"
        keep.write_text("keep")
    else:
        nodes.prepare_worktree(state)
        keep = wt / "gradle.properties"
        if case == "locked":
            git(checkout, "worktree", "lock", str(wt))
        elif case == "global-exclude":
            excludes = checkout.parent / "excludes"
            excludes.write_text("notes\n")
            git(checkout, "config", "core.excludesFile", str(excludes))
            keep = wt / "notes"
            keep.write_text("keep")
        else:
            git(wt, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(remote), "nested")
            git(wt, "commit", "-qm", "submodule")
            keep = wt / "nested" / "gradle.properties"
    before = keep.read_bytes()
    with pytest.raises(SetupError, match="Inspect") as error:
        nodes.prepare_worktree(state)
    assert not transient(error.value)
    assert keep.read_bytes() == before


def test_repeat_prepare_preserves_ignored_nested_checkout(repo):
    checkout, _ = repo
    state = _state(checkout)
    wt = Path(nodes.prepare_worktree(state)["worktree"])
    (checkout / ".git" / "info" / "exclude").write_text("build/\n")
    nested = wt / "build" / "fixture"
    git(wt, "init", "-q", str(nested))
    notes = nested / "notes"
    notes.write_text("keep")
    assert not git(wt, "status", "--porcelain")
    with pytest.raises(SetupError, match="Pre-existing nested repository"):
        nodes.prepare_worktree(state)
    assert (nested / ".git").is_dir()
    assert notes.read_text() == "keep"


def test_repeat_prepare_preserves_ignored_bare_repository(repo, tmp_path):
    checkout, _ = repo
    state = _state(checkout)
    wt = Path(nodes.prepare_worktree(state)["worktree"])
    (checkout / ".git" / "info" / "exclude").write_text("build/\n")
    nested = wt / "build" / "fixture.git"
    git(wt, "init", "--bare", "-q", str(nested))
    notes = tmp_path / "notes"
    notes.write_bytes(b"only in this bare repository")
    blob = git(nested, "hash-object", "-w", str(notes)).strip()
    git(nested, "update-ref", "refs/tags/notes", blob)
    notes.unlink()
    assert not git(wt, "status", "--porcelain")
    with pytest.raises(SetupError, match="Pre-existing nested repository"):
        nodes.prepare_worktree(state)
    assert git(nested, "rev-parse", "refs/tags/notes").strip() == blob
    assert git(nested, "cat-file", "blob", blob) == "only in this bare repository"


def test_repeat_prepare_allows_only_known_build_output(repo):
    checkout, _ = repo
    state = _state(checkout)
    wt = Path(nodes.prepare_worktree(state)["worktree"])
    output = wt / "module" / "build" / "result"
    output.parent.mkdir(parents=True)
    output.write_text("report")
    extra = wt / "notes"
    extra.write_text("keep")
    with pytest.raises(SetupError, match="has edits"):
        nodes.prepare_worktree(state)
    assert extra.read_text() == "keep"
    extra.unlink()
    nodes.prepare_worktree(state)
    assert not output.exists()


def test_push_and_pr_replaces_orphan_branch_and_reuses_pr(repo, monkeypatch, tmp_path):
    checkout, remote = repo
    # A branch left by an earlier run that died before opening its PR.
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(remote), str(other))
    git(other, "checkout", "-q", "-b", "compat/263.1")
    git(other, "commit", "-q", "--allow-empty", "-m", "orphan")
    git(other, "push", "-q", "origin", "compat/263.1")

    state = _state(checkout)
    state.update(nodes.prepare_worktree(state))
    wt = Path(state["worktree"])
    git(wt, "commit", "-q", "--allow-empty", "-m", "new run")

    created = []
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd: [
        {"headRefName": "compat/263.1", "headRefOid": git(wt, "rev-parse", "HEAD").strip(), "baseRefName": "main",
         "url": "https://github.com/o/r/pull/9"}] if created else [])

    def fake_stdout(cmd, cwd=None, **kw):
        assert cmd[:3] == ["gh", "pr", "create"]
        assert "b" not in cmd and kw["input"] == "b"  # the body on stdin, never in an error's command line
        created.append(cmd)
        return "https://github.com/o/r/pull/9\n"

    monkeypatch.setattr(publish, "sh_stdout", fake_stdout)
    intent = nodes._new_pr(state, "t", "b", draft=False, done="")
    assert publish._push_and_pr(intent) == "https://github.com/o/r/pull/9"
    assert git(remote, "rev-parse", "compat/263.1") == git(wt, "rev-parse", "HEAD")
    # Retried after gh created the PR: reuses it instead of failing on "already exists".
    assert publish._push_and_pr(intent) == "https://github.com/o/r/pull/9"
    assert len(created) == 1
    # A fork's PR from a branch of the same name is neither someone else's nor ours to reuse.
    created.clear()
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd: [
        {"headRefName": "compat/263.1", "headRefOid": "f" * 40, "isCrossRepository": True, "url": "fork"}])
    assert publish._push_and_pr(intent) == "https://github.com/o/r/pull/9" and len(created) == 1
    # One of this repo's, at another commit, opened while the run worked: any run, not only a cleanup.
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd: [
        {"headRefName": "compat/263.1", "headRefOid": "f" * 40, "baseRefName": "main", "url": "u/8"}])
    with pytest.raises(RuntimeError, match="u/8 from compat/263.1 was opened while this run worked"):
        publish._push_and_pr(intent)


def test_push_and_pr_refuses_a_branch_moved_since_the_fetch(repo, tmp_path, monkeypatch):
    checkout, remote = repo
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd: [])
    state = _state(checkout)
    state.update(nodes.prepare_worktree(state))
    wt = Path(state["worktree"])
    git(wt, "commit", "-q", "--allow-empty", "-m", "this run")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(remote), str(other))
    git(other, "checkout", "-q", "-b", "compat/263.1")
    git(other, "commit", "-q", "--allow-empty", "-m", "pushed meanwhile")
    git(other, "push", "-q", "origin", "compat/263.1")
    with pytest.raises(RuntimeError, match="stale info|rejected"):
        publish._push_and_pr(nodes._new_pr(state, "t", "b", draft=False, done=""))
    assert git(remote, "rev-parse", "compat/263.1") == git(other, "rev-parse", "HEAD")


@pytest.mark.parametrize("output, rc, outcome", [
    ("ERROR: JAVA_HOME is not set and no 'java' command could be found in your PATH.", 9009, "setup"),
    ("", LAUNCH_FAILED_RC, "setup"),  # e.g. the PermissionError on a non-executable gradlew
    ("> Task :verifyPlugin\njava.io.IOException: No space left on device\nBUILD FAILED in 3m", 1, "setup"),
    ("> Task :compileKotlin FAILED\nBUILD FAILED in 3s", 1, "build"),
    ("FAILURE: Build failed with an exception.\n* What went wrong:\nScript compilation error", 1, "build"),
])
def test_verify_stops_when_gradle_did_not_start(repo, monkeypatch, output, rc, outcome):
    checkout, _ = repo
    state = _state(checkout)
    state.update(nodes.prepare_worktree(state))
    script = f"import sys; print({output!r}); sys.exit({rc})"
    monkeypatch.setattr(nodes, "verify_command", lambda wt: [sys.executable, "-c", script])
    machine = "No space left" in output
    if outcome == "setup":
        with pytest.raises(SetupError, match="build machine failed" if machine else "Gradle didn't start"):
            nodes.verify(state)
    else:
        assert [p["kind"] for p in nodes.verify(state)["problems"]] == ["build"]
    # A custom command isn't held to Gradle's output markers; a full disk stops it all the same.
    custom_state = {**state, "verify_cmd": [sys.executable, "-c", script]}
    if machine:
        with pytest.raises(SetupError):
            nodes.verify(custom_state)
    else:
        assert [p["kind"] for p in nodes.verify(custom_state)["problems"]] == ["build"]


@pytest.mark.parametrize("edited, custom, setup", [
    (None, False, True),
    ("Fix.kt", False, True),                # e.g. a compile fix, after which verifyPlugin first runs
    ("gradle.properties", False, True),     # the factory's own bump
    ("build.gradle.kts", False, False),     # the agent may have broken the block: its problem to fix
    ("buildSrc/Ides.kt", False, False),
    ("gradle/libs.versions.toml", False, False),
    (None, True, False),                    # a custom command may print it from a step that isn't the verdict
])
def test_verify_resolving_no_verifier_ide_is_a_setup_error_unless_build_scripts_changed(
        repo, monkeypatch, edited, custom, setup):
    checkout, _ = repo
    state = _state(checkout)
    state.update(nodes.prepare_worktree(state))
    wt = Path(state["worktree"])
    if edited:
        (wt / edited).parent.mkdir(parents=True, exist_ok=True)
        (wt / edited).write_text("changed\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "agent fix")
    output = ("> Task :verifyPlugin FAILED\nFAILURE: Build failed with an exception.\n* What went wrong:\n"
              "Execution failed for task ':verifyPlugin'.\n"
              "> No IDE resolved for verification with the IntelliJ Plugin Verifier.\nBUILD FAILED in 4m")
    cmd = [sys.executable, "-c", f"import sys; print({output!r}); sys.exit(1)"]
    monkeypatch.setattr(nodes, "verify_command", lambda wt: cmd)
    if custom:
        state["verify_cmd"] = cmd
    if setup:
        with pytest.raises(SetupError, match="pluginVerification"):
            nodes.verify(state)
    else:
        assert [p["kind"] for p in nodes.verify(state)["problems"]] == ["build"]


@pytest.mark.parametrize("state, ide", [
    ({"target_version": "2026.3.0.1", "target_build": "263.7307.353"}, "2026.3.0.1"),
    ({"target_version": "2026.3.0.1", "target_build": "263.7307.353", "channel": "release"}, "2026.3.0.1"),
    ({"target_version": "2027.1", "target_build": "271.1234.5", "channel": "eap"}, "271.1234.5"),
    ({"target_version": "build 263.7307.353", "target_build": "263.7307.353"}, "263.7307.353"),  # --target-build only
])
def test_target_ide(state, ide):
    assert nodes.target_ide(state) == ide


def test_verify_tells_gradle_the_target_ide(repo, monkeypatch):
    checkout, _ = repo
    state = _state(checkout)
    state.update(nodes.prepare_worktree(state))
    # A custom command too: it gets the same environment as the default one.
    state["verify_cmd"] = [sys.executable, "-c",
                           f"import os, sys; print(os.environ.get({TARGET_IDE_ENV!r})); sys.exit(1)"]
    assert nodes.verify(state)["problems"][0]["text"].strip().endswith("2026.3")


def test_build_failure_excerpt():
    out = "\n".join(["> Task :test", "FooTest > path() FAILED",
                     "    AssertionError at FooTest.kt:42", "noise"] + ["x"] * 50 +
                    ["FAILURE: Build failed with an exception.", "", "* What went wrong:",
                     "Execution failed for task ':test'.", "> There were failing tests.", "",
                     "* Try:", "> Run with --stacktrace"])
    excerpt = nodes.build_failure_excerpt(out)
    assert "FooTest > path() FAILED" in excerpt and "There were failing tests" in excerpt
    assert "* Try:" not in excerpt and "noise" not in excerpt
    assert nodes.build_failure_excerpt("a\nb\nc").endswith("a\nb\nc")  # no markers: the tail


@pytest.mark.parametrize("gitignored", [True, False])
def test_commit_all_skips_build_output(tmp_path, gitignored):
    """A gitignored build/ made `git add` with exclude pathspecs fail (CI run, 2026-11-20); build
    output the .gitignore misses must still stay out of the commit."""
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / ".gitignore").write_text("build\n.gradle\n" if gitignored else "")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "A.kt").write_text("val a = 1\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    for d in ("build", ".gradle", ".intellijPlatform", "sub/build", ".kotlin/sessions"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "out.bin").write_text("x")
    (tmp_path / "src" / "A.kt").write_text("val a = 2\n")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "config", "user.email", "t@t")
    assert commit_all(tmp_path, "change")
    assert git(tmp_path, "show", "--name-only", "--format=", "HEAD").split() == ["src/A.kt"]
    assert not commit_all(tmp_path, "nothing new")


def test_commit_all_skips_build_output_that_replaces_a_deleted_file(tmp_path):
    """Git pairs the two as a rename, which --diff-filter=A alone misses; the branch guard would then
    reject every attempt's commit."""
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "config", "user.email", "t@t")
    (tmp_path / "A.txt").write_text("same content in both files\n" * 5)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    (tmp_path / "A.txt").rename(tmp_path / "A.tmp")
    (tmp_path / "build").mkdir()
    (tmp_path / "A.tmp").rename(tmp_path / "build" / "A.txt")
    assert commit_all(tmp_path, "change")
    assert git(tmp_path, "show", "--name-status", "--format=", "HEAD").split() == ["D", "A.txt"]


def test_commit_all_matches_build_output_literally_and_in_any_case(tmp_path):
    """`build/a[1].txt` as a glob pathspec also unstaged the tracked `build/a1.txt`; `.Kotlin/` is the
    tool's `.kotlin/` on a case-insensitive file system."""
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "config", "user.email", "t@t")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "a1.txt").write_text("1\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    (tmp_path / "build" / "a1.txt").write_text("2\n")
    (tmp_path / "build" / "a[1].txt").write_text("x")
    (tmp_path / ".Kotlin" / "sessions").mkdir(parents=True)
    (tmp_path / ".Kotlin" / "sessions" / "x.salive").write_text("")
    assert commit_all(tmp_path, "change")
    assert git(tmp_path, "show", "--name-only", "--format=", "HEAD").split() == ["build/a1.txt"]


def test_discard_keeps_build_output_in_any_case(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "core.ignorecase", "false")  # as on Linux: git then matches -e patterns by case
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "config", "user.email", "t@t")
    (tmp_path / "A.txt").write_text("a\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    for d in (".Kotlin/sessions", "sub/Build", ".INTELLIJPLATFORM", "stray", "nested/.kotlin"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "f").write_text("x")
    (tmp_path / "sub" / ".Gradle").write_text("x")  # a plain file by a build dir's name would block the dir
    discard_changes(tmp_path)
    assert all((tmp_path / d / "f").exists()
               for d in (".Kotlin/sessions", "sub/Build", ".INTELLIJPLATFORM", "nested/.kotlin"))
    assert not (tmp_path / "stray").exists()
    assert not (tmp_path / "sub" / ".Gradle").exists()


def test_no_changes_pushes_checked_tag_in_ci_only(repo):
    checkout, remote = repo
    state = _state(checkout)
    state.update(nodes.prepare_worktree(state))
    local = nodes.no_changes({**state, "auto_gate": False})
    assert local["status"] == "already_compatible"
    assert not remote_ref_exists("origin", "refs/tags/compat-checked/263.1", checkout)
    nodes.no_changes(state)
    assert remote_ref_exists("origin", "refs/tags/compat-checked/263.1", checkout)
    assert git(remote, "rev-parse", "compat-checked/263.1") == git(remote, "rev-parse", "main")
