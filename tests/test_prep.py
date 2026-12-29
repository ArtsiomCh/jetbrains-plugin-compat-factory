"""A run split after prepare_worktree (factory/prep.py): `run.py prepare`, then `start --from-prep` in a new
repository rebuilt from the bundle. Real git with a bare remote stands in for GitHub; gh is stubbed."""
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

import run
from factory import agents, exceptions, limits, marketplace, nodes, pause, prep, publish, repo_ops, snapshots
from factory.repo_ops import sh


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1].strip()


@pytest.fixture
def plugin(tmp_path, monkeypatch, bare_github):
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


def _release(checkout, version, subject):
    (checkout / "build.gradle.kts").write_text(f'version = "{version}"\nideaVersion {{\n    version = "nested"\n}}\n')
    git(checkout, "add", "-A")
    git(checkout, "commit", "--allow-empty", "-qm", subject)
    return git(checkout, "rev-parse", "HEAD")


def test_release_candidates_and_peeled_tags(plugin):
    checkout, _ = plugin
    start = _release(checkout, "1.0", "initial")
    first = _release(checkout, "1.1", "Release 1.1: first")
    _release(checkout, "1.1", "Release 1.1: unchanged")
    _release(checkout, "1.2", "Release 1.20: wrong version")
    assert exceptions.releases(checkout)["1.1"] == (first, True)
    assert "1.2" not in exceptions.releases(checkout)
    _release(checkout, "1.1", "Release 1.1: duplicate")
    assert "1.1" not in exceptions.releases(checkout)
    git(checkout, "tag", "-a", "v1.1", "-m", "release", start)
    assert exceptions.releases(checkout)["1.1"] == (start, False)
    git(checkout, "tag", "1.1", first)
    assert "1.1" not in exceptions.releases(checkout, first)


@pytest.mark.parametrize("problem", ["", "affected", "current", "changed base"])
def test_single_frame_needs_both_declarations_and_confirmed_history(plugin, monkeypatch, problem):
    checkout, _ = plugin
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(repo_ops, "branch_prs", lambda *args: [])
    monkeypatch.setattr(exceptions, "release_version", lambda *args: "2026.3")
    _release(checkout, "1.0", "initial")
    source = checkout / "src/main/kotlin/org/plugin/Editor.kt"
    source.parent.mkdir(parents=True)
    declaration = "package org.plugin\nclass Editor { fun load() = 42 }\n"
    fallback = declaration.replace("load()", "other()")
    source.write_text(fallback if problem == "affected" else declaration)
    sha = _release(checkout, "1.1", "Release 1.1: update")
    source.write_text(fallback if problem == "current" else declaration)
    _release(checkout, "1.1", "later changes")
    if problem != "changed base":
        git(checkout, "push", "-q", "origin", "main")
    trace = "java.lang.NoClassDefFoundError: lib/Gone\n    at org.plugin.Editor.load(Editor.kt:2)"
    row = dict(marketplace._diagnosis(trace, ("org.plugin",)), report="1", version="1.1", build="IU-263.1")
    sample = exceptions.select(exceptions.clusters([row]), {}, set(), exceptions.releases(checkout))
    state = exceptions.detect(sample, checkout)
    if problem == "affected":
        assert state["status"] == "already_handled"
        assert state["history"] == ["No matching plugin source found in the affected release. Diagnosis only."]
        return
    assert state["exception"]["affected_sha"] == sha and state["exception"]["inferred"]
    assert "inferred from history" in agents.build_fix_prompt(state)
    result = nodes.prepare_worktree(dict(state, repo_path=str(checkout), base="main"))
    if problem:
        assert result["status"] == "diagnosis"
        reason = ("Fetched base does not confirm the inferred release." if problem == "changed base"
                  else "No matching source in the current plugin.")
        assert result["history"] == [reason + " Diagnosis only."]
    else:
        assert result["exception"]["current"] == state["exception"]["sources"]


