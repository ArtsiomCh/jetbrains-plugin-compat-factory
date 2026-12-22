"""gh calls target the selected repository, also in a fork's clone, where gh's own resolution picks the parent
(docs/design.md, "Agent code runs without publish rights"). Real git; gh is stubbed."""
import os
import sys

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

import run
from factory import nodes, publish, repo_ops, selfeval
from factory.graph import build_graph, transient
from factory.repo_ops import SetupError, check_remote, github_repo, sh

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
        if cmd[1:] == ["api", "repos/{owner}/{repo}", "--jq", ".default_branch // empty"]:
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
    lookup = ["api", "repos/{owner}/{repo}"]
    assert [c[:2] for c, _, _ in gh] == [lookup, ["pr", "view"], ["api", "--paginate"], ["api", "-X"],
                                         ["api", "-X"], lookup, ["pr", "list"], ["pr", "create"]]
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
    check_remote(fork, "origin")
    repo_ops.pr_view(3, fork)
    assert [name for _, name, _ in gh] == ["a/fork"]


def test_off_github_origin_cannot_inherit_a_gh_repo(tmp_path, gh, monkeypatch):
    repo = clone(tmp_path, "https://github.company.com/o/r.git")
    monkeypatch.setenv("GH_REPO", "a/fork")
    with pytest.raises(SetupError, match="github.com"):
        check_remote(repo, "origin")
    with pytest.raises(SetupError, match="github.com"):
        repo_ops.pr_view(3, repo)
    assert gh == []


def test_user_info_in_origin_is_read_and_never_printed(tmp_path, gh, monkeypatch):
    repo = clone(tmp_path, f"https://x-access-token:{TOKEN}@github.com/a/fork.git")
    repo_ops.pr_view(3, repo)
    assert gh[0][1] == "a/fork"
    monkeypatch.setenv("GH_REPO", f"https://x:{TOKEN}@github.com/b/parent")
    with pytest.raises(SetupError, match=r"GH_REPO is https://github.com/b/parent, .*origin \(a/fork\)") as e:
        check_remote(repo, "origin")
    assert TOKEN not in str(e.value)
    monkeypatch.delenv("GH_REPO")
    git(repo, "config", "remote.origin.pushurl", f"https://u:{TOKEN}@github.com/b/parent.git")
    with pytest.raises(SetupError, match="pushes to https://github.com/b/parent.git") as e:
        check_remote(repo, "origin")
    assert TOKEN not in str(e.value)


@pytest.mark.parametrize("origin", ["https://www.github.com/a/fork.git", "ssh://git@ssh.github.com:443/a/fork.git",
                                    "git@SSH.GitHub.com:a/fork.git"])
def test_a_github_host_alias_is_pinned(tmp_path, gh, origin):
    repo = clone(tmp_path, origin)
    check_remote(repo, "origin")
    repo_ops.pr_view(3, repo)
    assert [(name, host) for _, name, host in gh] == [("a/fork", "github.com")]


@pytest.mark.parametrize("origin", ["github.com/o/r", "git@github.com/a/fork.git"])
def test_a_relative_path_naming_github_is_not_a_github_url(tmp_path, gh, origin):
    repo = clone(tmp_path, origin)
    with pytest.raises(SetupError, match="github.com"):
        check_remote(repo, "origin")
    assert gh == []


@pytest.mark.parametrize("origin", ["https://github.com/a", "https://www.github.com/a",
                                    "ssh://git@ssh.github.com:443/a", "git@github.com:a"])
def test_an_unreadable_github_origin_fails_closed(tmp_path, gh, origin):
    repo = clone(tmp_path, origin)
    for call in (lambda: check_remote(repo, "origin"), lambda: repo_ops.pr_view(3, repo)):
        with pytest.raises(SetupError, match="names no owner/repository") as e:
            call()
        assert TOKEN not in str(e.value)
    assert gh == []


