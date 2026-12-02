"""A run split after prepare_worktree (factory/prep.py): `run.py prepare`, then `start --from-prep` in a new
repository rebuilt from the bundle. Real git with a bare remote stands in for GitHub; gh is stubbed."""
import json
import sys
from pathlib import Path

import pytest

import run
from factory import nodes, pause, prep, publish, repo_ops
from factory.repo_ops import sh


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1].strip()


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """A CI-like checkout of a plugin whose origin is a bare repo holding main, with no PRs on GitHub."""
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "factory")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "factory@example.com")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(nodes, "branch_prs", lambda branch, cwd, repo=None: [])
    monkeypatch.setattr(nodes, "open_prs", lambda cwd, repo=None: [])
    remote, checkout = tmp_path / "remote.git", tmp_path / "prepare" / "plugin"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(checkout))
    (checkout / "gradle.properties").write_text("pluginSinceBuild = 253\npluginUntilBuild =\n")
    (checkout / "A.kt").write_text("val a = 1\n")
    git(checkout, "add", "-A")
    git(checkout, "commit", "-qm", "base")
    git(checkout, "tag", "v1.0")
    git(checkout, "push", "-q", "origin", "main", "v1.0")
    return checkout, remote


def main(monkeypatch, *argv) -> int:
    monkeypatch.setattr(sys, "argv", ["run.py", *map(str, argv)])
    return run.main()


TARGET = ["--target-build", "263.1", "--target-version", "2026.3"]


def test_a_prepared_run_continues_offline_and_publishes_from_the_rebuilt_repo(plugin, monkeypatch, tmp_path):
    checkout, remote = plugin
    monkeypatch.chdir(tmp_path)  # a relative --out is the caller's, not the plugin checkout's
    assert main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", *TARGET, "--out", "prep") == 0
    out = tmp_path / "prep"
    record = prep.read(out)
    base_sha = git(checkout, "rev-parse", "origin/main")
    assert (record["head"], record["base_sha"], record["branch"], record["branch_sha"]) == (base_sha, base_sha,
                                                                                          "compat/263.1", "")
    assert not {"repo_path", "worktree"} & set(record["state"])

    # The continuing run: a new directory (with a space, as Windows paths can have), and no call that could
    # reach GitHub: no gh, no ls-remote, no push, no fetch but the bundle's.
    real_run = repo_ops.run

    def offline(cmd, *a, **k):
        line = " ".join(map(str, cmd))
        if (Path(cmd[0]).stem == "gh" or {"ls-remote", "push"} & set(cmd)
                or ("fetch" in cmd and str((out / prep.BUNDLE).resolve()) not in line)):
            pytest.fail(f"compute reached for GitHub: {line}")
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(repo_ops, "run", offline)
    monkeypatch.setattr(nodes, "verify", lambda s: {"build_ok": True, "problems": [], "has_changes": False,
                                                    "history": ["verified"]})
    work = tmp_path / "compute dir" / "plugin"
    intent = tmp_path / "intent.json"
    assert main(monkeypatch, "--db", tmp_path / "f.sqlite", "start", "--from-prep", out, "--repo", work,
                "--auto-gate", "--intent", intent) == 0
    write = publish.load(intent)
    assert (write.kind, write.tag, write.sha) == ("tag", "compat-checked/263.1", base_sha)
    assert Path(write.worktree).parent == work.parent / ".compat-worktrees"
    assert git(work, "rev-parse", "v1.0") == base_sha  # tags travel: a build may read them

    monkeypatch.setattr(repo_ops, "run", real_run)
    assert main(monkeypatch, "publish", "--intent", intent) == 0
    assert git(remote, "rev-parse", "compat-checked/263.1") == base_sha


@pytest.mark.parametrize("url, public", [
    ("https://x-access-token:ghs_secret@github.com/o/r.git", "https://github.com/o/r.git"),
    ("https://user@github.com/o/r", "https://github.com/o/r"),
    ("git@github.com:o/r.git", "git@github.com:o/r.git"),
    ("https://github.com/o/r.git\n", "https://github.com/o/r.git"),
])
def test_the_record_holds_no_credentials(url, public):
    assert prep._public_url(url) == public


