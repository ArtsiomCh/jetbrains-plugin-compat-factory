"""Exercise the two isolated jobs against real Git objects without calling a provider or GitHub."""
import json
import sys
from copy import deepcopy
from dataclasses import replace

import pytest
import run

from factory import agents, confirmation, limits, nodes, pause, prep, publish
from factory.orchestration.review import Checks, round_id
from factory.orchestration.sessions import Turn
from test_prep import git, plugin, prepared, resumed_prepared
from test_runtime import Script


def revision(head, sha):
    concerns = [dict(n=n, kind=kind, reviewer="claude", text=f"issue {n}")
                for n, kind in enumerate(("correctness", "compatibility", "tests"), 1)]
    reviewer = dict(role="required", reviewer="claude", verdict="request_changes", summary="Findings")
    answers = {str(n): dict(status="fixed", text="changed") for n in (1, 2, 3)}
    state = dict(auto_gate=True, build_ok=True, problems=[], reviewed_sha=head, verified_sha=sha,
                 review_trusted=True, review=dict(concerns=concerns, reviews=[reviewer], skipped=""),
                 limits=dict(limits.initial(), hold=True, decisions=4), answers=answers)
    items = [dict(n=n, action="duplicate" if n == 2 else "accepted", reason="valid",
                  duplicate_of=1 if n == 2 else None) for n in (1, 2, 3)]
    state["coordination"] = dict(round=round_id(state), items=items)
    return state


def checks(*numbers, unresolved=()):
    return dict(items=[dict(n=n, confirmed=n not in unresolved, reason="checked") for n in numbers])


def test_exception_revision_confirmed_without_publishing_prior_history(plugin, tmp_path, monkeypatch):
    work, _ = plugin
    record, out = prepared(plugin, monkeypatch, tmp_path)
    repo = tmp_path / "confirm"
    prep.materialize(record, out, repo, None)
    fp = "e" * 64
    branch = "exception/" + fp
    record.update(branch=branch, state=record["state"] | dict(exception={"fingerprint": fp}, branch=branch))
    git(work, "checkout", "-qb", branch)
    source = work / "src/main/kotlin/Editor.kt"
    source.parent.mkdir(parents=True)
    versions = []
    for value in (2, 3):
        source.write_text(f"val a = {value}\n")
        git(work, "add", "src")
        versions.append(publish.exception_commit(work, record["base_sha"], git(work, "write-tree"), write=True))
        git(work, "update-ref", "HEAD", versions[-1])
    path = tmp_path / "intent"
    state = record["state"] | revision(*versions) | dict(
        worktree=str(work), intent_file=str(path), pinned_base=record["base_sha"], attempts=2, has_changes=True)
    state["coordination"]["round"] = round_id(state)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    nodes.open_pr(state)
    summary = (tmp_path / "summary").read_text(encoding="utf-8")
    assert "review held" in summary and "issue 1" in summary and "issue 3" in summary
    raw = publish.load(path)
    assert raw.held and raw.evidence
    run.bundle_result(path, work)
    monkeypatch.setattr(confirmation, "_context", lambda: ["run"])
    monkeypatch.setenv("FACTORY_REVIEWER", "codex")
    reviewer = Script(checks(1, 2, 3))
    monkeypatch.setattr(confirmation.sessions, "session", reviewer)
    receipt = confirmation.confirm(raw, record, repo, run.result_bundle(path))
    assert receipt["confirmed"] and "val a = 2" in reviewer.calls[0][1]
    monkeypatch.setenv("FACTORY_CONFIRMATION", json.dumps(receipt, separators=(",", ":")))
    monkeypatch.setenv("FACTORY_REGRESSION", publish.regression_receipt(record, versions[-1]))
    approved, _ = publish.checked(raw, record, repo, run.result_bundle(path))
    assert publish.is_ready(approved)
    assert git(repo, "rev-list", f"{record['base_sha']}..{approved.sha}") == versions[-1]