def test_exception_prepare_compute_and_checked_publish(plugin, monkeypatch, tmp_path):
    monkeypatch.setattr(exceptions, "release_version", lambda *args: "2026.3")
    checkout, remote = plugin
    source = "src/main/kotlin/org/plugin/Editor.kt"
    file = checkout / source
    file.parent.mkdir(parents=True)
    file.write_text("package org.plugin\nclass Editor { fun load() = 42 }\n")
    git(checkout, "add", source)
    git(checkout, "commit", "-qm", "release")
    git(checkout, "tag", "1.1")
    git(checkout, "push", "-q", "origin", "main", "1.1")
    monkeypatch.setattr(repo_ops, "branch_prs", lambda *args: [])
    evidence = dict(build="IU-263.1", version="1.1", cause="java.lang.IllegalStateException",
                    frames=["org.plugin.Editor.load", "org.plugin.Action.start"], missing="")
    evidence["fingerprint"] = marketplace.fingerprint(evidence["cause"], "", evidence["frames"])
    with monkeypatch.context() as context:
        context.chdir(checkout.parent)
        context.setenv("PLUGIN_REPO", "org/plugin")
        context.setenv("GITHUB_OUTPUT", str(tmp_path / "inventory"))
        context.setattr(exceptions, "github", lambda *args, **kwargs: [])
        exceptions.inventory()
        inventory = (tmp_path / "inventory").read_text()
        assert 'packages=["org.plugin"]' in inventory and 'versions=["1.0","1.1"]' in inventory
    monkeypatch.setenv("FACTORY_EXCEPTION", json.dumps(evidence))
    out = tmp_path / "prep"
    assert main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", "--out", out) == 0
    record = prep.read(out)
    assert record["branch"] == "exception/" + evidence["fingerprint"]
    assert record["state"]["exception"]["current"] == record["state"]["exception"]["sources"]
    intent = tmp_path / "intent.json"
    runner = run.Runner({})
    run.seed(runner, record, out, tmp_path / "compute" / "plugin",
             dict(auto_gate=True, intent_file=str(intent), limits=limits.initial()))
    assert runner.step == "verify"

    def coder(worktree, prompt, **kwargs):
        wt = Path(worktree)
        attempt = kwargs["attempt"]
        (wt / source).write_text("private intermediate edit")
        git(wt, "commit", "-qam", "private intermediate message")
        value = 0 if attempt == 1 else 43
        (wt / source).write_text(f"package org.plugin\nclass Editor {{ fun load() = {value} }}\n")
        msg = next(word for word in prompt.split() if word.startswith(".factory-commit-msg-"))
        (wt / msg).write_text(f"private subject {attempt}\n\nprivate details {attempt} {secret}" + "x" * 4100)
        return agents.AgentRun(0, "", "", "", "", False)

    secret = "test-secret-" * 3
    monkeypatch.setenv("TEST_TOKEN", secret)
    monkeypatch.setenv("FACTORY_AGENT_CMD", "test")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    monkeypatch.setattr(nodes, "platform_sources", lambda state: {})
    monkeypatch.setattr(nodes, "run_coding_agent", coder)
    monkeypatch.setattr(nodes, "verify", lambda state: dict(build_ok=state["attempts"] != 1, problems=[],
                        has_changes=bool(state["attempts"]), verified_sha=git(state["worktree"], "rev-parse", "HEAD")))
    monkeypatch.setattr(nodes, "review", lambda state: dict(review_trusted=True, reviewed_sha=state["verified_sha"],
                        review=dict(reviews=[{"role": "required", "verdict": "approve"}], concerns=[])))
    runner.run()
    assert runner.state["status"] == publish.PENDING
    rationale = runner.state["exception"]["rationale"]
    assert len(rationale) <= 4000 and secret not in rationale
    for attempt in (1, 2):
        assert f"Attempt {attempt}\nprivate subject {attempt}" in rationale
        assert f"private details {attempt}" in agents._review_prompt("diff", runner.state)
        assert f"private details {attempt}" in (tmp_path / "summary").read_text(encoding="utf-8")
    assert "private details" not in intent.read_text()
    run.bundle_result(intent, Path(runner.state["repo_path"]))
    rebuilt = tmp_path / "publish" / "plugin"
    prep.materialize(record, out, rebuilt, None)
    checked, lease = publish.checked(publish.load(intent), record, rebuilt, run.result_bundle(intent))
    assert checked.draft and checked.branch == record["branch"] and not lease
    assert git(rebuilt, "show", "-s", "--format=%P", checked.sha) == record["base_sha"]
    assert git(rebuilt, "show", "-s", "--format=%B", checked.sha) == publish.EXCEPTION_MESSAGE
    assert "load() = 43" in git(rebuilt, "show", f"{checked.sha}:{source}")
    assert checked.sha == runner.state["reviewed_sha"] == runner.state["verified_sha"]
    wt = Path(runner.state["worktree"])
    tree = git(wt, "rev-parse", "HEAD^{tree}")
    original = git(wt, "rev-parse", f"{record['base_sha']}:{source}")
    for mode, oid in (("100755", original), ("120000", original), ("160000", checked.sha)):
        git(wt, "update-index", "--cacheinfo", mode, oid, source)
        bad = publish.exception_commit(wt, record["base_sha"], git(wt, "write-tree"), write=True)
        assert not publish.exception_sources(wt, bad, record["base_sha"])
        git(wt, "update-ref", "HEAD", bad)
        forged = tmp_path / "unsafe.bundle"
        git(wt, "bundle", "create", str(forged), f"refs/heads/{record['branch']}")
        for draft in (False, True):
            with pytest.raises(publish.Refused, match="production code"):
                publish.checked(replace(publish.load(intent), sha=bad, draft=draft), record, rebuilt, forged)
    for bad in (git(wt, "commit-tree", tree, "-p", record["base_sha"], "-m", "private"),
                publish.exception_commit(wt, checked.sha, tree, write=True),
                git(wt, "commit-tree", tree, "-p", record["base_sha"], "-p", checked.sha,
                    "-m", publish.EXCEPTION_MESSAGE)):
        git(wt, "update-ref", "HEAD", bad)
        forged = tmp_path / "forged.bundle"
        git(wt, "bundle", "create", str(forged), f"refs/heads/{record['branch']}")
        for draft in (False, True):
            with pytest.raises(publish.Refused, match="fixed metadata"):
                publish.checked(replace(publish.load(intent), sha=bad, draft=draft), record, rebuilt, forged)
    assert git(remote, "tag", "--list", "compat-checked/*") == ""
    assert git(remote, "branch", "--list", "exception/*") == ""


def paused_only(monkeypatch, pr):
    """`--paused any` finds `pr` as the only paused draft, and no build to check before it."""
    monkeypatch.setattr(nodes, "_detect_build", lambda s: {"status": "already_handled", "history": []})
    monkeypatch.setattr(nodes, "labelled_prs", lambda label, cwd, repo=None: [pr])


def test_a_prepared_run_continues_offline_and_publishes_from_the_rebuilt_repo(plugin, monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", "false")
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
                                                    "verified_sha": base_sha, "history": ["verified"]})
    work = tmp_path / "compute dir" / "plugin"
    intent = tmp_path / "intent.json"
    assert main(monkeypatch, "--db", tmp_path / "f.sqlite", "start", "--from-prep", out, "--repo", work,
                "--auto-gate", "--intent", intent) == 0
    write = publish.load(intent)
    assert (write.kind, write.tag, write.sha) == ("tag", "compat-checked/263.1", base_sha)
    assert Path(write.worktree).parent == work.parent / ".compat-worktrees"
    assert git(work, "rev-parse", "v1.0") == base_sha  # tags travel: a build may read them

    monkeypatch.setattr(repo_ops, "run", real_run)
    assert not run.result_bundle(intent).exists()  # a tag needs no commit from the run
    assert main(monkeypatch, "publish", "--intent", intent, "--prep", out, "--bundle", run.result_bundle(intent),
                "--repo", tmp_path / "publish" / "plugin") == 0
    assert git(remote, "rev-parse", "compat-checked/263.1") == base_sha


@pytest.mark.parametrize("url, public", [
    ("https://x-access-token:ghs_secret@github.com/o/r.git", "https://github.com/o/r.git"),
    ("https://user@github.com/o/r", "https://github.com/o/r"),
    ("git@github.com:o/r.git", "git@github.com:o/r.git"),
    ("https://github.com/o/r.git\n", "https://github.com/o/r.git"),
])
def test_the_record_holds_no_credentials(url, public):
    assert repo_ops.public_url(url) == public