@pytest.mark.parametrize("userinfo", ["u:TOKEN", "u:TO@KEN"])  # git takes a raw "@" in a password
@pytest.mark.parametrize("path", ["a/b/c", "a"])
def test_a_github_origin_with_a_password_fails_closed_without_printing_it(tmp_path, userinfo, path):
    repo = clone(tmp_path, f"https://{userinfo}@github.com/{path}")
    with pytest.raises(SetupError) as e:
        check_remote(repo, "origin")
    assert str(e.value) == f"origin's URL https://github.com/{path} is on github.com, but names no owner/repository."


@pytest.mark.parametrize("userinfo", ["u:TOKEN", "u:TO@KEN"])
def test_a_github_origin_with_a_password_is_pinned(tmp_path, gh, userinfo):
    repo = clone(tmp_path, f"https://{userinfo}@github.com/a/fork.git")
    check_remote(repo, "origin")
    repo_ops.pr_view(3, repo)
    assert [name for _, name, _ in gh] == ["a/fork"]


def test_check_remote_refuses_another_gh_repo(fork, monkeypatch):
    monkeypatch.setenv("GH_REPO", "b/parent")
    message = "GH_REPO is b/parent, but the run pushes to origin (a/fork); unset GH_REPO or set it to a/fork."
    with pytest.raises(SetupError) as e:
        check_remote(fork, "origin")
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
def test_check_remote_accepts_a_push_url_to_the_same_repository(fork, push):
    git(fork, "config", "remote.origin.pushurl", push)
    check_remote(fork, "origin")


@pytest.mark.parametrize("push", ["https://github.com/b/parent.git", "a/fork", "github.com/a/fork.git",
                                  "/some dir/fork.git", "https://example.org/a/fork"])
def test_check_remote_refuses_a_push_url_to_another_repository(fork, push):
    """git reads `a/fork` and `github.com/a/fork.git` as local paths; a path may hold spaces."""
    git(fork, "config", "remote.origin.pushurl", push)
    with pytest.raises(SetupError, match=f"origin pushes to {push} but fetches from a/fork"):
        check_remote(fork, "origin")


def test_missing_origin_is_refused_at_setup(tmp_path, gh):
    git(tmp_path, "init", "-q", str(tmp_path / "r"))
    with pytest.raises(SetupError, match="Missing remote"):
        check_remote(tmp_path / "r", "origin")
    with pytest.raises(SetupError, match="github.com"):
        repo_ops.pr_view(3, tmp_path / "r")
    assert gh == []


def test_a_failed_origin_lookup_is_not_read_as_no_origin(fork, tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="reading origin's URL .* failed \\(128\\)"):
        check_remote(tmp_path, "origin")  # not a repository
    monkeypatch.setattr(repo_ops, "run", lambda *a, **k: (repo_ops.TIMEOUT_RC, "", "[timed out]"))
    with pytest.raises(RuntimeError, match="failed") as e:
        check_remote(fork, "origin")
    assert transient(e.value)
    with pytest.raises(RuntimeError) as e:
        nodes.detect_target({"repo_path": str(fork)})
    assert transient(e.value)
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", "--repo", str(fork)])
    with pytest.raises(SetupError):
        run.main()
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
    "ssh://git@github.com:22/o/r.git", "https://user@github.com/o/r",
    f"https://x-access-token:{TOKEN}@github.com/o/r.git", "github.com:o/r",
])
def test_github_repo_reads_github_urls(url):
    assert github_repo(url) == "o/r"


@pytest.mark.parametrize("url", [
    "https://notgithub.com/o/r", "https://github.com.evil.com/o/r", "https://evil.com/github.com/o/r",
    "git@github.com/o/r.git", "https://github.com/o", "https://github.com/o/r/pulls", "https://gitlab.com/o/r",
    "/local/remote.git", "", "github.com/o/r", "o/r", "https://github.com@example.com/o/r", "http://github.com/o/r",
    "https://example.org?@github.com/o/r", "https://example.org#@github.com/o/r", "https://github.com/o/..",
])
def test_github_repo_rejects_other_urls(url):
    assert github_repo(url) == ""


