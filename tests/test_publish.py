"""The GitHub write as data (factory/publish.py) and `run.py publish`; the writes themselves are tested
in test_pause (resumed PRs, hand-over), test_infra (push, tag) and test_cleanup."""
import json
import os
import sys

import pytest

import run
from factory import limits, nodes, publish
from factory import pause as pause_mod

SHA = "c" * 40


@pytest.mark.parametrize("retry", [publish.execute, publish.reconcile])
@pytest.mark.parametrize("change", [{}, {"isDraft": False}, {"labels": []}, {"title": "edited"},
                                    {"body": "edited"}, {"state": "CLOSED"}, {"baseRefName": "other"},
                                    {"headRefOid": "b" * 40}, {"body": "other operation"}, {"body": "edited text"},
                                    {"body": "other run"}, {"body": "bad attempt"}])
def test_first_pause_retry_never_writes_to_an_existing_pr(monkeypatch, retry, change):
    intent = publish.Intent("pr", "wt", "Paused {url}", sha=SHA, branch="compat/263.1", base="main",
                            draft=True, label=pause_mod.LABEL, title="[paused] title", body="text", op="a" * 32)
    monkeypatch.setattr(publish, "rev", lambda *args: SHA)
    monkeypatch.setattr(publish, "factory_sha", lambda: SHA)
    monkeypatch.setattr(publish, "current_remote", lambda: "origin")
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **kw: f"{SHA}\trefs/heads/{intent.branch}")
    listed = dict(number=9, url="u/9", headRefName=intent.branch, headRefOid=SHA, baseRefName="main", state="OPEN")
    monkeypatch.setattr(publish, "head_prs", lambda *args: [listed])
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    body = publish._initial_pr(intent).body
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    detail = dict(listed, isDraft=True, labels=[{"name": intent.label}], title=intent.title, body=body)
    detail.update(change)
    if change.get("body") == "other operation":
        detail["body"] = body.replace(intent.op, "b" * 32)
    if change.get("body") == "edited text":
        detail["body"] = "edited " + body
    if change.get("body") == "other run":
        detail["body"] = body.replace('"github_run_id":"123"', '"github_run_id":"456"')
    if change.get("body") == "bad attempt":
        detail["body"] = body.replace('"github_run_attempt":"1"', '"github_run_attempt":"bad"')
    monkeypatch.setattr(publish, "pr_view", lambda *args: detail)
    for name in ("sh", "add_label", "update_pr"):
        monkeypatch.setattr(publish, name, lambda *a, **kw: pytest.fail("unexpected write"))
    if change:
        with pytest.raises(publish.Refused):
            retry(intent, "")
    else:
        assert retry(intent, "") == {"status": "paused", "pr_url": "u/9", "history": ["Paused u/9"]}


@pytest.fixture
def head(monkeypatch):
    monkeypatch.setattr(nodes, "head_sha", lambda wt: SHA)


def state(**over):
    return {"worktree": "wt", "branch": "compat/263.1", "base_branch": "main", "target_build": "263.1",
            "target_version": "2026.3", "auto_gate": True, "attempts": 1, "history": [], **over}


@pytest.mark.parametrize("node, extra, status", [
    ("open_pr", {}, "pr_opened"),
    ("escalate", {}, "escalated"),
    ("pause", {"out_of_time": True, "work_to_ship": True}, "paused"),
    ("hand_over", {"resume": {"number": 9, "url": "u", "head": SHA}, "hand_over": "conflicts"}, "handed_over"),
    ("no_changes", {}, "already_compatible"),
])
def test_each_write_round_trips_and_names_its_status(head, tmp_path, node, extra, status):
    path = tmp_path / "intent.json"
    update = getattr(nodes, node)(state(intent_file=str(path), run_id="a" * 32, **extra))
    assert update["status"] == publish.PENDING
    intent = publish.load(path)
    assert publish.status(intent) == status and intent.op == "a" * 32  # every kind names its run
    publish.record(intent, path)
    assert publish.load(path) == intent  # recorded again (a NET_RETRY): replaced, not appended


@pytest.mark.parametrize("resumed", [False, True])
def test_a_held_orchestration_write_cannot_claim_readiness(head, monkeypatch, tmp_path, resumed):
    from dataclasses import replace

    path = tmp_path / "intent.json"
    counts = dict(limits.initial(), decisions=4, spent=True, hold=True)
    s = state(intent_file=str(path), run_id="a" * 32, limits=counts,
              review={"reviews": [], "skipped": "", "concerns": [
                  {"n": 1, "reviewer": "claude", "kind": "compatibility", "text": "problem"}]},
              answers={"1": {"status": "fixed", "text": "claimed"}})
    if resumed:
        s["resume"] = {"number": 9, "url": "u", "head": SHA}
    nodes.open_pr(s)
    intent = publish.load(path)
    assert intent.held and not publish.is_ready(intent)
    forged = replace(intent, held=False, draft=False, ready=resumed)
    with pytest.raises(publish.Refused, match="hold"):
        publish.checked(forged, {"state": s, "verify_only": False}, tmp_path, None)
    with pytest.raises(publish.Refused, match="held"):
        nodes.publish_intent(s, forged, {}, retry=True)