def test_a_missing_or_partial_record_is_a_setup_error(tmp_path):
    with pytest.raises(run.SetupError, match="No prepared run"):
        prep.read(tmp_path)
    (tmp_path / prep.RECORD).write_text(json.dumps({"version": prep.VERSION, "state": {}}))
    with pytest.raises(run.SetupError, match="isn't a version"):
        prep.read(tmp_path)


def test_prepare_asks_github_for_the_base_only_when_not_given(plugin, monkeypatch, tmp_path):
    checkout, remote = plugin
    asked = []
    monkeypatch.setattr(nodes, "default_branch", lambda repo: asked.append(str(repo)) or "main")
    main(monkeypatch, "prepare", "--repo", checkout, *TARGET, "--out", tmp_path / "prep")
    assert prep.read(tmp_path / "prep")["base"] == "main" and asked == [str(checkout)]


def test_named_remote_and_discovered_base_rebuild_as_origin(plugin, monkeypatch, tmp_path):
    checkout, remote = plugin
    git(checkout, "remote", "rename", "origin", "private")
    git(checkout, "remote", "add", "origin", str(tmp_path / "missing.git"))
    git(checkout, "push", "private", "main:refs/heads/dev", "main:refs/heads/compat/263.1")
    monkeypatch.setattr(nodes, "default_branch", lambda repo: "dev")
    out, rebuilt = tmp_path / "prep", tmp_path / "rebuilt"
    main(monkeypatch, "prepare", "--repo", checkout, "--remote", "private", *TARGET, "--out", out)
    record = prep.read(out)
    assert record["base"] == "dev" and record["branch_sha"] == record["base_sha"]
    assert "remote" not in record["state"] and "remote_identity" not in record["state"]
    prep.materialize(record, out, rebuilt, None)
    assert git(rebuilt, "remote") == "origin"
    assert git(rebuilt, "remote", "get-url", "origin") == git(checkout, "remote", "get-url", "private")
    assert git(rebuilt, "rev-parse", "origin/dev") == git(rebuilt, "rev-parse", "origin/compat/263.1")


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
    paused_only(monkeypatch, {
        "number": 7, "url": "https://x/pull/7", "state": "OPEN", "isDraft": True, "labels": [{"name": pause.LABEL}],
        "headRefName": "compat-cleanup/263.1", "headRefOid": head, "baseRefName": "main", "body": f"x\n\n{block}"})
    out = tmp_path / "prep"
    main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", "--paused", "any", "--out", out)
    record = prep.read(out)
    state = record["state"]
    assert record["head"] != head and record["branch_sha"] == head
    assert state["base_merged"] and state["resume"]["head"] == head  # the lease is the PR's own head
    assert (state["attempts"], state["goal_baseline"], state["goal_count"]) == (2, 3, 2)

    runner = run.Runner({})
    work = tmp_path / "compute" / "plugin"
    run.seed(runner, record, out, work, {"auto_gate": True, "intent_file": str(tmp_path / "i.json")})
    assert runner.step == "bump_versions"
    assert git(runner.state["worktree"], "rev-parse", "HEAD") == record["head"]
    assert git(runner.state["worktree"], "rev-parse", "origin/compat-cleanup/263.1") == head
    assert (runner.state["goal_count"], runner.state["also_fix"]) == (2, ["deprecated"])
    assert runner.state["history"][-1] == "Continued from the prepared run in plugin-cleanup-263.1"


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
    view = {"number": 7, "url": "https://x/pull/7", "state": "OPEN", "isDraft": True, "labels": [{"name": pause.LABEL}],
            "headRefName": "compat/263.1", "headRefOid": head, "baseRefName": "main", "body": f"x\n\n{block}"}
    paused_only(monkeypatch, view)
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: view)
    monkeypatch.setattr(publish, "comments_text", lambda n, cwd: "")
    calls = []
    monkeypatch.setattr(publish, "remove_label", lambda n, cwd, name: calls.append(("label-", n)))
    monkeypatch.setattr(publish, "comment_pr", lambda n, cwd, body: calls.append(("comment", n)))
    out = tmp_path / "prep"
    out.mkdir()
    (out / prep.RECORD).write_text("{}")  # an earlier run's
    github_output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", "--paused", "any", "--out", out)
    assert calls == [("comment", 7), ("label-", 7)] and not (out / prep.RECORD).exists()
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
    git(shallow, "remote", "set-url", "origin", str(remote))
    with pytest.raises(run.SetupError, match="shallow"):
        main(monkeypatch, "prepare", "--repo", shallow, "--base", "main", *TARGET, "--out", tmp_path / "prep")


