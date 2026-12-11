"""gh calls target origin's repository, also in a fork's clone, where gh's own resolution picks the parent
(docs/design.md, "Agent code runs without publish rights"). Real git; gh is stubbed."""
import os
import sys

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

import run
from factory import nodes, publish, repo_ops
from factory.graph import build_graph
from factory.repo_ops import SetupError, check_origin, github_repo, sh

TOKEN = "ghs_s3cretTokenValue1234"


def git(cwd, *args):
    return sh(["git", *args], cwd=cwd, check=True)[1].strip()


def clone(tmp_path, origin="https://github.com/a/fork.git"):
    """A clone as `gh repo fork` leaves it: origin the fork, upstream the parent marked gh-resolved=base."""
    repo = tmp_path / "plugin"
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "remote", "add", "origin", origin)
    git(repo, "remote", "add", "upstream", "https://github.com/b/parent.git")
    git(repo, "config", "remote.upstream.gh-resolved", "base")
    return repo


@pytest.fixture
def fork(tmp_path):
    return clone(tmp_path)


@pytest.fixture
def gh(monkeypatch):
    """Records each gh call's command and its GH_REPO and GH_HOST (None: not set for it); git runs for real."""
    calls, real = [], repo_ops.run

    def fake(cmd, cwd=None, timeout=3600, input=None, env=None):
        if cmd[0] != "gh":
            return real(cmd, cwd, timeout, input, env)
        calls.append((cmd[1:], (env or {}).get("GH_REPO"), (env or {}).get("GH_HOST")))
        if cmd[1:3] == ["pr", "create"]:
            return 0, "https://github.com/a/fork/pull/1\n", ""
        if cmd[1:3] == ["repo", "view"]:
            return 0, "main\n", ""
        if cmd[1:3] == ["pr", "view"]:
            return 0, "{}", ""
        return 0, "[]", ""

    monkeypatch.setattr(repo_ops, "run", fake)
    monkeypatch.setattr(publish, "run", fake)
    return calls


def test_gh_calls_target_the_fork_not_its_parent(fork, gh, monkeypatch):
    monkeypatch.setenv("GH_HOST", "example.invalid")
    assert repo_ops.default_branch(fork) == "main"  # prepare's lookup without --base
    repo_ops.pr_view(3, fork)
    repo_ops.comments_text(3, fork)
    repo_ops.update_pr(3, fork, title="t")
    repo_ops.remove_label(3, fork, "x")
    out = nodes.detect_target({"repo_path": str(fork), "target_build": "263.1", "target_version": "2026.3",
                               "also_fix": ["deprecated"]})
    assert out["status"] == "running"
    monkeypatch.setattr(publish, "sh", lambda *a, **k: (0, ""))  # the push
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd: [])
    intent = publish.Intent(kind="pr", worktree=str(fork), done="", sha="a" * 40, branch="compat/263.1",
                            base="main", title="t", body="b")
    assert publish._push_and_pr(intent) == "https://github.com/a/fork/pull/1"
    assert [c[:2] for c, _, _ in gh] == [["repo", "view"], ["pr", "view"], ["api", "--paginate"], ["api", "-X"],
                                         ["api", "-X"], ["pr", "list"], ["pr", "create"]]
    assert {(name, host) for _, name, host in gh} == {("a/fork", "github.com")}
    assert os.environ["GH_HOST"] == "example.invalid" and "GH_REPO" not in os.environ  # pinned per call only


def test_an_explicit_repo_reaches_gh_unpinned(fork, gh):
    repo_ops.open_prs(None, "https://github.com/c/other")
    [(cmd, name, host)] = gh
    assert cmd[-2:] == ["--repo", "https://github.com/c/other"] and (name, host) == (None, None)


@pytest.mark.parametrize("pinned", ["a/fork", " A/Fork ", "github.com/a/fork", "https://github.com/a/fork.git",
                                    "", "  "])
def test_an_inherited_gh_repo_naming_origin_is_normalized(fork, gh, monkeypatch, pinned):
    monkeypatch.setenv("GH_REPO", pinned)
    check_origin(fork)
    repo_ops.pr_view(3, fork)
    assert [name for _, name, _ in gh] == ["a/fork"]