def test_a_recorded_write_carries_no_credential(head, monkeypatch, tmp_path):
    """Agent output, review concerns and a CLI's message all reach the PR body; one redaction covers them."""
    token = "sk-ant-oat01-" + "z" * 40
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", token)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    path = tmp_path / "intent.json"
    nodes.escalate(state(intent_file=str(path), run_id="a" * 32, history=[f"Agent said {token}"],
                         review={"reviews": [{"reviewer": "codex:x", "role": "required", "verdict": "request_changes",
                                              "summary": token}], "skipped": "",
                                 "concerns": [{"n": 1, "reviewer": "codex:x", "kind": "other", "text": token}]},
                         answers={"1": {"status": "declined", "text": token}}))
    text = path.read_text(encoding="utf-8")
    assert token not in text and "[REDACTED]" in text


def test_a_resumed_write_carries_no_credential_and_its_block_still_parses(head, monkeypatch, tmp_path):
    """The progress block is rendered from intent.progress at publish time, in a job without the logins."""
    token = "sk-ant-oat01-" + "z" * 40
    key = "-----BEGIN KEY-----\n" + "k" * 30 + "\n-----END KEY-----"
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", token)
    monkeypatch.setenv("SIGNING_PRIVATE_KEY", key)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    path = tmp_path / "intent.json"
    nodes.escalate(state(intent_file=str(path), run_id="a" * 32, resume={"number": 9, "url": "u", "head": SHA},
                         also_fix=["deprecated"], reviewed_sha=SHA,
                         review={"reviews": [], "skipped": "", "concerns": [
                             {"n": 1, "reviewer": "codex:x", "kind": "other", "text": f"see <{token}>"}]},
                         leftover_reasons={"use A": "x" * 190 + token}, history=[f"said {key}"]))
    text = path.read_text(encoding="utf-8")
    assert token not in text and "k" * 30 not in text
    intent = publish.load(path)
    for env in ("CLAUDE_CODE_OAUTH_TOKEN", "SIGNING_PRIVATE_KEY"):  # the publish job has neither
        monkeypatch.delenv(env)
    prior = pause_mod.Paused(build="263.1", version="2026.3", channel="release", also_fix=["deprecated"],
                             attempts=1, role="time", cli="", reason="", resets_at=None, paused_at=1.0, head=SHA)
    block = publish._progress_block(intent, prior, SHA)
    assert token[:20] not in block and pause_mod.parse(block).leftover_reasons
    assert pause_mod.parse(block).round["concerns"][0]["text"].startswith("see <")


def test_a_first_pause_block_survives_redaction(head, monkeypatch, tmp_path):
    """A credential that also appears in the block's typed fields mustn't break it (only texts are redacted)."""
    monkeypatch.setenv("PUBLISH_TOKEN", "compat-factory-state")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    path = tmp_path / "intent.json"
    nodes.pause(state(intent_file=str(path), run_id="a" * 32, out_of_time=True, work_to_ship=True))
    assert pause_mod.parse(publish.load(path).body).attempts == 1


def test_the_run_log_carries_no_credential(monkeypatch, capsys):
    token = "ghs_" + "q" * 36
    monkeypatch.setenv("GH_TOKEN", token)
    run.log("detect_target", [f"oops {token}"])
    assert capsys.readouterr().out == "[detect_target] oops [REDACTED]\n"


def test_a_pause_keeps_paused_at_only_when_published(head, monkeypatch, tmp_path):
    """A resumed PR taken over during the run (unlabelled): nothing published, nothing of the node's kept."""
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: {"number": 9, "url": "u", "state": "OPEN", "isDraft": True,
                                                            "labels": [], "headRefOid": SHA, "baseRefName": "main"})
    s = state(out_of_time=True, work_to_ship=True, resume={"number": 9, "url": "u", "head": SHA})
    update = nodes.pause(s)
    assert update["status"] == "already_handled" and "paused_at" not in update
    assert "paused_at" in nodes.pause({**s, "intent_file": str(tmp_path / "i.json")})


TAG = {"version": 1, "kind": "tag", "worktree": ".", "done": "", "sha": SHA, "tag": "compat-checked/263.1"}


