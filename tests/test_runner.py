import sqlite3
import subprocess
import sys

import pytest

import run
from factory import nodes, publish
from factory.graph import Runner
from factory.repo_ops import SetupError
from factory.snapshots import checkout_lock, database


def test_checkout_lock_excludes_another_process_and_releases_on_exit(tmp_path):
    repo = tmp_path / "checkout"
    probe = """from factory.snapshots import checkout_lock
import sys
with checkout_lock(sys.argv[1]):
    print("acquired")
"""
    cmd = [sys.executable, "-c", probe, str(repo)]
    with checkout_lock(repo):
        blocked = subprocess.run(cmd, capture_output=True, text=True)
        assert blocked.returncode and "Cannot lock checkout" in blocked.stderr
    assert subprocess.check_output(cmd, text=True).strip() == "acquired"


def test_snapshot_round_trips_lone_surrogates(tmp_path):
    with database(str(tmp_path / "run.db")) as db:
        Runner({"history": ["bad byte \udcff"]}, db=db, thread="t").save()
        assert Runner.load(db, "t").state["history"] == ["bad byte \udcff"]


def test_retry_and_append_preserve_the_prepared_run(tmp_path, monkeypatch):
    calls = []

    def review(state):
        calls.append(state["history"][:])
        if len(calls) == 1:
            raise RuntimeError("network")
        return {"review": {"concerns": []}, "history": ["review"], "timeline": [{"event": "review"}]}

    monkeypatch.setattr(nodes, "review", review)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    with database(str(tmp_path / "run.db")) as db:
        runner = Runner({"history": ["seed"], "timeline": [{"event": "verify"}]}, "review", db, "t")
        runner.run()
        assert calls == [["seed"], ["seed"]]
        saved = Runner.load(db, "t")
        assert saved.step == "human_gate"
        assert saved.state["history"] == ["seed", "review"]
        assert [e["event"] for e in saved.state["timeline"]] == ["verify", "review"]
        assert db.execute("select count(*) from runs").fetchone() == (1,)


def test_legacy_database_is_left_alone(tmp_path):
    path = str(tmp_path / "old.db")
    with sqlite3.connect(path) as conn:
        conn.execute("create table checkpoints (id)")
        with pytest.raises(SetupError, match="old version"), database(path):
            pytest.fail()
        assert conn.execute("select name from sqlite_master").fetchall() == [("checkpoints",)]


def test_controlled_pause_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(nodes, "fix", lambda state: {"agent_unavailable": "quota", "work_to_ship": True,
                                                    "coder_limit": {"cli": "codex"}, "attempt_result": "not_started"})
    monkeypatch.setattr(nodes, "pause", lambda state: {"status": "paused", "pr_url": "u"})
    with database(str(tmp_path / "run.db")) as db:
        Runner({"auto_gate": True}, "fix", db, "t").run()
        saved = Runner.load(db, "t")
        assert saved.step == "end" and saved.state["status"] == "paused"
        assert saved.state["pr_url"] == "u" and "attempts" not in saved.state


def test_tag_recovery_checks_the_exact_commit(monkeypatch):
    intent = publish.Intent(kind="tag", worktree=".", done="checked", tag="compat-checked/263.1", sha="a" * 40)
    monkeypatch.setattr(publish, "sh", lambda *a, **k: pytest.fail("repeated push"))
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **k: f"{intent.sha}\trefs/tags/{intent.tag}\n")
    assert publish.reconcile(intent, "")["status"] == "already_compatible"
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **k: f"{'b' * 40}\trefs/tags/{intent.tag}\n")
    with pytest.raises(publish.Refused, match="another commit"):
        publish.reconcile(intent, "")


@pytest.mark.parametrize("charged", [0, 1])
def test_returned_worker_settles_the_charge_before_verification(tmp_path, monkeypatch, charged):
    def worker(state):
        state["_reserve"](1, 0)
        assert Runner.load(db, "t").state["charged_attempts"] == 1
        return {"attempts": 1, "charged_attempts": charged, "attempt_result": "unfinished"}

    def verify(state):
        raise KeyboardInterrupt

    monkeypatch.setattr(nodes, "fix", worker)
    monkeypatch.setattr(nodes, "verify", verify)
    with database(str(tmp_path / "run.db")) as db:
        with pytest.raises(KeyboardInterrupt):
            Runner({"attempts": 0}, "fix", db, "t").run()
        saved = Runner.load(db, "t")
        assert saved.step == "verify" and saved.state["charged_attempts"] == charged
        assert not saved.state.get("history")


def test_retry_never_reopens_a_closed_pr(monkeypatch):
    intent = publish.Intent(kind="pr", worktree=".", done="opened", branch="compat/263.1",
                            base="main", sha="a" * 40)
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **k: "")
    monkeypatch.setattr(publish, "head_prs", lambda *a: [{"headRefName": intent.branch, "state": "CLOSED",
                                                         "headRefOid": intent.sha, "url": "u"}])
    monkeypatch.setattr(publish, "execute", lambda *a, **k: pytest.fail("repeated write"))
    assert publish.reconcile(intent, "")["status"] == "already_handled"


