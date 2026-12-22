import sys

import pytest

import run
from factory.repo_ops import SetupError

pytestmark = pytest.mark.usefixtures("plugin_cwd")

ARGS = ["--repo", ".", "--base", "master", "--channel", "eap", "--target-build", "263.1", "--also-fix", "deprecated"]


@pytest.fixture(autouse=True)
def offline_reviewer(monkeypatch):
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", "false")


@pytest.mark.parametrize("build", ["263", "253-EAP-SNAPSHOT", "263.1.", "٢٦٣.1"])
def test_a_target_build_publishing_would_refuse_fails_at_the_start(monkeypatch, build):
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", "--target-build", build])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == 2


@pytest.mark.parametrize("status, work", [("running", "true"), ("already_handled", "false")])
def test_detect_prints_a_preview_and_writes_nothing(tmp_path, monkeypatch, capsys, status, work):
    monkeypatch.setattr(run, "detect_target", lambda inp: {
        "status": status, "target_build": "263.1", "target_version": "2026.3",
        "history": ["build 263.1 was already checked"]})
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", *ARGS])
    assert run.main() == 0
    assert f"work={work} target_build=263.1 target_version=2026.3 paused_pr=" in capsys.readouterr().out
    assert not out.exists()


def test_detect_names_the_paused_pr_it_would_pick(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(run, "detect_target", lambda inp: seen.update(inp) or {
        "status": "running", "target_build": "263.1", "target_version": "2026.3",
        "resume": {"number": 7, "url": "u", "head": "a" * 40}, "history": []})
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", "--repo", ".", "--paused", "due"])
    run.main()
    assert "paused_pr=7" in capsys.readouterr().out
    assert "base_branch" not in seen


@pytest.mark.parametrize("extra", [["--paused", "due"], ["--auto-gate", "--verify-only", "--paused", "due"]])
def test_resuming_needs_the_auto_gate(monkeypatch, extra):
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", *extra])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == 2


def test_detect_and_start_decide_on_the_same_input(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(run, "detect_target", lambda inp: seen.setdefault("detect", inp) and {"history": []})
    monkeypatch.setattr(run, "drive", lambda graph, inp, config, interactive: seen.setdefault("start", inp) and "done")
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", *ARGS])
    run.main()
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "f.sqlite"), "start", *ARGS, "--auto-gate"])
    run.main()
    assert seen["detect"].pop("remote") == seen["start"]["remote"] == "origin"
    assert seen["detect"].pop("remote_identity") == seen["start"]["remote_identity"]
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
    monkeypatch.setattr(sys, "argv", ["run.py", "--db", str(tmp_path / "f.sqlite"), "start", *ARGS,
                                     "--auto-gate", "--self-eval", "off"])
    assert run.main() == 0
    assert out.read_text() == expected


@pytest.mark.parametrize("retry, error", [
    ("gemini:pro:high", "FACTORY_AGENT_RETRY: Unknown agent"),
    ("codex:gpt-6.2-sol:high", "FACTORY_AGENT_RETRY must name the same CLI as FACTORY_AGENT"),
])
def test_a_malformed_retry_spec_or_one_of_another_coder_fails_at_the_start(monkeypatch, capsys, retry, error):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setenv("FACTORY_AGENT", "claude:opus:medium")
    monkeypatch.setenv("FACTORY_AGENT_RETRY", retry)
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", "--target-build", "263.1"])
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == 2 and error in capsys.readouterr().err


@pytest.mark.parametrize("custom, retry", [
    (False, "claude:opus:high"),
    (True, "codex:gpt-6.2-sol:high"),  # another CLI
    (True, "gemini:pro:high"),  # malformed as well: a custom coder never runs it
])
def test_a_retry_spec_of_the_coders_cli_passes_and_a_custom_coder_skips_the_check(monkeypatch, tmp_path, custom,
                                                                                 retry):
    monkeypatch.setenv("FACTORY_AGENT", "claude:opus:medium")
    if custom:
        monkeypatch.setenv("FACTORY_AGENT_CMD", "my-agent --task {prompt}")
    else:
        monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setenv("FACTORY_AGENT_RETRY", retry)
    monkeypatch.setattr(run, "detect_target", lambda inp: {
        "status": "running", "target_build": "263.1", "target_version": "2026.3", "history": []})
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github_output"))
    monkeypatch.setattr(sys, "argv", ["run.py", "detect", "--repo", "."])
    assert run.main() == 0


def test_detect_doesnt_retry_a_setup_error(monkeypatch):
    calls = []
    monkeypatch.setattr(run, "detect_target", lambda inp: calls.append(1) or (_ for _ in ()).throw(SetupError("no gh")))
    with pytest.raises(SetupError):
        run.detect({}, wait=0)
    assert len(calls) == 1