@pytest.mark.parametrize("data, error", [
    ({**TAG, "version": 2}, "version 1"),
    ({**TAG, "kind": "merge"}, "unknown kind"),
    ({**TAG, "status": "pr_opened"}, "unknown field"),
    # An empty source in a push refspec deletes the remote ref.
    ({**TAG, "sha": ""}, "full sha"),
    ({**TAG, "tag": "v1.0"}, "not a checked tag"),
    ({**TAG, "kind": "pr", "branch": "main"}, "not a factory branch"),
    ({**TAG, "kind": "resumed", "branch": "compat/263.1", "number": 9}, "no lease"),
    ({**TAG, "kind": "hand_over", "sha": ""}, "no PR number"),
])
def test_an_unexpected_intent_is_refused(tmp_path, data, error):
    path = tmp_path / "intent.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=error):
        publish.load(path)


@pytest.mark.parametrize("over, error", [
    ({"kind": "pr", "branch": "master"}, "not a factory branch"),
    ({"kind": "pr", "branch": "compat/263"}, "not a factory branch"),  # builds always have a dot
    ({"kind": "pr", "branch": "compat/263.1", "base": "compat/263.1"}, "the PR's base"),
    ({"kind": "resumed", "branch": "main", "number": 9, "lease": SHA, "op": "a" * 32}, "not a factory branch"),
    ({"tag": "v1.0"}, "not a checked tag"),
])
def test_execute_refuses_a_write_outside_the_factorys_refs_before_any_git_call(monkeypatch, over, error):
    """Also for writes no file was loaded for (checked(), an in-process run): nothing on GitHub keeps a
    push off the default branch where branch protection isn't available."""
    calls = []
    monkeypatch.setattr(publish, "sh", lambda *a, **k: calls.append(a))
    data = {k: v for k, v in TAG.items() if k != "version"}
    with pytest.raises(publish.Refused, match=error):
        publish.execute(publish.Intent(**{**data, **over}))
    assert calls == []


@pytest.mark.parametrize("extra", [["--auto-gate"], []])
def test_only_a_prepared_run_records_its_write(monkeypatch, capsys, extra):
    """An intent recorded beside a run that also reached GitHub couldn't be checked against prepare's record."""
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", *extra, "--intent", "i.json"])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == 2 and "--intent needs --from-prep" in capsys.readouterr().err


def from_prep(monkeypatch, tmp_path, intent, *extra):
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", "false")
    monkeypatch.setattr(run.prep, "read", lambda d: {"verify_only": False})
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "f.sqlite"), "start", "--from-prep", "p",
                                      "--repo", str(tmp_path / "w"), "--auto-gate", "--intent", str(intent), *extra])


@pytest.mark.parametrize(("codex", "verify_only", "main", "second", "logged"), [
    ("false", False, "claude:opus:high", "none", True),
    ("true", False, "codex:gpt-6.2-sol:medium", "claude:opus:medium", False),
    ("", True, "", "", False),
])
def test_start_from_prep_configures_ci_reviewer(monkeypatch, tmp_path, capsys, codex, verify_only, main, second,
                                                logged):
    from_prep(monkeypatch, tmp_path, tmp_path / "intent.json")
    monkeypatch.setattr(run.prep, "read", lambda d: {"verify_only": verify_only})

    def seed(runner, record, prep_dir, repo, options):
        assert runner.sessions is (None if verify_only else run.sessions.session)
        assert options.get("orchestrator") == (None if verify_only else "claude:opus:medium")

    monkeypatch.setattr(run, "seed", seed)
    monkeypatch.setattr(run, "drive", lambda *a, **k: "already_handled")
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.delenv("FACTORY_AGENT", raising=False)
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", codex)
    monkeypatch.setenv("FACTORY_REVIEWER", "")
    monkeypatch.setenv("FACTORY_REVIEWER_SECOND", "")
    fallback = "codex:luna:medium" if codex == "true" else "claude:sonnet:medium"
    monkeypatch.setenv("FACTORY_REVIEWER_FALLBACK", fallback)
    assert run.main() == 0
    assert os.environ["FACTORY_REVIEWER"] == main
    assert os.environ["FACTORY_REVIEWER_SECOND"] == second
    assert os.environ["FACTORY_REVIEWER_FALLBACK"] == fallback
    assert ("reviewer: same vendor as the coder\n" in capsys.readouterr().out) is logged