@pytest.mark.parametrize("argv", [
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate"],                       # no --intent
    ["start", "--repo", "w", "--from-prep", "p", "--intent", "i.json"],                # no --auto-gate
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate", "--intent", "i.json", *TARGET],
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate", "--intent", "i.json", "--verify-only"],
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate", "--intent", "i.json", "--base", "master"],
    ["start", "--repo", "w", "--from-prep", "p", "--auto-gate", "--intent", "i.json", "--remote", "private"],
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
    monkeypatch.setattr(nodes, "verify", lambda s: {
        "build_ok": False, "verified_sha": nodes.head_sha(s["worktree"]),
        "problems": [{"kind": "build", "text": "e", "source": "gradle"}], "history": []})
    monkeypatch.setattr(nodes, "fix", lambda s: pytest.fail("a verify-only run stops after verify"))
    intent = tmp_path / "intent.json"
    assert main(monkeypatch, "--db", tmp_path / "f.sqlite", "start", "--from-prep", out, "--repo",
                tmp_path / "w" / "plugin", "--auto-gate", "--intent", intent) == 1  # verify_problems
    assert not intent.exists()


# ---------------------------------------------------------------- checked publishing (publish --prep)

def prepared(plugin, monkeypatch, tmp_path, *extra):
    checkout, remote = plugin
    out = tmp_path / "prep"
    main(monkeypatch, "prepare", "--repo", checkout, "--base", "main", *TARGET, *extra, "--out", out)
    return prep.read(out), out


def test_prepared_verify_refuses_a_substituted_checkout_at_the_same_commit(plugin, monkeypatch, tmp_path):
    record, out = prepared(plugin, monkeypatch, tmp_path)
    runner = run.Runner({})
    intent = tmp_path / "intent.json"
    run.seed(runner, record, out, tmp_path / "compute" / "plugin",
             {"intent_file": str(intent), "auto_gate": True})
    wt = Path(runner.state["worktree"])
    other = tmp_path / "other"
    prep.materialize(record, out, tmp_path / "second" / "plugin", other)

    def verify(state):
        with (wt / ".git").open("r+b") as link:  # Git hides this file on Windows
            link.write((other / ".git").read_bytes())
            link.truncate()
        assert nodes.head_sha(wt) == runner.head
        (wt / "unknown").write_text("keep")
        return {"build_ok": True, "verified_sha": runner.head}

    monkeypatch.setattr(nodes, "verify", verify)
    with pytest.raises(run.SetupError, match="Unexpected prepared checkout"):
        runner.run()
    assert (wt / "unknown").read_text() == "keep" and not intent.exists()


@pytest.mark.parametrize("step", ["verify", "fix"])
@pytest.mark.parametrize("bare", [False, True])
def test_prepared_verify_preserves_preexisting_ignored_nested_repo(plugin, monkeypatch, tmp_path, step, bare):
    record, out = prepared(plugin, monkeypatch, tmp_path)
    runner = run.Runner({})
    run.seed(runner, record, out, tmp_path / "compute" / "plugin",
             {"intent_file": str(tmp_path / "intent.json"), "auto_gate": True})
    wt = Path(runner.state["worktree"])
    nested = wt / "build" / "fixture"
    (Path(runner.state["repo_path"]) / ".git/info/exclude").write_text("build/\n")
    git(wt, "init", "-q", *(["--bare"] if bare else []), str(nested))
    assert git(wt, "check-ignore", "build/fixture") == "build/fixture"
    runner.step = step
    monkeypatch.setattr(nodes, step, lambda state: pytest.fail("pre-existing nested checkout"))
    with pytest.raises(run.SetupError, match="Pre-existing nested repository"):
        runner.run()
    assert git(nested, "rev-parse", "--is-bare-repository") == str(bare).lower()


def test_completed_verifies_restore_the_worker_and_published_tree(plugin, monkeypatch, tmp_path, gh):
    checkout, _ = plugin
    (checkout / ".gitignore").write_text("scratch/\n")
    git(checkout, "add", ".gitignore")
    git(checkout, "commit", "-qm", "ignore scratch")
    git(checkout, "push", "-q", "origin", "main")
    record, out = prepared(plugin, monkeypatch, tmp_path)
    intent = tmp_path / "intent.json"
    runner = run.Runner({})
    script = """
import subprocess
from pathlib import Path
fixed = Path("A.kt").read_text().strip() == "val a = 2"
if not fixed:
    for path in ("build/tmp/fixture", "scratch/fixture"):
        subprocess.run(["git", "init", "-q", path], check=True)
Path("A.kt").write_text("generated")
subprocess.run(["git", "add", "A.kt"], check=True)
Path("unknown").write_text("generated")
subprocess.run(["git", "init", "-q", "fixture"], check=True)
Path("build/reports/pluginVerifier/IU-263.1").mkdir(parents=True)
raise SystemExit(0 if fixed else 1)
"""
    run.seed(runner, record, out, tmp_path / "compute" / "plugin",
             {"intent_file": str(intent), "auto_gate": True, "limits": limits.initial(),
              "verify_cmd": [sys.executable, "-c", script]})
    wt = Path(runner.state["worktree"])

    def fix(state):
        assert not state["build_ok"] and state["verified_sha"] == record["head"]
        assert not repo_ops.worktree_edits(wt) and (wt / "A.kt").read_text() == "val a = 1\n"
        assert not (wt / "fixture").exists()
        assert all((wt / path / "fixture/.git").is_dir() for path in ("build/tmp", "scratch"))
        (wt / "A.kt").write_text("val a = 2\n")
        assert repo_ops.commit_all(wt, "fix")
        return {"attempt_result": "committed", "attempts": 1,
                "timeline": [{"origin": {"commit": nodes.head_sha(wt)}}]}

    def review(state):
        assert state["build_ok"] and state["verified_sha"] == nodes.head_sha(wt)
        assert not repo_ops.worktree_edits(wt)
        assert not (wt / "fixture").exists()
        assert repo_ops.verified_builds(wt / "build/reports/pluginVerifier") == ["263.1"]
        return {"review": {"concerns": [], "verdict": "approve", "summary": "ok"}}

    monkeypatch.setattr(nodes, "fix", fix)
    monkeypatch.setattr(nodes, "review", review)
    runner.run()
    run.bundle_result(intent, Path(runner.state["repo_path"]))
    assert checked_publish(monkeypatch, tmp_path, out, intent, run.result_bundle(intent)) == 0
    remote = plugin[1]
    assert git(remote, "rev-parse", record["branch"]) == runner.state["verified_sha"]
    assert git(remote, "show", f"{record['branch']}:A.kt") == "val a = 2"
    assert git(remote, "diff", "--name-only", record["head"], record["branch"]) == "A.kt"


def test_stopped_prepared_worker_discards_only_unprotected_fixtures(plugin, monkeypatch, tmp_path):
    record, out = prepared(plugin, monkeypatch, tmp_path)
    monkeypatch.setenv("FACTORY_AGENT_CMD", "stub")
    monkeypatch.setattr(nodes, "platform_sources", lambda state: {})
    monkeypatch.setattr(nodes, "build_fix_prompt", lambda *args: "")
    monkeypatch.setattr(nodes, "build_wrap_up_prompt", lambda *args: "")

    def stopped(worktree, *args, **kwargs):
        git(worktree, "init", "-q", "fixture")
        git(worktree, "init", "-q", "build/tmp/fixture")
        return agents.AgentRun(1, "", "timeout")

    monkeypatch.setattr(nodes, "run_coding_agent", stopped)
    with snapshots.database(":memory:") as db:
        runner = run.Runner({}, db=db, thread="worker")
        run.seed(runner, record, out, tmp_path / "compute" / "plugin",
                 {"intent_file": str(tmp_path / "intent.json"), "auto_gate": True})
        wt = Path(runner.state["worktree"])
        runner.step = "fix"

        def interrupt(name, lines):
            assert name == "fix"
            raise InterruptedError

        with pytest.raises(InterruptedError):
            runner.run(log=interrupt)
        assert not (wt / "fixture").exists()
        assert (wt / "build/tmp/fixture/.git").is_dir()
        runner = run.Runner.load(db, "worker")
        assert runner.step == "verify"
        monkeypatch.setattr(nodes, "verify", lambda state: {"verified_sha": runner.head, "build_ok": True,
                                                           "problems": [], "has_changes": False})
        runner.run()
        assert runner.step == "end"


def forge(tmp_path, out, record, edit=None, orphan=False, **fields):
    """What a tampered (or honest) offline run could hand the publisher: an intent and a bundle."""
    work, wt = tmp_path / "forge" / "plugin", tmp_path / "forge" / "wt"
    prep.materialize(record, out, work, wt)
    if orphan:
        tree = git(wt, "write-tree")
        git(wt, "reset", "-q", "--hard", git(wt, "commit-tree", tree, "-m", "no parent"))
    else:
        for path, text in (edit or {"A.kt": "val a = 2\n"}).items():
            (wt / path).parent.mkdir(parents=True, exist_ok=True)
            (wt / path).write_text(text)
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", "attempt")
    sha = git(wt, "rev-parse", "HEAD")
    bundle = tmp_path / "forge" / "result.bundle"
    git(work, "bundle", "create", str(bundle), f"refs/heads/{record['branch']}")
    values = {"kind": "pr", "worktree": "/elsewhere", "done": "::error::injected", "sha": sha,
              "op": record["state"]["run_id"], "limits": limits.initial(),
              "branch": record["branch"], "base": "main", "title": "Compatibility", "body": "b", **fields}
    intent = tmp_path / "forge" / "intent.json"
    publish.record(publish.Intent(**values), intent)
    return intent, bundle, sha


@pytest.fixture
def gh(monkeypatch):
    """GitHub for the publisher: open PRs appear once created; the push goes to the bare remote."""
    created, real = [], publish.sh_stdout

    def stdout(cmd, *a, **k):
        if Path(cmd[0]).stem != "gh":
            return real(cmd, *a, **k)
        created.append([*cmd, "<stdin>", k.get("input")])
        return "https://github.com/o/r/pull/3\n"

    monkeypatch.setattr(publish, "sh_stdout", stdout)
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd, state="open": [])
    monkeypatch.setattr("time.sleep", lambda s: None)
    return created


def checked_publish(monkeypatch, tmp_path, out, intent, bundle) -> int | str:
    """0, or why it was refused (run.py exits 2 with it)."""
    try:
        return main(monkeypatch, "publish", "--intent", intent, "--prep", out, "--bundle", bundle,
                    "--repo", tmp_path / "publish" / "plugin")
    except publish.Refused as e:
        return str(e)


@pytest.mark.parametrize("state", ["CLOSED", "MERGED"])
def test_fresh_publish_respects_a_finished_pr(plugin, monkeypatch, tmp_path, gh, capsys, state):
    record, out = prepared(plugin, monkeypatch, tmp_path)
    intent, bundle, sha = forge(tmp_path, out, record)
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    assert len(gh) == 1
    finished = dict(headRefName=record["branch"], headRefOid=sha, state=state, url="u/3")
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd, state="open": [finished] if state == "all" else [])
    real = publish.sh

    def no_push(cmd, **kwargs):
        assert cmd[:2] != ["git", "push"]
        return real(cmd, **kwargs)

    monkeypatch.setattr(publish, "sh", no_push)
    assert checked_publish(monkeypatch, tmp_path / "rerun", out, intent, bundle) == 0
    assert "status=already_handled" in capsys.readouterr().out
    assert len(gh) == 1