def test_agents_never_see_gh_repo(monkeypatch):
    monkeypatch.setenv("GH_REPO", "a/fork")
    assert "GH_REPO" not in repo_ops.untrusted_env()


def test_remote_selection(fork):
    assert repo_ops.select_remote(fork, None) == "origin"
    assert repo_ops.select_remote(fork, "upstream") == "upstream"
    git(fork, "remote", "rename", "origin", "private")
    for requested in (None, "missing", "--all", "", "https://github.com/o/r"):
        with pytest.raises(SetupError, match="--remote"):
            repo_ops.select_remote(fork, requested)
    git(fork, "remote", "remove", "upstream")
    assert repo_ops.select_remote(fork, None) == "private"


def test_no_remotes_requires_configuration(tmp_path):
    git(tmp_path, "init", "-q")
    with pytest.raises(SetupError, match="Configure a remote first"):
        repo_ops.select_remote(tmp_path, None)


def test_only_overlaps_with_the_selected_remote_are_rejected(fork):
    # Newer Git rejects these existing configurations at remote add time (CI 51063859032).
    for name in ("team", "team/fork", "teammate"):
        git(fork, "config", "--local", f"remote.{name}.url", "https://github.com/a/plugin.git")
        git(fork, "config", "--local", f"remote.{name}.fetch", f"+refs/heads/*:refs/remotes/{name}/*")
    assert repo_ops.select_remote(fork, "teammate") == "teammate"
    assert repo_ops.select_remote(fork, None) == "origin"
    for name in ("team", "team/fork"):
        with pytest.raises(SetupError, match="overlap"):
            repo_ops.select_remote(fork, name)


@pytest.mark.parametrize("other", ["Team/fork", "Team"])
def test_remote_namespace_respects_git_case_sensitivity(fork, other):
    for name in ("team", other, "TeamMate"):
        git(fork, "remote", "add", name, "https://github.com/a/plugin.git")
    git(fork, "config", "core.ignorecase", "true")
    for name in ("team", other):
        with pytest.raises(SetupError, match="overlap"):
            repo_ops.select_remote(fork, name)
    assert repo_ops.select_remote(fork, "TeamMate") == "TeamMate"
    with pytest.raises(SetupError, match="--remote"):
        repo_ops.select_remote(fork, "teammate")
    git(fork, "config", "core.ignorecase", "false")
    for name in ("team", other):
        assert repo_ops.select_remote(fork, name) == name


def test_empty_repo_url_leaves_local_checkout_identity_intact(fork):
    assert check_remote(fork, "origin", repo_url="") == "a/fork"
    with pytest.raises(SetupError, match="repo_url"):
        check_remote(fork, "origin", repo_url="https://github.com/other/fork")


def test_no_github_default_requires_explicit_base(fork, monkeypatch):
    monkeypatch.setattr(repo_ops, "sh_stdout", lambda *args, **kwargs: "")
    with pytest.raises(SetupError, match="--base"):
        repo_ops.default_branch(fork)


def test_default_branch_can_be_named_null(fork, monkeypatch):
    monkeypatch.setattr(repo_ops, "sh_stdout", lambda *args, **kwargs: "null\n")
    assert repo_ops.default_branch(fork) == "null"


def test_hosted_clone_must_match_the_requested_github_repository(fork, monkeypatch):
    monkeypatch.setattr(nodes, "_repo", lambda state: fork)
    with pytest.raises(SetupError, match="repo_url"):
        nodes.detect_target({"repo_url": "https://github.com/other/fork"})