@pytest.mark.parametrize("resumed", [False, True])
def test_trusted_jobs(plugin, tmp_path, monkeypatch, resumed):
    if resumed:
        record, out, _ = resumed_prepared(plugin, monkeypatch, tmp_path, counts=limits.initial())
    else:
        record, out = prepared(plugin, monkeypatch, tmp_path)
    work, wt = tmp_path / "compute", tmp_path / "wt"
    prep.materialize(record, out, work, wt)
    for version in (2, 3):
        (wt / "A.kt").write_text(f"val a = {version}\n")
        git(wt, "commit", "-qam", "revision")
    reviewed, final = git(wt, "rev-parse", "HEAD^"), git(wt, "rev-parse", "HEAD")
    path, bundle, output = tmp_path / "intent", tmp_path / "result.bundle", tmp_path / "output"
    git(work, "bundle", "create", str(bundle), f"refs/heads/{record['branch']}")
    state = record["state"] | revision(reviewed, final) | dict(
        worktree=str(wt), intent_file=str(path), pinned_base=record["base_sha"], attempts=2, charged_attempts=2)
    monkeypatch.setattr(nodes.transcripts, "secret_values", lambda: ["private-detail"])
    state["coordination"]["items"][0]["reason"] = "valid private-detail"
    state["coordination"]["round"] = round_id(state)
    nodes.open_pr(state)
    raw = publish.load(path)
    assert raw.held and raw.evidence and "private-detail" not in path.read_text()
    with pytest.raises(publish.Refused, match="limits"):
        publish.checked(replace(raw, limits={}), record, work, bundle)
    with pytest.raises(publish.Refused, match="hold"):
        publish.checked(replace(raw, held=False, draft=False, ready=resumed), record, work, bundle)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("PREP_SHA", prep._sha256(out / prep.RECORD))
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("FACTORY_WORKFLOW_SHA", "c" * 40)
    monkeypatch.setenv("FACTORY_REVIEWER", "codex")
    reviewer = Script(checks(3, 2, 1, unresolved=(3,)))
    monkeypatch.setattr(confirmation.sessions, "session", reviewer)
    repo = tmp_path / "confirm"
    monkeypatch.setattr(sys, "argv", ["confirmation", "--intent", str(path), "--prep", str(out),
                                      "--bundle", str(bundle), "--repo", str(repo)])
    with monkeypatch.context() as m:
        m.setenv("PREP_SHA", "0" * 64)
        with pytest.raises(SystemExit):
            confirmation.main()
        assert not reviewer.calls and not output.exists()
    confirmation.main()
    assert not (repo / "A.kt").exists()
    assert reviewer.sessions == [("codex", Checks)] and len(reviewer.calls) == 1
    assert "val a = 1" in reviewer.calls[0][1] and "val a = 2" in reviewer.calls[0][1]
    receipt = output.read_text().strip().removeprefix("receipt=")
    assert json.loads(receipt)["confirmed"] is True
    monkeypatch.setenv("FACTORY_CONFIRMATION", receipt)
    target = tmp_path / "publish"
    prep.materialize(record, out, target, None)
    ready, _ = publish.checked(raw, record, target, bundle)
    assert publish.is_ready(ready) and not ready.held and "Draft for a human" not in ready.body
    assert not (target / "A.kt").exists()
    if resumed:
        pending = publish._progress_block(ready, pause.parse(ready.prior_body), ready.lease, final)
        assert pause.parse(pending).limits == dict(raw.limits, spent=True, hold=True)
    held, _ = publish.candidate(raw, record, target, bundle)

    def stays_draft(intent=raw, proof=receipt, data=record):
        result = confirmation.apply_receipt(intent, held, data, target, proof)
        assert result.held and not publish.is_ready(result)

    for proof in ("", "true", "{}", receipt + "x", receipt.replace("true", "false")):
        stays_draft(proof=proof)
    changed = deepcopy(raw)
    changed.evidence["round"]["answers"]["1"]["text"] = "different"
    stays_draft(changed)
    changed = deepcopy(raw)
    changed.evidence["items"][0]["reason"] = "different"
    stays_draft(changed)
    stays_draft(replace(raw, stop="job_time"))
    stays_draft(replace(raw, pinned_base="a" * 40))
    stays_draft(data=record | {"state": record["state"] | {"limits": dict(limits.initial(), hold=True)}})
    with monkeypatch.context() as m:
        m.setenv("GITHUB_RUN_ID", "124")
        stays_draft()
    with monkeypatch.context() as m:
        m.setattr(agents, "MAX_DIFF_CHARS", 20)
        with pytest.raises(ValueError):
            confirmation._diff(target, reviewed, final)
    monkeypatch.setattr(publish, "ready_issues", lambda *a: ["disabled test"])
    stays_draft()


@pytest.mark.parametrize("bad", ["spent", "inherited", "stale", "declined", "truncated", "missing",
                                "untrusted", "duplicate", "rejected", "unverified", "revised"])
def test_ineligible_evidence_is_not_exported(bad):
    state = revision("a" * 40, "b" * 40)
    assert confirmation.export(state, "b" * 40)
    if bad == "spent":
        state["limits"]["spent"] = True
    elif bad == "inherited":
        state["coordination"]["inherited_hold"] = True
    elif bad == "stale":
        state["review"]["concerns"][0]["text"] = "changed"
    elif bad == "declined":
        state["answers"]["2"]["status"] = "declined"
    elif bad == "truncated":
        state["answers"]["1"]["text"] = "x" * agents.MAX_ANSWER_CHARS
    elif bad == "missing":
        del state["answers"]["3"]
    elif bad == "untrusted":
        state["review_trusted"] = False
    elif bad == "duplicate":
        state["coordination"]["items"][1]["duplicate_of"] = 2
    elif bad == "rejected":
        state["coordination"]["items"][0]["action"] = "rejected"
    elif bad == "unverified":
        state["build_ok"] = False
    else:
        state["revised"] = True
    assert not confirmation.export(state, "b" * 40)


@pytest.mark.parametrize("reply", [checks(1), checks(1, 2, 2), checks(1, 2, 3, 4),
                                   Turn(None, "timeout", {}, 1, False), checks(1, 2, 3, unresolved=(2,))])
def test_failed_or_incomplete_check_cannot_confirm(monkeypatch, reply):
    raw = publish.Intent("pr", "", "", held=True, draft=True, evidence={"test": True})
    monkeypatch.setattr(publish, "candidate", lambda *a: (raw, None))
    claims, held = confirmation._claims(confirmation.export(revision("a" * 40, "b" * 40), "b" * 40))
    monkeypatch.setattr(confirmation, "_candidate", lambda *a: ("digest", claims, held, "full", "revision"))
    monkeypatch.setenv("FACTORY_REVIEWER", "claude")
    script = Script(reply)
    monkeypatch.setattr(confirmation.sessions, "session", script)
    if reply == checks(1, 2, 3, unresolved=(2,)):
        assert confirmation.confirm(raw, {}, None, None)["confirmed"] is False
    else:
        with pytest.raises(ValueError):
            confirmation.confirm(raw, {}, None, None)
    assert script.sessions == [("claude", Checks)] and len(script.calls) == 1