def test_a_checked_pr_pushes_the_bundled_commit_with_its_own_text(plugin, monkeypatch, tmp_path, gh, capsys):
    checkout, remote = plugin
    record, out = prepared(plugin, monkeypatch, tmp_path)
    intent, bundle, sha = forge(tmp_path, out, record)
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    assert git(remote, "rev-parse", "compat/263.1") == sha
    # What the notify step checks the report's texts against.
    rebuilt = tmp_path / "publish" / "plugin"
    assert git(rebuilt, "rev-parse", publish.BASE_REF, publish.RESULT_REF).split() == [record["base_sha"], sha]
    create = gh[0]
    assert create[create.index("--base") + 1] == "main" and "--draft" not in create
    printed = capsys.readouterr().out
    assert "::error::injected" not in printed and "[publish] pr_opened: https://github.com/o/r/pull/3" in printed


@pytest.mark.parametrize("stats, rounds, stop", [
    ({"review_rounds": 2, "stop": "held_concerns", "outcome": "held_as_draft"}, 2, "held_concerns"),
    ({"review_rounds": -1, "stop": "Not a stop"}, None, ""),
    ({"review_rounds": True, "stop": "x" * 40}, None, ""),
    ({"review_rounds": 1, "stop": "because"}, 1, ""),
    ({"review_rounds": 1, "stop": "finished", "pad": "x" * publish.MAX_STATS_BYTES}, None, ""),
    ([1], None, ""), ("not json", None, ""), (None, None, ""),
])
def test_a_checked_pr_records_review_rounds_and_stop_from_the_stats_beside_it(plugin, monkeypatch, tmp_path, gh,
                                                                             stats, rounds, stop):
    record, out = prepared(plugin, monkeypatch, tmp_path)
    # The intent's own values are never used: only the stats file's, checked.
    intent, bundle, sha = forge(tmp_path, out, record, review_rounds=7, stop="finished")
    if stats is not None:
        intent.with_name(publish.STATS_FILE).write_text(stats if isinstance(stats, str) else json.dumps(stats))
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    marker = publish.parse_provenance(gh[0][-1])
    assert (marker.review_rounds, marker.stop, marker.head_sha) == (rounds, stop, sha)