def test_resume_without_action_recovers_only_the_saved_step(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / "run.db")
    with database(path) as db:
        Runner({"self_eval": "off", "verify_only": True}, "verify", db, "t").save()
    argv = ["run.py", "--db", path, "resume", "--thread", "t"]
    for action in ("approve", "reject"):
        monkeypatch.setattr(sys, "argv", [*argv, "--action", action])
        with pytest.raises(SetupError, match="No pending human gate"):
            run.main()
    monkeypatch.setattr(nodes, "verify", lambda state: {"build_ok": True})
    monkeypatch.setattr(sys, "argv", argv)
    assert run.main() == 0
    assert "status=verified" in capsys.readouterr().out
    with pytest.raises(SetupError, match="finished"):
        run.main()


def test_only_reject_can_close_a_gate_with_a_missing_worktree(tmp_path, monkeypatch):
    path = str(tmp_path / "run.db")
    wt = tmp_path / "missing"
    with database(path) as db:
        Runner({"self_eval": "off", "worktree": str(wt), "repo_path": str(tmp_path)},
               "human_gate", db, "t").save()
    monkeypatch.setattr(run, "check_remote", lambda *args: None)
    monkeypatch.setattr(nodes, "open_pr", lambda state: pytest.fail("unexpected publication"))
    argv = ["run.py", "--db", path, "resume", "--thread", "t"]
    for action in ("approve", "revise", "retry_review", None):
        monkeypatch.setattr(sys, "argv", [*argv, "--action", action] if action else argv)
        with pytest.raises(SetupError, match="Missing worktree"):
            run.main()
    monkeypatch.setattr(Runner, "checkout_identity", lambda self: pytest.fail("unexpected checkout access"))
    monkeypatch.setattr(run, "check_remote", lambda *args: pytest.fail("unexpected remote access"))
    monkeypatch.setattr(sys, "argv", [*argv, "--action", "reject"])
    assert run.main() == 0
    assert not wt.exists()
    with database(path) as db:
        saved = Runner.load(db, "t")
        assert saved.step == "end" and saved.state["status"] == "rejected"
        assert saved.state["history"] == ["Maintainer: reject", "Stopped by maintainer"]
    with pytest.raises(SetupError, match="finished"):
        run.main()


def test_resume_finishes_saved_rejection_without_checkout(tmp_path, monkeypatch):
    path = str(tmp_path / "run.db")
    with database(path) as db:
        Runner({"self_eval": "off", "repo_path": str(tmp_path / "missing"),
                "worktree": str(tmp_path / "gone")}, "human_gate", db, "t").save()
    argv = ["run.py", "--db", path, "resume", "--thread", "t"]
    monkeypatch.setattr(run, "check_remote", lambda *args: pytest.fail("unexpected remote access"))
    monkeypatch.setattr(sys, "argv", [*argv, "--action", "reject"])
    with monkeypatch.context() as crash:
        crash.setattr(nodes, "finish", lambda state: sys.exit(1))
        with pytest.raises(SystemExit):
            run.main()
    monkeypatch.setattr(sys, "argv", [*argv, "--action", "approve"])
    with pytest.raises(SetupError, match="No pending human gate"):
        run.main()
    monkeypatch.setattr(sys, "argv", argv)
    assert run.main() == 0
    with database(path) as db:
        saved = Runner.load(db, "t")
        assert saved.step == "end" and saved.state["status"] == "rejected"
        assert saved.state["history"] == ["Maintainer: reject", "Stopped by maintainer"]


@pytest.mark.parametrize("action,pending", [("approve", None), ("reject", {"kind": "pr"})])
def test_resume_requires_checkout_for_other_done_snapshots(tmp_path, monkeypatch, action, pending):
    path = str(tmp_path / "run.db")
    with database(path) as db:
        Runner({"status": "running", "decision": {"action": action}, "worktree": str(tmp_path / "gone")},
               "done", db, "t", pending=pending).save()
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", path, "resume", "--thread", "t"])
    with pytest.raises(SetupError, match="Missing worktree"):
        run.main()


def test_resume_approves_the_saved_gate_once(tmp_path, monkeypatch):
    path = str(tmp_path / "run.db")
    with database(path) as db:
        Runner({"self_eval": "off", "history": ["reviewed"]}, "human_gate", db, "t").save()
    seen = []
    monkeypatch.setattr(nodes, "open_pr", lambda state: seen.append(state["decision"]) or {"status": "pr_opened"})
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", path, "resume", "--thread", "t", "--action", "approve"])
    assert run.main() == 0
    with pytest.raises(SetupError, match="finished"):
        run.main()
    assert seen == [{"action": "approve", "note": ""}]
    assert run.selfeval.checkpoint(path, "t")["history"] == ["reviewed", "Maintainer: approve"]