@pytest.mark.parametrize(("available", "tier", "spec", "error"), [
    ("true", "FACTORY_REVIEWER", "cluade:opus", "Unknown agent"),
    ("false", "FACTORY_REVIEWER", "codex", "Set CODEX_AUTH_JSON"),
    ("false", "FACTORY_REVIEWER_SECOND", "codex:gpt-6.2-sol:medium", "Set CODEX_AUTH_JSON"),
    ("false", "FACTORY_REVIEWER_FALLBACK", "codex:gpt-6-luna:high", None),
    ("false", "FACTORY_REVIEWER", "none", None),
    ("true", "FACTORY_REVIEWER_SECOND", "none", None),
])
def test_start_from_prep_validates_reviewer_tiers(monkeypatch, tmp_path, capsys, available, tier, spec, error):
    from_prep(monkeypatch, tmp_path, tmp_path / "intent.json")
    monkeypatch.setattr(run.prep, "read", lambda d: {"verify_only": False})
    seeded = []
    monkeypatch.setattr(run, "seed", lambda *a: seeded.append(True))
    monkeypatch.setattr(run, "drive", lambda *a, **k: "already_handled")
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", available)
    for var in ("FACTORY_REVIEWER", "FACTORY_REVIEWER_SECOND", "FACTORY_REVIEWER_FALLBACK"):
        monkeypatch.setenv(var, spec if var == tier else "")
    if error:
        with pytest.raises(SystemExit, match="2"):
            run.main()
        err = capsys.readouterr().err
        assert tier in err and error in err
        assert not seeded
    else:
        assert run.main() == 0
        assert seeded
        if tier == "FACTORY_REVIEWER_FALLBACK":
            assert f"Ignoring inherited {tier}" in capsys.readouterr().out
            assert os.environ[tier] == "claude:sonnet:high"
        else:
            assert os.environ[tier] == spec


def test_start_drops_an_earlier_runs_intent_and_bundle(monkeypatch, tmp_path):
    stale = tmp_path / "intent.json"
    stale.write_text("{}")
    run.result_bundle(stale).write_text("")
    seen = {}

    def seed(runner, record, prep_dir, repo, options):
        seen["left"] = [p.exists() for p in (stale, run.result_bundle(stale))]
        seen["options"] = options

    monkeypatch.setattr(run, "seed", seed)
    monkeypatch.setattr(run, "drive", lambda *args: "already_handled")
    from_prep(monkeypatch, tmp_path, stale)
    assert run.main() == 0
    assert seen["left"] == [False, False] and seen["options"]["intent_file"] == str(stale.resolve())


def test_a_refused_start_keeps_a_waiting_intent(monkeypatch, tmp_path):
    pending = tmp_path / "intent.json"
    pending.write_text("{}")
    from_prep(monkeypatch, tmp_path, pending, "--thread", "t1")
    with run.snapshots.database(sys.argv[sys.argv.index("--db") + 1]) as db:
        run.Runner({}, "end", db, "t1").save()
    with pytest.raises(SystemExit):
        run.main()
    assert pending.exists()


def test_publish_does_the_recorded_write_and_reports_it(monkeypatch, tmp_path, capsys):
    path = tmp_path / "intent.json"
    publish.record(publish.Intent(kind="tag", worktree=".", done="pushed tag", sha=SHA, tag="compat-checked/263.1"), path)
    monkeypatch.setattr(run.prep, "read", lambda d: {"origin": "/local/remote.git"})
    monkeypatch.setattr(run.prep, "materialize", lambda record, prep_dir, repo, wt: None)
    monkeypatch.setattr(publish, "checked", lambda intent, record, repo, bundle: (intent, None) if bundle is None
                        else pytest.fail("an absent bundle file must reach checked() as None"))
    tries = []

    def execute(intent, lease=None):
        tries.append(intent)
        if len(tries) == 1:
            raise RuntimeError("gh: connection reset")
        return {"status": "already_compatible", "history": [intent.done]}

    monkeypatch.setattr(publish, "execute", execute)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **k: "")
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(sys, "argv", ["run.py", "publish", "--intent", str(path), "--prep", "p",
                                      "--bundle", str(tmp_path / "none.bundle"), "--repo", str(tmp_path / "r")])
    assert run.main() == 0
    assert len(tries) == 2 and tries[1].tag == "compat-checked/263.1"
    assert out.read_text() == "status=already_compatible\npr_url=\n"
    assert "[publish] pushed tag" in capsys.readouterr().out
    # A PR's URL goes to the notify step.
    monkeypatch.setattr(publish, "execute", lambda i, lease=None: {"status": "pr_opened", "pr_url": "https://x/pull/3",
                                                       "history": ["PR opened"]})
    out.write_text("")
    assert run.main() == 0
    assert out.read_text() == "status=pr_opened\npr_url=https://x/pull/3\n"