def test_reused_hosted_thread_checks_new_url_against_cached_path(fork, monkeypatch):
    git(fork, "remote", "set-url", "origin", "https://github.com/a/plugin.git")
    monkeypatch.setattr(nodes, "WORK_ROOT", fork.parent)
    monkeypatch.setattr(nodes, "_detect", lambda state: {"status": "already_handled"})
    graph = build_graph().compile(checkpointer=run.MemorySaver())
    config = {"configurable": {"thread_id": "hosted"}}
    graph.invoke({"repo_url": "https://github.com/a/plugin", "base_branch": "dev"}, config)
    with pytest.raises(SetupError, match="repo_url") as e:
        graph.invoke({"repo_url": "https://github.com/other/plugin"}, config)
    assert not transient(e.value)


def test_legacy_null_fields_keep_defaults_and_destination_checks(fork, monkeypatch):
    state = {"repo_path": str(fork), "worktree": str(fork), "remote": None,
             "remote_identity": None, "base_branch": None, "target_build": "263.1"}
    assert nodes._tracking(state) == "refs/remotes/origin/main"
    assert "a/fork" in selfeval._run_guard(state, []).repos
    monkeypatch.setenv("GH_REPO", "b/parent")
    with pytest.raises(SetupError, match="GH_REPO"):
        nodes.prepare_worktree(state)


@pytest.mark.parametrize("command", ["detect", "start"])
@pytest.mark.parametrize("base", [[], ["--base", "dev"]])
def test_cli_uses_the_selected_repository_for_discovery(command, base, fork, gh, monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(nodes, "_detect", lambda state: seen.append(state) or {"status": "already_handled"})
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "test.sqlite"), command,
                                     "--repo", str(fork), "--remote", "upstream", *base,
                                     *(["--verify-only"] if command == "start" else [])])
    assert run.main() == 0
    assert seen[0]["base_branch"] == ("dev" if base else "main")
    assert gh == ([] if base else [(["api", "repos/{owner}/{repo}", "--jq", ".default_branch // empty"],
                                    "b/parent", "github.com")])


def test_other_host_refused_even_with_explicit_base(fork, gh, monkeypatch):
    git(fork, "remote", "set-url", "upstream", "https://example.org/b/parent.git")
    monkeypatch.setenv("GH_REPO", "a/fork")
    monkeypatch.setattr(nodes, "_detect", lambda state: {"status": "already_handled"})
    state = {"repo_path": str(fork), "remote": "upstream"}
    with pytest.raises(SetupError, match="github.com"):
        nodes.detect_target(state)
    with pytest.raises(SetupError, match="github.com"):
        nodes.detect_target({**state, "base_branch": "dev"})
    assert gh == []


def test_hosted_url_checked_before_clone(tmp_path, monkeypatch, gh):
    monkeypatch.setattr(nodes, "WORK_ROOT", tmp_path)
    monkeypatch.setattr(nodes, "sh", lambda *a, **kw: pytest.fail("unexpected clone"))
    with pytest.raises(SetupError, match="github.com"):
        nodes.detect_target({"repo_url": "https://example.org/a/plugin", "base_branch": "dev"})
    assert gh == []


@pytest.mark.parametrize("remote", ["origin", "private"])
def test_hosted_thread_reclones_missing_cache_but_never_an_explicit_path(fork, monkeypatch, remote):
    url = "https://github.com/a/plugin"
    git(fork, "remote", "set-url", "origin", url)
    if remote != "origin":
        git(fork, "remote", "rename", "origin", remote)
    monkeypatch.setattr(nodes, "WORK_ROOT", fork.parent)
    monkeypatch.setattr(nodes, "_detect", lambda state: {"status": "already_handled"})
    graph = build_graph().compile(checkpointer=run.MemorySaver())
    config = {"configurable": {"thread_id": "hosted"}}
    state = {"repo_url": url, "base_branch": "dev", "remote": remote}
    graph.invoke(state, config)
    del state["remote"]
    saved = fork.rename(fork.with_name("saved"))

    def restore(cmd, **kwargs):
        if cmd[1] == "check-ref-format":
            return repo_ops.sh(cmd, **kwargs)
        assert cmd == ["git", "clone", "--origin", remote, url, str(fork)]
        saved.rename(fork)

    monkeypatch.setattr(nodes, "sh", restore)
    with pytest.raises(SetupError, match="repo_url"):
        graph.invoke({**state, "repo_url": "https://github.com/other/plugin"}, config)
    assert graph.invoke(state, config)["remote_identity"] == "a/plugin"
    fork.rename(saved)
    assert nodes._repo({**state, "repo_path": str(fork), "remote_identity": "a/plugin"}) == fork
    assert not fork.exists()