@pytest.mark.parametrize("case, why", [
    ("sha", "not the recorded"), ("orphan", "doesn't build on"), ("tag", "only on the prepared base"),
    ("kind", "doesn't fit a new run"), ("guards", "since-build changed"), ("ci", "CI config touched"),
    ("title", "title is over"), ("verify_only", "verify-only"), ("no_bundle", "needs the run's bundle"),
    ("other_run", "another run's"), ("no_run_id", "has no run id"), ("tag_build", "isn't the prepared target's tag"),
    ("build_output", "tool files added: .kotlin/sessions/kotlin-compiler-1.salive"),
])
def test_a_write_that_doesnt_fit_the_prepared_run_is_refused(plugin, monkeypatch, tmp_path, gh, case, why):
    checkout, remote = plugin
    record, out = prepared(plugin, monkeypatch, tmp_path, *(["--verify-only"] if case == "verify_only" else []))
    fields = {"sha": {"sha": record["base_sha"]},  # not what the bundle holds
              "tag": {"kind": "tag", "tag": "compat-checked/263.1"},  # at the run's commit, not the base
              "kind": {"kind": "resumed", "number": 7, "lease": record["base_sha"]},
              "title": {"title": "t" * 300},
              "other_run": {"op": "f" * 32},  # an earlier run's file next to this record
              "no_run_id": {"op": ""},
              # Another build's tag on the same base: two builds' runs can share one.
              "tag_build": {"kind": "tag", "sha": record["base_sha"], "tag": "compat-checked/263.2"}}.get(case, {})
    edit = {"guards": {"gradle.properties": "pluginSinceBuild = 263\npluginUntilBuild =\n"},
            "ci": {".github/workflows/ci.yml": "on: push\n"},
            "build_output": {".kotlin/sessions/kotlin-compiler-1.salive": ""}}.get(case)
    intent, bundle, sha = forge(tmp_path, out, record, edit=edit, orphan=case == "orphan", **fields)
    if case == "no_bundle":  # `publish --bundle` names a file the run didn't write
        bundle.unlink()
    assert why in checked_publish(monkeypatch, tmp_path, out, intent, bundle)
    assert not git(remote, "branch", "--list", "compat/263.1") and not gh
    assert sh(["git", "rev-parse", "-q", "--verify", "refs/tags/compat-checked/263.1"], cwd=remote)[0] != 0


def test_a_draft_may_carry_guard_failures_but_never_ci_changes(plugin, monkeypatch, tmp_path, gh):
    """An escalation shows the maintainer what the coder did; only what would run on push is refused."""
    checkout, remote = plugin
    record, out = prepared(plugin, monkeypatch, tmp_path)
    intent, bundle, sha = forge(tmp_path, out, record, draft=True,
                                edit={"gradle.properties": "pluginSinceBuild = 263\npluginUntilBuild =\n"})
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    assert git(remote, "rev-parse", "compat/263.1") == sha and "--draft" in gh[0]


def test_the_lease_is_the_prepared_tip(plugin, monkeypatch, tmp_path, gh):
    """The branch didn't exist at prepare: a branch someone pushed since isn't overwritten."""
    checkout, remote = plugin
    record, out = prepared(plugin, monkeypatch, tmp_path)
    intent, bundle, sha = forge(tmp_path, out, record)
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(remote), str(other))
    git(other, "checkout", "-qb", "compat/263.1")
    git(other, "commit", "-q", "--allow-empty", "-m", "theirs")
    git(other, "push", "-q", "origin", "compat/263.1")
    theirs = git(other, "rev-parse", "HEAD")
    with pytest.raises(RuntimeError, match="stale info|rejected"):
        checked_publish(monkeypatch, tmp_path, out, intent, bundle)
    assert git(remote, "rev-parse", "compat/263.1") == theirs


def test_a_first_pause_block_is_rewritten_from_the_prepared_run(plugin, monkeypatch, tmp_path, gh):
    """The run's counts and texts stay; the target, the head and a kept approval don't come from it."""
    checkout, remote = plugin
    record, out = prepared(plugin, monkeypatch, tmp_path)
    now = pause.now()
    monkeypatch.setattr(pause, "now", lambda: now)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    updates = []
    monkeypatch.setattr(publish, "add_label", lambda n, cwd, name, d="": updates.append(("label", name, d)))
    monkeypatch.setattr(publish, "update_pr", lambda n, cwd, **f: updates.append(("update", f)))
    forged = pause.render(pause.Paused(
        build="999.1", version="2099.1", channel="eap", also_fix=[], attempts=2, role="time", cli="", reason="r",
        resets_at=None, paused_at=pause.now() + 10 ** 6, head="a" * 40, pending_head="b" * 40, limits=limits.initial(),
        round={"sha": "a" * 40, "reviews": [], "concerns": [], "skipped": "", "guards_only": "", "trusted": True,
               "answers": None}))
    intent, bundle, sha = forge(tmp_path, out, record, draft=True, label=pause.LABEL, label_text="anything",
                                body=f"Paused.\n\n{forged}")
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    body = gh[0][gh[0].index("<stdin>") + 1]
    p = pause.parse(body)
    assert (p.build, p.version, p.channel, p.head, p.pending_head) == ("263.1", "2026.3", "release", sha, "")
    assert p.attempts == 2 and abs(p.paused_at - pause.now()) < 600
    # Kept, but marked as a round checked publishing can't vouch for: the resumed PR says so (nodes._header_notes).
    assert p.round["sha"] == "a" * 40 and p.round["trusted"] is False
    assert ("label", pause.LABEL, publish.LABEL_TEXT) in updates
    view = dict(number=3, url="u/3", state="OPEN", isDraft=True, labels=[{"name": pause.LABEL}],
                headRefName=record["branch"], headRefOid=sha, baseRefName="main",
                title=gh[0][gh[0].index("--title") + 1], body=body.replace("\n", "\r\n"))
    monkeypatch.setattr(publish, "head_prs", lambda *args: [view])
    monkeypatch.setattr(publish, "pr_view", lambda *args: view)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    now += 60
    assert checked_publish(monkeypatch, tmp_path / "rerun", out, intent, bundle) == 0
    assert len(gh) == len(updates) == 1
    view["body"] = body.replace(str(p.paused_at), str(now + 1))
    assert "no longer matches" in checked_publish(monkeypatch, tmp_path / "future", out, intent, bundle)