def test_a_missing_or_partial_record_is_a_setup_error(tmp_path):
    with pytest.raises(run.SetupError, match="No prepared run"):
        prep.read(tmp_path)
    (tmp_path / prep.RECORD).write_text(json.dumps({"version": prep.VERSION, "state": {}}))
    with pytest.raises(run.SetupError, match="isn't a version"):
        prep.read(tmp_path)


def test_prepare_asks_github_for_the_base_only_when_not_given(plugin, monkeypatch, tmp_path):
    checkout, remote = plugin
    asked = []
    monkeypatch.setattr(run, "default_branch", lambda repo: asked.append(repo) or "main")
    main(monkeypatch, "prepare", "--repo", checkout, *TARGET, "--out", tmp_path / "prep")
    assert prep.read(tmp_path / "prep")["base"] == "main" and asked == [str(checkout)]


def test_a_resumed_pr_reaches_compute_with_its_merge_and_progress(plugin, monkeypatch, tmp_path):
    """A paused cleanup whose base moved: prepare merges the base in; compute starts from that merge with
    the PR's head as the lease and the goal counts the stall rule compares."""
    checkout, remote = plugin
    git(checkout, "checkout", "-qb", "compat-cleanup/263.1")
    (checkout / "B.kt").write_text("val b = 1\n")
    git(checkout, "add", "-A")
    git(checkout, "commit", "-qm", "fix\n\nFactory-Attempt: 1")
    git(checkout, "push", "-q", "origin", "compat-cleanup/263.1")
    head = git(checkout, "rev-parse", "HEAD")
    git(checkout, "checkout", "-q", "main")
    (checkout / "A.kt").write_text("val a = 2\n")
    git(checkout, "commit", "-qam", "base moved")
    git(checkout, "push", "-q", "origin", "main")
    git(checkout, "reset", "-q", "--hard", "HEAD~1")  # CI's checkout is older than what prepare fetches
    block = pause.render(pause.Paused(
        build="263.1", version="2026.3", channel="release", also_fix=["deprecated"], attempts=2, role="time", cli="",
        reason="r", resets_at=None, paused_at=pause.now() - 3600, head=head, goal_baseline=3, goal_count=2))
    monkeypatch.setattr(nodes, "pr_view", lambda n, cwd, repo=None: {
        "number": 7, "url": "https://x/pull/7", "state": "OPEN", "isDraft": True, "labels": [{"name": pause.LABEL}],
        "headRefName": "compat-cleanup/263.1", "headRefOid": head, "baseRefName": "main", "body": f"x\n\n{block}"})
    out = tmp_path / "prep"
    main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", "--paused-pr", 7, "--paused-head", head,
         "--out", out)
    record = prep.read(out)
    state = record["state"]
    assert record["head"] != head and record["branch_sha"] == head
    assert state["base_merged"] and state["resume"]["head"] == head  # the lease is the PR's own head
    assert (state["attempts"], state["goal_baseline"], state["goal_count"]) == (2, 3, 2)

    from langgraph.checkpoint.memory import MemorySaver
    graph = run.build_graph().compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    work = tmp_path / "compute" / "plugin"
    run.seed(graph, config, record, out, work, {"auto_gate": True, "intent_file": str(tmp_path / "i.json")})
    snap = graph.get_state(config)
    assert snap.next == ("bump_versions",)
    assert git(snap.values["worktree"], "rev-parse", "HEAD") == record["head"]
    assert git(snap.values["worktree"], "rev-parse", "origin/compat-cleanup/263.1") == head
    assert (snap.values["goal_count"], snap.values["also_fix"]) == (2, ["deprecated"])
    assert snap.values["history"][-1].startswith("Continued from the prepared run")