@pytest.mark.parametrize("remote", ["-bad", "bad..name", ""])
def test_hosted_clone_rejects_invalid_remote(tmp_path, monkeypatch, remote):
    monkeypatch.setattr(nodes, "WORK_ROOT", tmp_path)
    with pytest.raises(SetupError, match="remote name"):
        nodes._repo({"repo_url": "https://github.com/a/plugin", "remote": remote})


def test_direct_graph_and_local_writes_follow_the_selected_remote(fork, gh, monkeypatch):
    git(fork, "remote", "rename", "upstream", "private")
    git(fork, "remote", "set-url", "private", f"https://user:{TOKEN}@github.com/b/parent.git")
    refs, pushes = [], []
    monkeypatch.setattr(nodes, "remote_ref_exists", lambda remote, *args: refs.append(remote) or False)
    state = nodes.detect_target({"repo_path": str(fork), "remote": "private", "target_build": "263.1"})
    assert refs == ["private"] and state["remote_identity"] == "b/parent" and TOKEN not in str(state)
    assert state["base_branch"] == "main"
    assert "b/parent" in selfeval._run_guard(state, []).repos
    monkeypatch.setattr(publish, "sh", lambda cmd, **kw: pushes.append(cmd) or (0, ""))
    intent = publish.Intent(kind="pr", worktree=str(fork), done="", sha="a" * 40, branch="compat/263.1",
                            base="main", title="t", body="b", draft=True)
    nodes._publish(state, intent)
    assert pushes[0][-2] == "private"
    assert {name for _, name, _ in gh} == {"b/parent"}
    assert repo_ops.current_remote() == "origin"
    git(fork, "remote", "set-url", "private", "https://github.com/a/fork")
    with pytest.raises(SetupError, match="changed since detection"):
        nodes._publish(state, intent)
    assert len(pushes) == 1


def test_resume_never_reselects_or_retargets(fork, tmp_path, monkeypatch):
    db = str(tmp_path / "saved.sqlite")
    config = {"configurable": {"thread_id": "t"}}
    with SqliteSaver.from_conn_string(db) as saver:
        build_graph().compile(checkpointer=saver).update_state(
            config, {"repo_path": str(fork), "remote": "upstream", "remote_identity": "b/parent"},
            as_node="detect_target")
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", db, "resume", "--thread", "t", "--action", "approve"])
    git(fork, "remote", "set-url", "upstream", "https://github.com/a/fork")
    with pytest.raises(SetupError, match="changed since detection"):
        run.main()
    git(fork, "remote", "remove", "upstream")
    with pytest.raises(SetupError, match="Missing remote"):
        run.main()


def test_selected_remote_checks_all_push_urls_and_gh_repo(fork, monkeypatch):
    monkeypatch.setenv("GH_REPO", "a/fork")
    with pytest.raises(SetupError, match="pushes to upstream"):
        check_remote(fork, "upstream")
    monkeypatch.delenv("GH_REPO")
    for name in ("b/parent", "a/fork"):
        git(fork, "config", "--add", "remote.upstream.pushurl", f"https://github.com/{name}")
    with pytest.raises(SetupError, match="remote.upstream.pushurl"):
        check_remote(fork, "upstream")