def resumed_prepared(plugin, monkeypatch, tmp_path, attempts=1, counts=None):
    """A paused draft (number 7) picked up by prepare. Returns the record, its dir and the PR's view."""
    checkout, remote = plugin
    git(checkout, "checkout", "-qb", "compat/263.1")
    (checkout / "B.kt").write_text("val b = 1\n")
    git(checkout, "add", "-A")
    git(checkout, "commit", "-qm", "fix\n\nFactory-Attempt: 1")
    git(checkout, "push", "-q", "origin", "compat/263.1")
    head = git(checkout, "rev-parse", "HEAD")
    git(checkout, "checkout", "-q", "main")
    block = pause.render(pause.Paused(build="263.1", version="2026.3", channel="release", also_fix=[],
                                      attempts=attempts, role="time", cli="", reason="r", resets_at=None,
                                      paused_at=pause.now() - 60, head=head, limits=counts))
    pr = {"number": 7, "url": "https://github.com/o/r/pull/7", "state": "OPEN", "isDraft": True,
          "labels": [{"name": pause.LABEL}], "headRefName": "compat/263.1", "headRefOid": head, "baseRefName": "main",
          "body": f"x\n\n{block}"}
    paused_only(monkeypatch, pr)
    record, out = prepared(plugin, monkeypatch, tmp_path, "--paused", "any")
    return record, out, pr


def test_a_checked_hand_over_and_attempts_come_from_the_record(plugin, monkeypatch, tmp_path, gh):
    record, out, pr = resumed_prepared(plugin, monkeypatch, tmp_path, attempts=3)
    calls = []
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: calls.append(("view", n)) or pr)
    monkeypatch.setattr(publish, "comments_text", lambda n, cwd: "")
    monkeypatch.setattr(publish, "remove_label", lambda n, cwd, name: calls.append(("label-", n)))
    monkeypatch.setattr(publish, "comment_pr", lambda n, cwd, body: calls.append(("comment", n)))
    intent, bundle, sha = forge(tmp_path, out, record, kind="hand_over", number=99, url="https://evil/pull/1",
                                lease="d" * 40, comment="the factory won't continue it")
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    assert calls == [("view", 7), ("comment", 7), ("label-", 7)]  # the record's PR, at the record's head
    # Fewer attempts than the run started with would buy the next run more.
    progress = publish.progress({"target_build": "263.1", "target_version": "2026.3", "attempts": 2,
                                 "limits": limits.initial()})
    intent, bundle, sha = forge(tmp_path / "again", out, record, kind="resumed", number=7, lease=record["base_sha"],
                                progress=progress, ready=True)
    assert "attempts 2 is below the 3" in checked_publish(monkeypatch, tmp_path / "again", out, intent, bundle)


@pytest.mark.parametrize("smuggled", [
    # Removing the inner block joins the outer text into a block that would come first.
    lambda valid: f"x\n<!-- compat-factory-state {valid[len('<!-- compat-factory-state '):-4]}"
                  "{\"build\": \"999.1\"} -->",
    lambda valid: "a broken compat-factory-state marker",
])
def test_a_pr_text_with_another_state_marker_is_refused(plugin, monkeypatch, tmp_path, gh, smuggled):
    record, out = prepared(plugin, monkeypatch, tmp_path)
    valid = pause.render(pause.Paused(build="263.1", version="2026.3", channel="release", also_fix=[], attempts=1,
                                      role="time", cli="", reason="r", resets_at=None, paused_at=pause.now(),
                                      head="a" * 40))
    intent, bundle, sha = forge(tmp_path, out, record, draft=True, label=pause.LABEL,
                                body=f"{smuggled(valid)}\n\n{valid}")
    assert "factory marker" in checked_publish(monkeypatch, tmp_path, out, intent, bundle) and not gh


def test_with_block_leaves_no_block_behind():
    inner = pause.render(pause.Paused(build="263.1", version="2026.3", channel="release", also_fix=[], attempts=1,
                                      role="time", cli="", reason="r", resets_at=None, paused_at=1.0, head="a" * 40))
    nested = f"<!-- compat-factory-state {inner}" + '{"x": 1} -->'
    assert not pause.BLOCK.search(pause.with_block(f"text {nested}", None))


def test_a_pause_time_that_isnt_a_number_is_unreadable():
    with pytest.raises(ValueError, match="NaN"):
        pause.parse('<!-- compat-factory-state {"paused_at": NaN} -->')


def test_a_refusal_prints_as_one_bounded_line():
    line = run.refusal_line(publish.Refused("unknown field(s) a\n::error::x\r\n" + "y" * 5000))
    assert "\n" not in line and "\r" not in line and len(line) <= 1000


@pytest.mark.parametrize("step", ["pause", "escalate"])
def test_passive_resume_records_new_review_hold_for_checked_publish(plugin, monkeypatch, tmp_path, step):
    record, out, _ = resumed_prepared(plugin, monkeypatch, tmp_path, counts=limits.initial())
    runner = run.Runner({})
    work, intent = tmp_path / "compute" / "plugin", tmp_path / "intent.json"
    run.seed(runner, record, out, work, {"auto_gate": True, "intent_file": str(intent)})
    concern = dict(n=1, reviewer="codex", kind="correctness", text="issue")
    runner.state.update(nodes._round(runner.head, dict(concerns=[concern]), [], []))
    runner.step = step
    runner.run()
    run.bundle_result(intent, work)
    repo = tmp_path / "publish" / "plugin"
    prep.materialize(record, out, repo, None)
    checked, _ = publish.checked(publish.load(intent), record, repo, run.result_bundle(intent))
    assert checked.limits == checked.progress["limits"] == dict(limits.initial(), hold=True)
    assert checked.progress["round"]["concerns"] == [concern]
    assert not checked.ready
    if step == "pause":
        assert pause.parse(checked.block).limits == checked.limits


