import sys

import pytest

import run
from factory.repo_ops import SetupError

ARGS = ["--repo", ".", "--base", "master", "--channel", "eap", "--target-build", "263.1", "--also-fix", "deprecated"]


@pytest.mark.parametrize("build", ["263", "253-EAP-SNAPSHOT", "263.1.", "٢٦٣.1"])
def test_a_target_build_publishing_would_refuse_fails_at_the_start(monkeypatch, build):
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", "--target-build", build])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == 2


@pytest.mark.parametrize("status, work", [("running", "true"), ("already_handled", "false")])
def test_detect_writes_work_and_the_target_to_the_step_output(tmp_path, monkeypatch, capsys, status, work):
    monkeypatch.setattr(run, "detect_target", lambda inp: {
        "status": status, "target_build": "263.1", "target_version": "2026.3",
        "history": ["build 263.1 was already checked"]})
    out = tmp_path / "github_output"
    out.write_text("earlier=1\n")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", *ARGS])
    assert run.main() == 0
    assert out.read_text() == (f"earlier=1\nwork={work}\ntarget_build=263.1\ntarget_version=2026.3\n"
                               "paused_pr=\npaused_head=\n")
    assert f"work={work} target_build=263.1" in capsys.readouterr().out


def test_detect_pins_a_paused_pr_for_start(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "detect_target", lambda inp: {
        "status": "running", "target_build": "263.1", "target_version": "2026.3",
        "resume": {"number": 7, "url": "u", "head": "a" * 40}, "history": []})
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", "--repo", ".", "--paused", "due"])
    run.main()
    assert out.read_text().endswith(f"paused_pr=7\npaused_head={'a' * 40}\n")


@pytest.mark.parametrize("extra", [["--paused", "due"], ["--auto-gate", "--verify-only", "--paused", "due"],
                                   ["--auto-gate", "--paused-pr", "7"]])
def test_resuming_needs_the_auto_gate_and_both_pins(monkeypatch, extra):
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", *extra])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == 2


def test_detect_and_start_decide_on_the_same_input(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(run, "detect_target", lambda inp: seen.setdefault("detect", inp) and {"history": []})
    monkeypatch.setattr(run, "drive", lambda graph, inp, config, interactive: seen.setdefault("start", inp) and "done")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", *ARGS])
    run.main()
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "f.sqlite"), "start", *ARGS, "--auto-gate"])
    run.main()
    assert seen["detect"] == {"repo_path": ".", "base_branch": "master", "product_code": "IIU", "channel": "eap",
                              "target_build": "263.1", "also_fix": ["deprecated"]}
    assert {k: seen["start"][k] for k in seen["detect"]} == seen["detect"]


def test_detect_retries_a_transient_failure(monkeypatch):
    calls = []

    def flaky(inp):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("releases feed timed out")
        return {"status": "running", "history": []}

    monkeypatch.setattr(run, "detect_target", flaky)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert run.detect({}, wait=0) is True and len(calls) == 2


@pytest.mark.parametrize("problems, build_ok, status, rc", [
    ([], True, "verified", 0),
    ([{"kind": "deprecated", "text": "d", "source": "s"}], True, "verified", 0),
    ([], False, "verify_problems", 1),
    ([{"kind": "build", "text": "b", "source": "gradle"}], False, "verify_problems", 1),
    # the verifier exits 0 and still writes a blocking report
    ([{"kind": "compatibility", "text": "c", "source": "s"}], True, "verify_problems", 1),
    ([{"kind": "unverified", "text": "u", "source": "verifier"}], True, "verify_problems", 1),
])
def test_verify_only_fails_on_blocking_problems(monkeypatch, tmp_path, capsys, problems, build_ok, status, rc):
    class Graph:  # paused at the verify-only breakpoint
        def stream(self, inp, config, stream_mode):
            return iter([{"verify": {"history": []}}])

        def get_state(self, config):
            return type("Snap", (), {"next": ("fix",), "values": {"problems": problems, "build_ok": build_ok}})()

    monkeypatch.setattr(run, "build_graph", lambda: type("B", (), {"compile": lambda self, **kw: Graph()})())
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "f.sqlite"), "start", *ARGS, "--verify-only"])
    assert run.main() == rc
    assert f"status={status} " in capsys.readouterr().out
    assert not out.exists()  # no pr_url for the notify step


@pytest.mark.parametrize("values, expected", [
    ({"status": "escalated", "pr_url": "https://github.com/o/r/pull/7"},
     "status=escalated\npr_url=https://github.com/o/r/pull/7\n"),
    ({"status": "already_handled"}, "status=already_handled\npr_url=\n"),
])
def test_start_writes_the_status_and_pr_to_the_step_output(monkeypatch, tmp_path, values, expected):
    class Graph:
        def stream(self, inp, config, stream_mode):
            return iter([{"open_pr": {"history": []}}])

        def get_state(self, config):
            return type("Snap", (), {"next": (), "values": values})()

    monkeypatch.setattr(run, "build_graph", lambda: type("B", (), {"compile": lambda self, **kw: Graph()})())
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "f.sqlite"), "start", *ARGS, "--auto-gate"])
    assert run.main() == 0
    assert out.read_text() == expected


def test_detect_doesnt_retry_a_setup_error(monkeypatch):
    calls = []
    monkeypatch.setattr(run, "detect_target", lambda inp: calls.append(1) or (_ for _ in ()).throw(SetupError("no gh")))
    with pytest.raises(SetupError):
        run.detect({}, wait=0)
    assert len(calls) == 1