def test_off_github_origin_is_left_to_gh_and_its_gh_repo(tmp_path, gh, monkeypatch):
    """GHES: gh finds the repository from GH_REPO, as before the pin (github.com only)."""
    repo = clone(tmp_path, "https://github.company.com/o/r.git")
    monkeypatch.setenv("GH_REPO", "github.company.com/o/r")
    check_origin(repo)
    repo_ops.pr_view(3, repo)
    assert [(name, host) for _, name, host in gh] == [(None, None)]


def test_user_info_in_origin_is_read_and_never_printed(tmp_path, gh, monkeypatch):
    repo = clone(tmp_path, f"https://x-access-token:{TOKEN}@github.com/a/fork.git")
    repo_ops.pr_view(3, repo)
    assert gh[0][1] == "a/fork"
    monkeypatch.setenv("GH_REPO", f"https://x:{TOKEN}@github.com/b/parent")
    with pytest.raises(SetupError, match=r"GH_REPO is https://github.com/b/parent, .*origin \(a/fork\)") as e:
        check_origin(repo)
    assert TOKEN not in str(e.value)
    monkeypatch.delenv("GH_REPO")
    git(repo, "config", "remote.origin.pushurl", f"https://u:{TOKEN}@github.com/b/parent.git")
    with pytest.raises(SetupError, match="pushes to https://github.com/b/parent.git") as e:
        check_origin(repo)
    assert TOKEN not in str(e.value)


@pytest.mark.parametrize("origin", ["https://www.github.com/a/fork.git", "ssh://git@ssh.github.com:443/a/fork.git",
                                    "git@SSH.GitHub.com:a/fork.git"])
def test_a_github_host_alias_is_pinned(tmp_path, gh, origin):
    repo = clone(tmp_path, origin)
    check_origin(repo)
    repo_ops.pr_view(3, repo)
    assert [(name, host) for _, name, host in gh] == [("a/fork", "github.com")]


@pytest.mark.parametrize("origin", ["github.com/o/r", "git@github.com/a/fork.git"])
def test_a_relative_path_naming_github_is_not_a_github_url(tmp_path, gh, origin):
    repo = clone(tmp_path, origin)
    check_origin(repo)
    repo_ops.pr_view(3, repo)
    assert [(name, host) for _, name, host in gh] == [(None, None)]


@pytest.mark.parametrize("origin", ["https://github.com/a", "https://www.github.com/a",
                                    "ssh://git@ssh.github.com:443/a", "git@github.com:a"])
def test_an_unreadable_github_origin_fails_closed(tmp_path, gh, origin):
    repo = clone(tmp_path, origin)
    for call in (lambda: check_origin(repo), lambda: repo_ops.pr_view(3, repo)):
        with pytest.raises(SetupError, match="names no owner/repository") as e:
            call()
        assert TOKEN not in str(e.value)
    assert gh == []


@pytest.mark.parametrize("userinfo", ["u:TOKEN", "u:TO@KEN"])  # git takes a raw "@" in a password
@pytest.mark.parametrize("path", ["a/b/c", "a"])
def test_a_github_origin_with_a_password_fails_closed_without_printing_it(tmp_path, userinfo, path):
    repo = clone(tmp_path, f"https://{userinfo}@github.com/{path}")
    with pytest.raises(SetupError) as e:
        check_origin(repo)
    assert str(e.value) == f"origin's URL https://github.com/{path} is on github.com, but names no owner/repository."


@pytest.mark.parametrize("userinfo", ["u:TOKEN", "u:TO@KEN"])
def test_a_github_origin_with_a_password_is_pinned(tmp_path, gh, userinfo):
    repo = clone(tmp_path, f"https://{userinfo}@github.com/a/fork.git")
    check_origin(repo)
    repo_ops.pr_view(3, repo)
    assert [name for _, name, _ in gh] == ["a/fork"]


def test_check_origin_refuses_another_gh_repo(fork, monkeypatch):
    monkeypatch.setenv("GH_REPO", "b/parent")
    message = "GH_REPO is b/parent, but the run pushes to origin (a/fork); unset GH_REPO or set it to a/fork."
    with pytest.raises(SetupError) as e:
        check_origin(fork)
    assert str(e.value) == message
    # From the CLI, before any GitHub call (run.py's own binding of detect_target).
    monkeypatch.setattr(run, "detect_target", lambda s: pytest.fail("ran"))
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", "--repo", str(fork)])
    with pytest.raises(SetupError) as e:
        run.main()
    assert str(e.value) == message