def test_checked_resume_keeps_limits_before_and_after_push(plugin, monkeypatch, tmp_path, gh):
    floor = dict(limits.initial(), decisions=7, consults=1, spent=True, hold=True, corrected=True)
    record, out, pr = resumed_prepared(plugin, monkeypatch, tmp_path, counts=floor)
    assert record["state"]["limits"] == floor
    counts = floor | dict(decisions=9)
    progress = publish.progress(record["state"] | dict(limits=counts))
    intent, bundle, sha = forge(tmp_path, out, record, kind="resumed", number=7, lease=pr["headRefOid"],
                                limits=counts, progress=progress, held=True)
    bodies = []
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: pr)
    monkeypatch.setattr(publish, "update_pr", lambda n, cwd, **f: bodies.append(f["body"]))
    monkeypatch.setattr(publish, "remove_label", lambda *a: None)
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    assert git(plugin[1], "rev-parse", record["branch"]) == sha
    pending, finished = map(pause.parse, bodies)
    assert (pending.head, pending.pending_head) == (pr["headRefOid"], sha)
    assert (finished.head, finished.pending_head) == (sha, "")
    assert pending.limits == finished.limits == counts


def test_checked_resume_rejects_tampered_metadata_before_push(plugin, monkeypatch, tmp_path, gh):
    floor = dict(limits.initial(), decisions=7, consults=1, spent=True, hold=True, corrected=True)
    record, out, pr = resumed_prepared(plugin, monkeypatch, tmp_path, counts=floor)
    intent, bundle, _ = forge(tmp_path, out, record, kind="resumed", number=7, lease=pr["headRefOid"],
                              limits=floor, progress=publish.progress(record["state"]), held=True)
    original = json.loads(intent.read_text())
    for n, change in enumerate([dict(decisions=6), dict(consults=0), dict(spent=False), dict(hold=False),
                                dict(corrected=False), dict(decisions=True), dict(decisions=16), {}]):
        counts = floor | change if change else {}
        intent.write_text(json.dumps(original | dict(limits=counts, progress=original["progress"] | dict(limits=counts))))
        assert "limits" in checked_publish(monkeypatch, tmp_path / str(n), out, intent, bundle)
    intent.write_text(json.dumps(original | dict(held=False, ready=True)))
    assert "hold" in checked_publish(monkeypatch, tmp_path / "ready", out, intent, bundle)
    assert git(plugin[1], "rev-parse", record["branch"]) == pr["headRefOid"]


def test_a_checked_resumed_write_takes_the_pr_and_lease_from_the_record(plugin, monkeypatch, tmp_path, gh):
    checkout, remote = plugin
    record, out, pr = resumed_prepared(plugin, monkeypatch, tmp_path)
    viewed, calls, bodies = [], [], []
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: viewed.append(n) or pr)
    monkeypatch.setattr(publish, "update_pr", lambda n, cwd, **f: calls.append(("update", n)) or bodies.append(f["body"]))
    monkeypatch.setattr(publish, "remove_label", lambda n, cwd, name: calls.append(("label-", n)))
    monkeypatch.setattr(publish, "run", lambda cmd, **k: calls.append(("ready", cmd[3])) or (0, "", ""))
    progress = publish.progress({"target_build": "263.1", "target_version": "2026.3", "attempts": 2,
                                 "limits": limits.initial()})
    intent, bundle, sha = forge(tmp_path, out, record, kind="resumed", number=99, url="https://evil/pull/1",
                                lease=record["base_sha"], progress=progress, ready=True)
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    assert viewed == [7] and {n for _, n in calls} == {7, "7"}
    assert git(remote, "rev-parse", "compat/263.1") == sha
    run_id = record["state"]["run_id"]  # the done marker's: prepare's run id
    assert bodies[-1].endswith(publish.done_marker(run_id))
    assert publish.parse_provenance(bodies[-1]) == publish.Provenance(
        record["base_sha"], sha, publish.factory_sha(), run_id, 2, "compat", "263.1")


@pytest.mark.parametrize("kind", ["pr", "resumed"])
def test_a_recorded_publish_from_a_github_origin_pins_every_gh_call(plugin, monkeypatch, tmp_path, kind):
    """The rebuilt repository is where gh_env reads the target from (test_gh_repo.py)."""
    if kind == "pr":
        record, out = prepared(plugin, monkeypatch, tmp_path)
        intent, bundle, sha = forge(tmp_path, out, record)
    else:
        record, out, pr = resumed_prepared(plugin, monkeypatch, tmp_path)
        progress = publish.progress({"target_build": "263.1", "target_version": "2026.3", "attempts": 2,
                                     "limits": limits.initial()})
        intent, bundle, sha = forge(tmp_path, out, record, kind="resumed", number=7, lease=record["base_sha"],
                                    progress=progress, ready=True)
    # As prepare records a GitHub checkout; materialize makes it the rebuilt repository's origin.
    (out / prep.RECORD).write_text(json.dumps({**record, "origin": "https://github.com/a/fork.git"}))
    calls, real = [], repo_ops.run

    def transport(cmd, cwd=None, timeout=3600, input=None, env=None):
        if cmd[:2] in (["git", "push"], ["git", "ls-remote"]):
            return 0, "", ""
        if cmd[0] != "gh":
            return real(cmd, cwd, timeout, input, env)
        calls.append((" ".join(cmd[1:3]), Path(cwd), (env or {}).get("GH_REPO"), (env or {}).get("GH_HOST")))
        if cmd[1:3] == ["pr", "create"]:
            return 0, "https://github.com/a/fork/pull/3\n", ""
        if cmd[1:3] == ["pr", "view"]:
            return 0, json.dumps(pr), ""
        return 0, "[]", ""

    monkeypatch.setattr(repo_ops, "run", transport)
    monkeypatch.setattr(publish, "run", transport)
    assert checked_publish(monkeypatch, tmp_path, out, intent, bundle) == 0
    assert ("pr create" if kind == "pr" else "pr ready") in [c[0] for c in calls]
    rebuilt = (tmp_path / "publish" / "plugin").resolve()
    assert {c[1:] for c in calls} == {(rebuilt, "a/fork", "github.com")}


@pytest.mark.parametrize("given", [[], ["--prep", "p"]])
def test_checked_publishing_takes_all_its_arguments(monkeypatch, capsys, given):
    """No unchecked publish: a write recorded beside agent-edited code is rebuilt from prepare's record."""
    with pytest.raises(SystemExit) as e:
        main(monkeypatch, "publish", "--intent", "i.json", *given)
    assert e.value.code == 2 and "are required" in capsys.readouterr().err
