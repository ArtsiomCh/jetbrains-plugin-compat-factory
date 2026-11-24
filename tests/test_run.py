import sys

import pytest

import run
from factory.repo_ops import SetupError

ARGS = ["--repo", ".", "--base", "master", "--channel", "eap", "--target-build", "263.1", "--also-fix", "deprecated"]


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
    assert out.read_text() == f"earlier=1\nwork={work}\ntarget_build=263.1\ntarget_version=2026.3\n"
    assert f"work={work} target_build=263.1" in capsys.readouterr().out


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


def test_detect_doesnt_retry_a_setup_error(monkeypatch):
    calls = []
    monkeypatch.setattr(run, "detect_target", lambda inp: calls.append(1) or (_ for _ in ()).throw(SetupError("no gh")))
    with pytest.raises(SetupError):
        run.detect({}, wait=0)
    assert len(calls) == 1