def test_the_graphs_first_node_checks_too(fork, monkeypatch):
    """`langgraph dev` runs the graph without run.py."""
    monkeypatch.setenv("GH_REPO", "b/parent")
    monkeypatch.setattr(nodes, "_detect", lambda s: pytest.fail("ran"))
    with pytest.raises(SetupError, match="GH_REPO is b/parent"):
        nodes.detect_target({"repo_path": str(fork)})


def test_resume_refuses_a_gh_repo_naming_another_repository(fork, tmp_path, monkeypatch):
    db = str(tmp_path / "f.sqlite")
    config = {"configurable": {"thread_id": "t"}}
    with SqliteSaver.from_conn_string(db) as saver:
        build_graph().compile(checkpointer=saver).update_state(config, {"repo_path": str(fork)},
                                                               as_node="detect_target")
    monkeypatch.setenv("GH_REPO", "b/parent")
    monkeypatch.setattr(run, "drive", lambda *a, **k: pytest.fail("resumed"))
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", db, "resume", "--thread", "t", "--action", "approve"])
    with pytest.raises(SetupError, match="GH_REPO is b/parent"):
        run.main()


@pytest.mark.parametrize("push", ["git@github.com:a/fork.git", "ssh://git@github.com:22/A/fork",
                                  f"https://u:{TOKEN}@github.com/a/fork.git"])
def test_check_origin_accepts_a_push_url_to_the_same_repository(fork, push):
    git(fork, "config", "remote.origin.pushurl", push)
    check_origin(fork)


@pytest.mark.parametrize("push", ["https://github.com/b/parent.git", "a/fork", "github.com/a/fork.git",
                                  "/some dir/fork.git"])
def test_check_origin_refuses_a_push_url_to_another_repository(fork, push):
    """git reads `a/fork` and `github.com/a/fork.git` as local paths; a path may hold spaces."""
    git(fork, "config", "remote.origin.pushurl", push)
    with pytest.raises(SetupError, match=f"origin pushes to {push} but fetches from a/fork"):
        check_origin(fork)


def test_no_origin_is_left_to_the_run(tmp_path, gh):
    git(tmp_path, "init", "-q", str(tmp_path / "r"))
    check_origin(tmp_path / "r")
    repo_ops.pr_view(3, tmp_path / "r")
    assert [(name, host) for _, name, host in gh] == [(None, None)]


def test_a_failed_origin_lookup_is_not_read_as_no_origin(fork, tmp_path, monkeypatch):
    with pytest.raises(SetupError, match="reading origin's URL .* failed \\(128\\)"):
        check_origin(tmp_path)  # not a repository
    monkeypatch.setattr(repo_ops, "run", lambda cmd, **k: (repo_ops.TIMEOUT_RC, "", "[timed out]"))
    with pytest.raises(SetupError, match="failed"):
        check_origin(fork)
    with pytest.raises(RuntimeError, match="failed") as e:  # mid-run: the graph's retry takes it
        repo_ops.gh_env(fork)
    assert not isinstance(e.value, SetupError)


def test_resume_of_an_unknown_thread_is_a_setup_error(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "f.sqlite"), "resume", "--thread", "nope",
                                      "--action", "approve"])
    with pytest.raises(SetupError, match="No run with thread nope"):
        run.main()


@pytest.mark.parametrize("url", [
    "https://github.com/o/r", "https://github.com/o/r.git", "https://github.com/o/r/", " https://github.com/o/r.git\n",
    "ssh://git@github.com/o/r.git", "git@github.com:o/r.git", "git@github.com:o/r", "https://GitHub.com/o/r",
    "http://github.com/o/r", "ssh://git@github.com:22/o/r.git", "https://user@github.com/o/r",
    f"https://x-access-token:{TOKEN}@github.com/o/r.git", "github.com:o/r",
])
def test_github_repo_reads_github_urls(url):
    assert github_repo(url) == "o/r"


@pytest.mark.parametrize("url", [
    "https://notgithub.com/o/r", "https://github.com.evil.com/o/r", "https://evil.com/github.com/o/r",
    "git@github.com/o/r.git", "https://github.com/o", "https://github.com/o/r/pulls", "https://gitlab.com/o/r",
    "/local/remote.git", "", "github.com/o/r", "o/r", "https://github.com@example.com/o/r",
])
def test_github_repo_rejects_other_urls(url):
    assert github_repo(url) == ""


def test_agents_never_see_gh_repo(monkeypatch):
    monkeypatch.setenv("GH_REPO", "a/fork")
    assert "GH_REPO" not in repo_ops.untrusted_env()