def test_a_hand_over_is_published_by_prepare_and_leaves_no_record(plugin, monkeypatch, tmp_path):
    checkout, remote = plugin
    git(checkout, "checkout", "-qb", "compat/263.1")
    git(checkout, "commit", "-q", "--allow-empty", "-m", "someone else's")
    git(checkout, "push", "-q", "origin", "compat/263.1")
    head = git(checkout, "rev-parse", "HEAD")
    git(checkout, "checkout", "-q", "main")
    block = pause.render(pause.Paused(build="263.1", version="2026.3", channel="release", also_fix=[], attempts=1,
                                      role="time", cli="", reason="r", resets_at=None, paused_at=pause.now(),
                                      head="a" * 40))
    monkeypatch.setattr(nodes, "pr_view", lambda n, cwd, repo=None: {
        "number": 7, "url": "https://x/pull/7", "state": "OPEN", "isDraft": True, "labels": [{"name": pause.LABEL}],
        "headRefName": "compat/263.1", "headRefOid": head, "baseRefName": "main", "body": f"x\n\n{block}"})
    calls = []
    monkeypatch.setattr(publish, "remove_label", lambda n, cwd, name: calls.append(("label-", n)))
    monkeypatch.setattr(publish, "comment_pr", lambda n, cwd, body: calls.append(("comment", n)))
    out = tmp_path / "prep"
    out.mkdir()
    (out / prep.RECORD).write_text("{}")  # an earlier run's
    github_output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", "--paused-pr", 7, "--paused-head", head,
         "--out", out)
    assert calls == [("label-", 7), ("comment", 7)] and not (out / prep.RECORD).exists()
    assert "work=false\nstatus=handed_over\npr_url=https://x/pull/7\n" in github_output.read_text()


def test_a_prepared_run_rebuilds_only_into_an_empty_directory_from_its_own_bundle(plugin, monkeypatch, tmp_path):
    checkout, remote = plugin
    out = tmp_path / "prep"
    main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", *TARGET, "--out", out)
    record = prep.read(out)
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "x").write_text("x")
    with pytest.raises(run.SetupError, match="isn't empty"):
        prep.materialize(record, out, busy, tmp_path / "wt")
    # A rebuild that fails half-way removes what it made: the retry isn't refused as "not empty".
    fresh, wt = tmp_path / "fresh", tmp_path / "wt"
    with pytest.raises(run.SetupError, match="don't match"):
        prep.materialize({**record, "head": "f" * 40}, out, fresh, wt)
    assert not fresh.exists()
    prep.materialize(record, out, fresh, wt)
    assert git(wt, "rev-parse", "HEAD") == record["head"]
    with (out / prep.BUNDLE).open("ab") as f:
        f.write(b"\0")
    with pytest.raises(run.SetupError, match="isn't the bundle"):
        prep.materialize(record, out, tmp_path / "fresh2", tmp_path / "wt2")


def test_a_shallow_checkout_cant_be_prepared(plugin, monkeypatch, tmp_path):
    checkout, remote = plugin
    git(checkout, "commit", "-q", "--allow-empty", "-m", "second")
    git(checkout, "push", "-q", "origin", "main")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", f"file://{remote.as_posix()}", str(shallow))
    with pytest.raises(run.SetupError, match="shallow"):
        main(monkeypatch, "prepare", "--repo", shallow, "--base", "main", *TARGET, "--out", tmp_path / "prep")


@pytest.mark.parametrize("argv", [
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate"],                       # no --intent
    ["start", "--repo", "w", "--from-prep", "p", "--intent", "i.json"],                # no --auto-gate
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate", "--intent", "i.json", *TARGET],
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate", "--intent", "i.json", "--verify-only"],
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate", "--intent", "i.json", "--base", "master"],
    ["prepare", "--repo", ".", "--out", "p", "--verify-only", "--paused", "due"],      # can't touch a paused PR
])
def test_refused_combinations(monkeypatch, argv):
    with pytest.raises(SystemExit) as e:
        main(monkeypatch, *argv)
    assert e.value.code == 2


def test_verify_only_is_decided_by_prepare(plugin, monkeypatch, tmp_path):
    checkout, remote = plugin
    out = tmp_path / "prep"
    main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", *TARGET, "--verify-only", "--out", out)
    assert json.loads((out / prep.RECORD).read_text())["verify_only"] is True
    monkeypatch.setattr(nodes, "verify", lambda s: {"build_ok": False, "problems": [
        {"kind": "build", "text": "e", "source": "gradle"}], "history": []})
    monkeypatch.setattr(nodes, "fix", lambda s: pytest.fail("a verify-only run stops after verify"))
    intent = tmp_path / "intent.json"
    assert main(monkeypatch, "--db", tmp_path / "f.sqlite", "start", "--from-prep", out, "--repo",
                tmp_path / "w" / "plugin", "--auto-gate", "--intent", intent) == 1  # verify_problems
    assert not intent.exists()
