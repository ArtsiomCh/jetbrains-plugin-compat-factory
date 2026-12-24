"""Tests for post-merge / post-close PR evaluation (factory/pr_eval.py)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from factory import pr_eval, publish, quota, selfeval

TREE = Path(__file__).resolve().parents[1]
REPO = "owner/demo-plugin"
HUB = "owner/private-hub"
BOT = "compat-bot[bot]"
SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40
SHA_E = "e" * 40
RUN_ID = "1" * 32


def _prov(**overrides) -> publish.Provenance:
    defaults = dict(
        base_sha=SHA_A,
        head_sha=SHA_B,
        factory_sha=SHA_C,
        run_id=RUN_ID,
        attempts=2,
        mode="compat",
        target_build="263.7307.200",
        github_run_id="123456",
        github_run_attempt="1",
    )
    return publish.Provenance(**{**defaults, **overrides})


def _pr(number: int = 1, *, merged: bool = True, closed_at: str = "2026-12-15T12:00:00Z",
        head_sha: str = SHA_B, base_sha: str = SHA_A, branch: str = "compat/263.7307.200",
        bot: str = "compat-bot[bot]", user_type: str = "Bot", head_repo: str = REPO,
        base_repo: str = REPO, labels: list[str] | None = None, body: str | None = None) -> dict:
    return {
        "number": number,
        "closed_at": closed_at,
        "updated_at": closed_at,
        "merged_at": closed_at if merged else None,
        "user": {"login": bot, "type": user_type},
        "head": {"sha": head_sha, "ref": branch, "repo": {"full_name": head_repo} if head_repo else None},
        "base": {"sha": base_sha, "ref": "main", "repo": {"full_name": base_repo} if base_repo else None},
        "labels": [{"name": name} for name in (labels or [])],
        "body": _prov().render() if body is None else body,
    }


def _commit(sha: str, parents: list[str], message: str = "fix") -> dict:
    return {"sha": sha, "parents": [{"sha": p} for p in parents], "commit": {"message": message}}


def _live(case: dict, **overrides) -> dict:
    """The PR as GitHub reports it when comment rechecks it."""
    return {"state": "closed", "closed_at": case["closed_at"], "head": {"sha": case["final_head"]},
            "labels": [], **overrides}


# ---------------------------------------------------------------- compare

def test_compare_unchanged_identical_head():
    res = pr_eval.compare(SHA_B, SHA_B, [])
    assert res == {"status": "unchanged", "reason": "", "commits": [], "base_merges": 0}


def test_compare_human_commits_added():
    commits = [
        _commit(SHA_B, [SHA_A], "factory fix"),
        _commit(SHA_C, [SHA_B], "human tweak"),
        _commit(SHA_D, [SHA_C], "human test"),
    ]
    res = pr_eval.compare(SHA_B, SHA_D, commits)
    assert res["status"] == "changed"
    assert [c["sha"] for c in res["commits"]] == [SHA_C, SHA_D]
    assert res["base_merges"] == 0


def test_compare_excludes_base_only_merge():
    # SHA_E is on base (outside PR commits); SHA_C merges base into factory_head.
    commits = [
        _commit(SHA_B, [SHA_A], "factory fix"),
        _commit(SHA_C, [SHA_B, SHA_E], "Merge branch 'main' into compat/263"),
    ]
    res = pr_eval.compare(SHA_B, SHA_C, commits)
    assert res["status"] == "unchanged"
    assert res["commits"] == []
    assert res["base_merges"] == 1


def test_compare_keeps_human_commit_alongside_base_merge():
    commits = [
        _commit(SHA_B, [SHA_A], "factory fix"),
        _commit(SHA_C, [SHA_B, SHA_E], "Merge branch 'main'"),
        _commit(SHA_D, [SHA_C], "human polish"),
    ]
    res = pr_eval.compare(SHA_B, SHA_D, commits)
    assert res["status"] == "changed"
    assert [c["sha"] for c in res["commits"]] == [SHA_D]
    assert res["base_merges"] == 1


def test_compare_keeps_non_base_merge_commit():
    # Both parents are in the PR's commits (a side branch merged in, not base).
    commits = [
        _commit(SHA_B, [SHA_A], "factory fix"),
        _commit(SHA_C, [SHA_A], "side branch fix"),
        _commit(SHA_D, [SHA_B, SHA_C], "Merge side branch"),
    ]
    res = pr_eval.compare(SHA_B, SHA_D, commits)
    assert res["status"] == "changed"
    assert {c["sha"] for c in res["commits"]} == {SHA_C, SHA_D}
    assert res["base_merges"] == 0


def test_compare_rewritten_history_is_unknown():
    commits = [_commit(SHA_C, [SHA_A], "amended factory fix")]
    res = pr_eval.compare(SHA_B, SHA_C, commits)
    assert res["status"] == "unknown" and res["reason"] == "rewritten"


def test_compare_missing_final_head_is_unknown():
    commits = [_commit(SHA_B, [SHA_A], "factory fix")]
    res = pr_eval.compare(SHA_B, SHA_C, commits)
    assert res["status"] == "unknown" and res["reason"] == "final"


def test_compare_incomplete_list_is_unknown():
    commits = [_commit(SHA_B, [SHA_A], "factory fix"), _commit(SHA_C, [SHA_B], "human")]
    res = pr_eval.compare(SHA_B, SHA_C, commits, complete=False)
    assert res["status"] == "unknown" and res["reason"] == "listed"


# ---------------------------------------------------------------- verify_run

def test_verify_run_accepts_matching_hub_run(monkeypatch):
    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        assert token == "HUB_TOKEN"
        if path.startswith(f"repos/{HUB}/actions/runs/123456/attempts/1/jobs"):
            return {"jobs": [{"name": f"run ({REPO}, owner, demo-plugin, owner__demo-plugin) / publish",
                              "conclusion": "success"}]}
        if path == f"repos/{HUB}/actions/runs/123456":
            return {"repository": {"full_name": HUB}, "path": ".github/workflows/compat-factory.yml@main",
                    "created_at": "2026-12-14T10:00:00Z"}
        raise AssertionError(path)

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    assert pr_eval.verify_run(_prov(), REPO, HUB, "2026-12-15T12:00:00Z") == ""


@pytest.mark.parametrize("case,expected", [
    ("no_id", "names no hub run"),
    ("run_404", "doesn't exist"),
    ("attempt_404", "attempt its marker names doesn't exist"),
    ("wrong_hub", "isn't the hub's"),
    ("wrong_workflow", "isn't a hub run"),
    ("after_close", "started after the PR closed"),
    ("wrong_repo", "didn't publish to this repository"),
    ("publish_failed", "didn't publish to this repository"),
])
def test_verify_run_rejects_spoofed_or_mismatched_hub_run(monkeypatch, case, expected):
    prov = _prov(github_run_id="" if case == "no_id" else "123456")

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        if "/attempts/" in path:
            if case == "attempt_404":
                raise pr_eval.ApiError("not found", status=404)
            target = "owner/other-plugin" if case == "wrong_repo" else REPO
            conclusion = "failure" if case == "publish_failed" else "success"
            return {"jobs": [{"name": f"run ({target}, owner, demo, k) / publish", "conclusion": conclusion}]}
        if case == "run_404":
            raise pr_eval.ApiError("not found", status=404)
        return {
            "repository": {"full_name": "attacker/hub" if case == "wrong_hub" else HUB},
            "path": ".github/workflows/other.yml@main" if case == "wrong_workflow" else ".github/workflows/compat-factory.yml@main",
            "created_at": "2026-12-16T00:00:00Z" if case == "after_close" else "2026-12-14T10:00:00Z",
        }

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    assert expected in pr_eval.verify_run(prov, REPO, HUB, "2026-12-15T12:00:00Z")


# ---------------------------------------------------------------- gather

def test_gather_window_cap_ordering_and_human_context(monkeypatch):
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    secret = "ghs_superSecretTokenValue1234567890"
    monkeypatch.setenv("TEST_TOKEN", secret)

    prs = [
        # Outside 14-day window -> skipped
        _pr(10, closed_at=(now - timedelta(days=15)).isoformat().replace("+00:00", "Z")),
        # Already labelled -> skipped
        _pr(11, closed_at=(now - timedelta(days=1)).isoformat().replace("+00:00", "Z"), labels=[pr_eval.LABEL]),
        # Not opened by the App bot -> skipped
        _pr(12, closed_at=(now - timedelta(days=1)).isoformat().replace("+00:00", "Z"), bot="someone", user_type="User"),
        # Fork PR -> skipped
        _pr(13, closed_at=(now - timedelta(days=1)).isoformat().replace("+00:00", "Z"), head_repo="fork/demo-plugin"),
        # 4 valid PRs -> oldest 3 picked (20, 21, 22); 23 deferred to next run
        _pr(23, merged=True, head_sha=SHA_B, closed_at=(now - timedelta(days=1)).isoformat().replace("+00:00", "Z")),
        _pr(22, merged=False, head_sha=SHA_B, closed_at=(now - timedelta(days=2)).isoformat().replace("+00:00", "Z")),
        _pr(21, merged=True, head_sha=SHA_C, closed_at=(now - timedelta(days=3)).isoformat().replace("+00:00", "Z")),
        _pr(20, merged=True, head_sha=SHA_B, closed_at=(now - timedelta(days=4)).isoformat().replace("+00:00", "Z")),
    ]

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        if path.startswith(f"repos/{REPO}/pulls?state=closed"):
            return prs
        if path.startswith(f"repos/{REPO}/pulls/20/commits"):
            return [_commit(SHA_B, [SHA_A], "factory")]
        if path.startswith(f"repos/{REPO}/pulls/21/commits"):
            return [_commit(SHA_B, [SHA_A], "factory"),
                    _commit(SHA_C, [SHA_B], f"fix edge case\x07 with {secret}")]
        if path.startswith(f"repos/{REPO}/pulls/22/commits"):
            return [_commit(SHA_B, [SHA_A], "factory")]
        if path.startswith(f"repos/{REPO}/issues/21/comments"):
            return [
                {"user": {"type": "Bot"}, "body": "bot noise", "created_at": "2026-12-14T01:00:00Z"},
                {"user": {"type": "User"}, "author_association": "OWNER",
                 "body": f"Had to fix a crash ({secret})", "created_at": "2026-12-14T02:00:00Z"},
            ]
        if path.startswith(f"repos/{REPO}/pulls/21/reviews"):
            return [{"user": {"type": "User"}, "author_association": "OWNER", "state": "CHANGES_REQUESTED",
                     "body": "Please simplify", "submitted_at": "2026-12-14T01:30:00Z"}]
        if path.startswith(f"repos/{REPO}/issues/22/comments"):
            return [{"user": {"type": "User"}, "author_association": "OWNER",
                     "body": "Superseded by another refactor", "created_at": "2026-12-15T01:00:00Z"}]
        if "/comments" in path or "/reviews" in path:
            return []
        raise AssertionError(path)

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    monkeypatch.setattr(pr_eval, "verify_run", lambda prov, repo, hub, closed_at: "")

    gathered = pr_eval.gather(REPO, HUB, "compat-bot", now=now)
    assert [c["number"] for c in gathered["cases"]] == [20, 21, 22]

    # PR #20: merged unchanged -> label only (no AI)
    c20, c21, c22 = gathered["cases"]
    assert c20["action"] == "label"
    assert c20["comparison"]["status"] == "unchanged"

    # PR #21: merged with human commit + review + comment -> evaluate, secret redacted, control char stripped
    assert c21["action"] == "evaluate"
    assert c21["comparison"]["status"] == "changed"
    assert len(c21["comparison"]["commits"]) == 1
    assert secret not in c21["comparison"]["commits"][0]["message"]
    assert "\x07" not in c21["comparison"]["commits"][0]["message"]
    assert len(c21["comments"]) == 2
    assert c21["comments"][0]["kind"] == "review" and c21["comments"][0]["state"] == "CHANGES_REQUESTED"
    assert c21["comments"][1]["kind"] == "comment" and secret not in c21["comments"][1]["text"]

    # PR #22: closed unmerged, unchanged, with human comment -> evaluate
    assert c22["action"] == "evaluate"
    assert not c22["merged"]
    assert c22["comments"][0]["text"] == "Superseded by another refactor"


def test_gather_closed_unchanged_without_comments_is_label_only(monkeypatch):
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    pr = _pr(30, merged=False, head_sha=SHA_B, closed_at=(now - timedelta(days=1)).isoformat().replace("+00:00", "Z"))

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        if "pulls?state=closed" in path:
            return [pr]
        if "/commits" in path:
            return [_commit(SHA_B, [SHA_A], "factory")]
        return []

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    monkeypatch.setattr(pr_eval, "verify_run", lambda *a: "")
    gathered = pr_eval.gather(REPO, HUB, "compat-bot", now=now)
    assert gathered["cases"][0]["action"] == "label"


def test_gather_already_commented_pr_is_label_only(monkeypatch):
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    pr = _pr(31, merged=True, head_sha=SHA_C, closed_at=(now - timedelta(days=1)).isoformat().replace("+00:00", "Z"))

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        if "pulls?state=closed" in path:
            return [pr]
        if "/commits" in path:
            return [_commit(SHA_B, [SHA_A], "factory"), _commit(SHA_C, [SHA_B], "human fix")]
        if f"issues/31/comments" in path:
            return [{"user": {"type": "Bot", "login": "Compat-Bot[bot]"},
                     "body": f"Earlier explanation\n\n{pr_eval.MARKER}",
                     "created_at": "2026-12-16T01:00:00Z"}]
        return []

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    monkeypatch.setattr(pr_eval, "verify_run", lambda *a: "")
    gathered = pr_eval.gather(REPO, HUB, "compat-bot", now=now)
    assert gathered["cases"][0]["action"] == "label"


# ---------------------------------------------------------------- evaluate

def _sample_case(number: int = 5, *, merged: bool = True, action: str = "evaluate") -> dict:
    return {
        "number": number,
        "merged": merged,
        "closed_at": "2026-12-15T12:00:00Z",
        "base_sha": SHA_A,
        "final_head": SHA_C if merged else SHA_B,
        "provenance": vars(_prov()),
        "comparison": {
            "status": "changed" if merged else "unchanged",
            "reason": "",
            "commits": [{"sha": SHA_C[:12], "message": "Adjust compatibility check"}] if merged else [],
            "base_merges": 0,
        },
        "comments": [{"kind": "comment", "author": "OWNER", "state": "", "at": "2026-12-15T11:00:00Z",
                      "text": "Closed in favour of a broader rewrite."}],
        "comments_total": 1,
        "action": action,
    }


def test_closed_unchanged_with_comment_keeps_private_factory_evidence(monkeypatch):
    body = ("**Review round** (at ddddddd):\n**Concerns and answers:**\n1. Guard secret\n   - **fixed**: queued\n"
            "<!--private-->\n<details><summary>Verifier findings</summary>dump")
    commits = [_commit(SHA_D, [SHA_A], "Original\n\nFactory-Attempt: 1"),
               _commit(SHA_B, [SHA_D], "Queue secret\n\nFactory-Attempt: 2\nFactory-Trigger: build,review")]
    monkeypatch.setattr(pr_eval, "_pages", lambda path, limit: commits if path.endswith("/commits") else
                        [{"user": {"type": "User"}, "body": "<details>secret</details>Remove the queue"}]
                        if "/issues/" in path else [])
    case = pr_eval._case(REPO, _pr(merged=False, body=body), _prov(), ["secret"], BOT)
    entries = pr_eval._evidence(case)
    assert case["action"] == "evaluate" and "commit:1" not in entries
    assert entries["factory:1"]["triggers"] == ["unknown"] and not entries["factory:1"]["after_review"]
    assert entries["factory:2"]["triggers"] == ["build", "review"] and entries["factory:2"]["after_review"]
    assert "queued" in entries["round:1"]["text"] and entries["round:1"]["reviewed_commit"] == SHA_D
    assert all(s not in str(entries) for s in ("secret", "private", "dump"))
    assert selfeval.supported("demonstrated factory:2,round:1,comment:1", entries)
    assert "Remove the queue" in entries["comment:1"]["text"]
    assert selfeval.supported("demonstrated factory:1,comment:1", entries)
    assert not selfeval.supported("demonstrated factory:2,comment:1", entries)
    assert not selfeval.supported("round:1", entries)
    assert not selfeval.supported("demonstrated factory:1,comment:1",
                                  {**entries, "comment:1": {"text": "unverified"}})
    assert not selfeval.supported("demonstrated factory:1,round:1,comment:1", entries)
    assert not selfeval.supported("factory:2", entries)
    assert not selfeval.supported("demonstrated factory:2,round:1", entries)
    raw = _evaluation("Closed after feedback.", "In attempt 2 the coder chose a queue to answer a guard request.")
    raw["evaluation"]["findings"][0]["evidence_pointer"] = "demonstrated factory:2,round:1,comment:1"
    comment, _ = pr_eval.body(case, raw, selfeval.Guard(), TREE)
    assert "coder chose a queue" in str(_query(comment)) and SHA_D not in comment and "queued" not in comment
    assert not pr_eval._case(REPO, _pr(body=body), _prov(), [], BOT)["factory"]
    commits.append(_commit(SHA_C, [SHA_A], "Spoof\n\nFactory-Attempt: 2"))
    assert not pr_eval._case(REPO, _pr(head_sha=SHA_C), _prov(), [], BOT)["factory"]
    commits[-1] = _commit(SHA_C, [SHA_B], "Spoof\n\nFactory-Attempt: 2")
    changed = pr_eval._case(REPO, _pr(head_sha=SHA_C), _prov(), [], BOT)
    assert "Spoof" not in str(changed["factory"]) and "Spoof" in str(changed["comparison"])
    for author in (None, {"type": "Bot"}, {"type": "User"}):
        commits[-1]["author"] = author
        followup = pr_eval._case(REPO, _pr(head_sha=SHA_C), _prov(), [], BOT)
        evidence = pr_eval._evidence(followup)
        assert selfeval.supported("commit:1", evidence)
        assert selfeval.supported("demonstrated factory:1,commit:1", evidence) == (author == {"type": "User"})
    monkeypatch.setattr(pr_eval, "MAX_LISTED_COMMITS", 3)
    assert not pr_eval._case(REPO, _pr(merged=False, body=body), _prov(), [], BOT)["factory"]


def test_factory_budget_and_ambiguous_trailers():
    commits = [_commit(f"{i:040x}", [f"{i-1:040x}"], "x" * 3000 + f"\n\nFactory-Attempt: {i}") for i in range(1, 31)]
    prov = _prov(head_sha=commits[-1]["sha"], attempts=30)
    entries = pr_eval._factory_evidence(prov, commits, "", [])
    assert sum(len(c["message"]) for c in entries.values()) == pr_eval.MAX_FACTORY_TEXT
    assert "factory:30" in entries and "factory:1" not in entries
    commits[0]["commit"]["message"] = "Duplicate\n\nFactory-Attempt: 30"
    assert "factory:30" not in pr_eval._factory_evidence(prov, commits, "", [])
    for i, commit in enumerate(commits, 1):
        commit["commit"]["message"] = f"Change\n\nFactory-Attempt: {i}"
    entries = pr_eval._factory_evidence(prov, commits, "**Review round** (at 0000000):", [])
    assert "round:1" in entries and len(entries) == pr_eval.MAX_COMMITS + 1


def test_evaluate_skips_label_only_and_respects_off(monkeypatch):
    called = []
    monkeypatch.setattr(selfeval, "_evaluate", lambda *a, **kw: called.append(a))

    # Label-only case -> never calls evaluator
    res = pr_eval.evaluate({"version": 1, "repo": REPO, "cases": [_sample_case(action="label")]}, TREE, "auto")
    assert res["results"] == {} and not called

    # Off switch -> note only, no evaluator call
    res = pr_eval.evaluate({"version": 1, "repo": REPO, "cases": [_sample_case(action="evaluate")]}, TREE, "off")
    assert res["results"]["5"]["note"] == "Self-evaluation is off."
    assert not called


def test_evaluate_runs_model_and_filters_unknown_pointers(monkeypatch):
    monkeypatch.setattr(selfeval, "codex_available", lambda: False)
    monkeypatch.setattr(quota, "read", lambda spec, role: quota.Quota(windows={}))
    result = pr_eval.PrEvaluation(
        no_actionable_finding=False,
        explanation="The maintainer added one follow-up commit to tighten a compatibility check.",
        findings=[
            selfeval.Finding(
                stage="fix", kind="missing_context", rule_pointer="docs/design.md#review",
                confidence="medium", observed="The coder missed a runtime edge case.",
                cause="The fix prompt doesn't ask for callers.", proposal="Ask the coder to check callers.",
                evidence_pointer="commit:1", counterfactual="Check callers more carefully.",
            ),
            selfeval.Finding(
                stage="fix", kind="missing_context", rule_pointer="docs/design.md#does-not-exist",
                confidence="low", observed="Bad rule pointer.", cause="", proposal="",
                evidence_pointer="commit:1", counterfactual="Should be dropped.",
            ),
        ],
    )
    prompts = []
    monkeypatch.setattr(selfeval, "_evaluate",
                        lambda spec, prompt, timeout, result_type: prompts.append(prompt) or result)

    out = pr_eval.evaluate({"version": 1, "repo": REPO, "cases": [_sample_case()]}, TREE, "auto")
    prompt = " ".join(prompts[0].split())
    assert prompt.count("at most 400 characters; a longer one is shortened") == 2
    assert "rules is dropped" not in prompt and "is posted on the pull request as plain text" in prompt
    ev = out["results"]["5"]
    assert "Omitted 1 finding" in ev["note"]
    assert len(ev["evaluation"]["findings"]) == 1
    assert ev["evaluation"]["findings"][0]["rule_pointer"] == "docs/design.md#review"


# ---------------------------------------------------------------- comment & Guard

def test_comment_recleans_public_text_posts_comment_and_labels(monkeypatch):
    case = _sample_case(5, merged=True, action="evaluate")
    # Also include a merged-unchanged PR #6 (label only, no comment)
    case_label = _sample_case(6, merged=True, action="label")

    # AI output tries to inject an extra PR #999 (must be ignored: only gather's cases are processed)
    # and puts the plugin repository in a finding's text (redacted in place by Guard).
    results = {
        "5": {
            "note": "Evaluated.",
            "evaluation": {
                "no_actionable_finding": False,
                "explanation": "The maintainer added a small follow-up commit to `SecretGizmo.run()`.",
                "findings": [{
                    "stage": "fix", "kind": "missing_context", "rule_pointer": "docs/design.md#review",
                    "confidence": "medium",
                    "observed": f"{REPO} needed an extra check in SecretGizmo.",
                    "cause": "The fix rules miss runtime checks.", "proposal": "Ask for runtime checks.",
                    "evidence_pointer": "commit:1", "counterfactual": "Private detail.",
                }],
            },
        },
        "999": {
            "note": "Evaluated.",
            "evaluation": {
                "no_actionable_finding": True,
                "explanation": "Injected PR that gather never listed.",
                "findings": [],
            },
        },
    }
    monkeypatch.setattr(pr_eval, "_load_evaluated", lambda root: results)

    calls = []

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        calls.append((method, path, payload))
        live = {f"repos/{REPO}/pulls/{c['number']}": _live(c) for c in (case, case_label)}
        return live.get(path, {})

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    gathered = {"version": 1, "repo": REPO, "bot": BOT, "cases": [case, case_label]}
    failed = pr_eval.comment(gathered, None, TREE, REPO)
    assert failed == []

    # PR #999 was never touched
    assert all("/999/" not in path for _, path, _ in calls)

    # PR #5 got one comment + label; the class name stays, the repository is redacted in the report link
    comment_calls = [(p, body) for m, p, body in calls if m == "POST" and p.endswith("/comments")]
    assert len(comment_calls) == 1
    assert comment_calls[0][0] == f"repos/{REPO}/issues/5/comments"
    posted = comment_calls[0][1]["body"]
    assert posted.startswith("The maintainer added a small follow-up commit to `SecretGizmo.run()`.")
    query = _query(posted)
    assert query["observed"].endswith("Finding 1 (fix, missing context, #review): [redacted] needed an extra check in "
                                      "SecretGizmo.")
    assert REPO not in posted and pr_eval.MARKER in posted and "Report a factory problem" in posted

    # Both PR #5 and PR #6 got the evaluated label
    label_calls = [p for m, p, body in calls if p.endswith("/labels") and "/issues/" in p]
    assert label_calls == [f"repos/{REPO}/issues/5/labels", f"repos/{REPO}/issues/6/labels"]


@pytest.mark.parametrize("explanation", ["", "\u202e\u200b \x1b"])
def test_comment_labels_silently_when_there_is_nothing_to_say(monkeypatch, explanation):
    case = _sample_case(7, merged=False, action="evaluate")
    results = {"7": {"note": "Evaluated.", "evaluation": {"no_actionable_finding": True, "explanation": explanation,
                                                          "findings": []}}}
    monkeypatch.setattr(pr_eval, "_load_evaluated", lambda root: results)
    calls = []
    monkeypatch.setattr(pr_eval, "_api", lambda path, **kw: calls.append((path, kw))
                        or (_live(case) if path.endswith("/pulls/7") else {}))
    failed = pr_eval.comment({"version": 1, "repo": REPO, "bot": BOT, "cases": [case]}, None, TREE, REPO)
    assert failed == []
    # No comment posted (nothing left after cleaning, no findings), but PR #7 IS labelled
    assert not any(p.endswith("/comments") for p, _ in calls)
    assert any(p == f"repos/{REPO}/issues/7/labels" for p, _ in calls)


def test_comment_leaves_pr_unlabelled_when_evaluation_missing(tmp_path, monkeypatch):
    case = _sample_case(8, merged=True, action="evaluate")

    untrusted = tmp_path / "untrusted"
    untrusted.mkdir()
    (untrusted / pr_eval.EVALUATED).write_text(
        json.dumps({"version": 1, "results": {"8": {"note": "Skipped because the evaluator is near its quota."}}}),
        encoding="utf-8",
    )

    calls = []
    monkeypatch.setattr(pr_eval, "_api", lambda path, **kw: calls.append(path) or {})
    failed = pr_eval.comment({"version": 1, "repo": REPO, "bot": BOT, "cases": [case]}, untrusted, TREE, REPO)
    assert failed == []
    assert calls == []


def test_api_error_status_is_on_the_line_comment_logs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pr_eval, "run",
                        lambda cmd, **kw: (1, "", "gh: Resource not accessible by integration (HTTP 403)"))
    with pytest.raises(pr_eval.ApiError) as error:
        pr_eval._api(f"repos/{REPO}/issues/1/comments", method="POST", payload={"body": "x"})
    assert error.value.status == 403
    assert str(error.value).splitlines()[0].endswith("failed (1, HTTP 403)")

    gathered = {"version": 1, "repo": REPO, "bot": BOT, "cases": [_sample_case(1, action="label")]}
    assert pr_eval.comment(gathered, None, TREE, REPO) == ["1"]
    assert "HTTP 403" in capsys.readouterr().out


def test_comment_refuses_mismatched_repo(tmp_path):
    with pytest.raises(pr_eval.EvalError, match="another repository"):
        pr_eval.comment({"version": 1, "repo": "other/repo", "cases": []}, tmp_path, TREE, REPO)


@pytest.mark.parametrize("bot", [{}, {"bot": ""}])
def test_comment_writes_nothing_without_the_apps_login(tmp_path, monkeypatch, bot):
    calls = []
    monkeypatch.setattr(pr_eval, "_api", lambda path, **kw: calls.append(path) or {})
    gathered = {"version": 1, "repo": REPO, "cases": [_sample_case(action="label")], **bot}
    with pytest.raises(pr_eval.EvalError, match="App bot"):
        pr_eval.comment(gathered, None, TREE, REPO)
    assert calls == []


def test_main_comment_respects_off_switch(tmp_path, monkeypatch):
    monkeypatch.setenv(selfeval.SETTING, "off")
    called = []
    monkeypatch.setattr(pr_eval, "comment", lambda *a, **kw: called.append(a))
    rc = pr_eval.main(["comment", str(tmp_path / "g.json"), str(tmp_path), str(TREE)])
    assert rc == 0 and not called
    monkeypatch.delenv(selfeval.SETTING)
    assert pr_eval.main(["comment", str(tmp_path / "g.json"), str(tmp_path), str(TREE), str(tmp_path)]) == 2


# ---------------------------------------------------------------- reruns, markers, counts, redaction

def _run_comment(tmp_path, monkeypatch, case: dict, live: dict, comments: list[dict]) -> list[str]:
    """comment() on one case with a usable evaluation; returns the paths it wrote to."""
    monkeypatch.setattr(pr_eval, "body", lambda *a: ("Explanation", "commented"))
    writes = []

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        if method == "POST":
            writes.append(path)
            return {}
        return comments if "/comments" in path else live

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    gathered = {"version": 1, "repo": REPO, "bot": "compat-bot[bot]", "cases": [case]}
    assert pr_eval.comment(gathered, None, TREE, REPO) == []
    return writes


@pytest.mark.parametrize("action", ["evaluate", "label"])
@pytest.mark.parametrize("change", [
    {"state": "open"},
    {"head": {"sha": SHA_D}},
    {"closed_at": "2026-12-16T00:00:00Z"},
    {"labels": [{"name": pr_eval.LABEL}]},
])
def test_comment_writes_nothing_when_the_pr_changed_since_gather(tmp_path, monkeypatch, change, action):
    case = _sample_case(5, action=action)
    assert _run_comment(tmp_path, monkeypatch, case, _live(case, **change), []) == []


def _bot_comment(login: str, body: str) -> dict:
    return {"user": {"type": "Bot", "login": login}, "body": body}


def test_comment_only_labels_when_the_factory_already_commented(tmp_path, monkeypatch):
    case = _sample_case(5)
    earlier = [_bot_comment("compat-bot[bot]", f"Earlier\r\n\r\n{pr_eval.MARKER}")]
    writes = _run_comment(tmp_path, monkeypatch, case, _live(case), earlier)
    assert f"repos/{REPO}/issues/5/comments" not in writes
    assert f"repos/{REPO}/issues/5/labels" in writes


@pytest.mark.parametrize("login,body", [
    ("other-bot[bot]", pr_eval.MARKER),
    ("compat-bot[bot]", f"> {pr_eval.MARKER}"),
])
def test_foreign_or_quoted_marker_is_not_the_factorys_comment(tmp_path, monkeypatch, login, body):
    case = _sample_case(5)
    writes = _run_comment(tmp_path, monkeypatch, case, _live(case), [_bot_comment(login, body)])
    assert f"repos/{REPO}/issues/5/comments" in writes
    monkeypatch.setattr(pr_eval, "_api", lambda path, **kw: [_bot_comment(login, body)] if "/issues/" in path else [])
    assert pr_eval._comments(REPO, 5, [], "compat-bot[bot]") == ([], 0, False, {})


def _run_end(login: str, query: str, at: str = "2026-12-14T00:00:00Z", user_type: str = "Bot") -> dict:
    return {"user": {"type": user_type, "login": login}, "created_at": at,
            "body": f"@owner the factory opened this PR for your review. "
                    f"[Report a factory run]({selfeval.REPORT_FORM}&{query})."}


@pytest.mark.parametrize("items, expected", [
    ([_run_end(BOT, "outcome=pr_opened&attempts=2&review_rounds=1")], {"review_rounds": 1, "outcome": "pr_opened"}),
    # The latest run-end comment: a resumed PR has one per run.
    ([_run_end(BOT, "outcome=paused&review_rounds=0", "2026-12-15T00:00:00Z"),
      _run_end(BOT, "outcome=pr_opened&review_rounds=3", "2026-12-14T00:00:00Z")],
     {"review_rounds": 0, "outcome": "paused"}),
    # A later run's bare link: the earlier run's counts aren't the latest's.
    ([_run_end(BOT, "review_rounds=2", "2026-12-14T00:00:00Z"),
      {**_run_end(BOT, "", "2026-12-15T00:00:00Z"), "body": f"Run ended. {selfeval.REPORT_FORM}"}], {}),
    ([_run_end("other-bot[bot]", "review_rounds=1")], {}),
    ([_run_end("compat-bot", "review_rounds=1", user_type="User")], {}),
    ([_run_end(BOT, "review_rounds=-1&outcome=made_up")], {}),
    ([_run_end(BOT, "review_rounds=12345&outcome=pr_opened%0A")], {}),
    ([_run_end(BOT, "review_rounds=2%20&outcome=escalated")], {"outcome": "escalated"}),
    ([{"user": {"type": "Bot", "login": BOT}, "body": f"{selfeval.REPORT_FORM.replace('run-report', 'x')}&review_rounds=1"}],
     {}),
])
def test_gather_reads_only_checked_values_from_the_apps_run_end_comment(monkeypatch, items, expected):
    monkeypatch.setattr(pr_eval, "_api", lambda path, **kw: items if "/issues/" in path else [])
    assert pr_eval._comments(REPO, 5, [], BOT)[3] == expected


@pytest.mark.parametrize("marker, expected", [({}, {"review_rounds": 1, "outcome": "pr_opened"}),
                                              ({"review_rounds": 2}, {})])
def test_gather_uses_the_run_end_comment_only_for_an_older_marker(monkeypatch, marker, expected):
    comment = _run_end(BOT, "outcome=pr_opened&review_rounds=1")
    monkeypatch.setattr(pr_eval, "_api", lambda path, **kw: [_commit(SHA_B, [SHA_A])] if "/commits" in path
                        else [comment] if "/issues/" in path else [])
    case = pr_eval._case(REPO, _pr(1), _prov(**marker), [], BOT)
    assert case["run_report"] == expected and case["comments_total"] == 0
    assert pr_eval._review_rounds(case) == (marker or expected)["review_rounds"]


def test_facts_count_all_comments_not_only_the_examined_ones(monkeypatch):
    many = [{"user": {"type": "User"}, "body": "x" * 1000, "created_at": f"2026-12-14T00:{i:02d}:00Z"}
            for i in range(40)]
    monkeypatch.setattr(pr_eval, "_api", lambda path, **kw: many if "/issues/" in path else [])
    kept, total, _, _ = pr_eval._comments(REPO, 5, [], "compat-bot[bot]")
    assert total == 40 and len(kept) == 8
    case = {**_sample_case(), "comments": kept, "comments_total": total}
    assert "The pull request has 40 comments; 8 of 40 were examined." in pr_eval.facts(case)


@pytest.mark.parametrize("count,status", [(250, "changed"), (251, "unknown")])
def test_full_commit_list_is_complete_only_if_the_pr_has_no_more(monkeypatch, count, status):
    shas = [SHA_B] + [f"{i:040x}" for i in range(1, 250)]
    commits = [_commit(sha, [parent]) for sha, parent in zip(shas, [SHA_A] + shas)]

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        if "/commits" in path:
            page = int(path.rsplit("=", 1)[1])
            return commits[(page - 1) * 100:page * 100]
        return {"commits": count} if path == f"repos/{REPO}/pulls/1" else []

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    case = pr_eval._case(REPO, _pr(1, head_sha=shas[-1]), _prov(), [], "compat-bot[bot]")
    assert case["comparison"]["status"] == status


def test_evaluate_redacts_every_model_text(monkeypatch):
    secret = "sk-superSecretEvaluatorToken1234567890"
    monkeypatch.setenv("TEST_TOKEN", secret)
    monkeypatch.setattr(selfeval, "codex_available", lambda: False)
    monkeypatch.setattr(quota, "read", lambda spec, role: quota.Quota(windows={}))
    result = pr_eval.PrEvaluation(
        no_actionable_finding=False,
        explanation=f"Explained {secret}",
        findings=[selfeval.Finding(
            stage="fix", kind="missing_context", rule_pointer="docs/design.md#review", confidence="low",
            observed=f"Observed {secret}", cause=f"Cause {secret}", proposal=f"Proposal {secret}",
            evidence_pointer="commit:1", counterfactual=f"Private {secret}",
        )],
    )
    monkeypatch.setattr(selfeval, "_evaluate", lambda *a: result)
    gathered = {"version": 1, "repo": REPO, "cases": [_sample_case()]}
    evaluated = pr_eval.evaluate(gathered, TREE, "auto")
    assert evaluated["results"]["5"]["evaluation"]["findings"]
    assert secret not in json.dumps(evaluated) + pr_eval._summary(gathered, evaluated)


# ---------------------------------------------------------------- cleaned and inert text, hub name

def _fields(observed: str, cause: str = "The fix rules miss this case.",
            proposal: str = "Ask the coder to check it and test it.") -> dict:
    return {"observed": observed, "cause": cause, "proposal": proposal}


def _evaluation(explanation: str, *findings: str | dict) -> dict:
    return {"evaluation": {
        "no_actionable_finding": not findings, "explanation": explanation,
        "findings": [{"stage": "fix", "kind": "missing_context", "rule_pointer": "docs/design.md#review",
                      "confidence": "low", **(f if isinstance(f, dict) else _fields(f)),
                      "evidence_pointer": "commit:1", "counterfactual": "Private."} for f in findings]}}


def _comment_with_writes(monkeypatch, raw: dict, hub=HUB):
    case, posts = _sample_case(5), []

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        if method == "POST":
            posts.append((path, payload))
            return {}
        return [] if "/comments" in path else _live(case)

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    monkeypatch.setattr(pr_eval, "_load_evaluated", lambda root: {"5": raw})
    gathered = {"version": 1, "repo": REPO, "hub": hub, "bot": BOT, "cases": [case]}
    return pr_eval.comment(gathered, None, TREE, REPO), posts


def _body(explanation: str, *findings: str | dict, case: dict | None = None, guard=None):
    raw = _evaluation(explanation, *findings)
    return pr_eval.body(case or _sample_case(5), raw, guard or selfeval.public_guard(REPO, HUB, []), TREE)


def _query(comment: str) -> dict:
    url = comment.split("problem](")[1].split(")")[0]
    assert len(url) <= selfeval.MAX_URL
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def test_body_shortens_long_texts_with_an_ellipsis_instead_of_dropping_them():
    comment, note = _body("The maintainer added a commit.", "A missed case.",
                          _fields("x " * 400, proposal="y" * 801))
    assert note == "commented"
    query = _query(comment)
    head = "Finding 2 (fix, missing context, #review): "
    assert head + "x " * 349 + "x" + selfeval.ELLIPSIS in query["observed"]
    assert head + "The fix rules miss" in query["cause"]
    assert query["proposal"].endswith(head + "y" * (selfeval.MAX_PUBLIC_TEXT - 1) + selfeval.ELLIPSIS)


def test_body_keeps_the_explanation_out_of_a_report_with_findings():
    lead = "word " * 159 + "lead."
    many = _fields("no: " * 120, "no: " * 120, "no: " * 120)  # ":" takes 3 characters in a URL
    comment, note = _body(lead, *[many] * selfeval.MAX_FINDINGS)
    assert note == "commented" and comment.startswith(selfeval.shorten(lead.strip()) + "\n")
    query = _query(comment)
    assert "lead." not in "".join(query.values()) and "Finding 5 (" not in query["observed"]
    assert query["observed"].endswith(f": {selfeval.LEFT_OUT_LINK}")
    assert query["title"] == "[run report] compat · Missing context in fix attempts (#review)"
    assert [query["observed"].count(f"Finding {n} ") for n in (1, 2)] == [query["cause"].count(f"Finding {n} ")
                                                                         for n in (1, 2)]


def test_body_puts_the_explanation_in_observed_without_findings():
    comment, note = _body("The maintainer replaced the change with a broader rewrite.")
    query = _query(comment)
    assert note == "commented" and comment.startswith("The maintainer replaced")
    assert query["observed"].endswith("The maintainer replaced the change with a broader rewrite.")
    assert "The maintainer merged the factory's pull request." in query["observed"]
    assert query["title"] == "[run report] compat · PR merged with maintainer changes"
    assert "findings" not in query and "cause" not in query and "proposal" not in query


def test_body_puts_the_explanation_in_observed_when_no_finding_has_text():
    blank = "\u200b\u202e"  # nothing left once invisible characters are removed
    comment, _ = _body("The maintainer replaced the change.", _fields(blank, blank, blank))
    query = _query(comment)
    assert query["observed"].endswith("The maintainer replaced the change.")
    assert "findings" in query and "cause" not in query and "proposal" not in query
    comment, _ = _body("The maintainer replaced the change.", _fields(blank))
    assert _query(comment)["observed"].endswith(f"Finding 1 (fix, missing context, #review): {selfeval.NO_TEXT}")


def test_body_carries_review_rounds_and_the_target_build_but_never_the_hub_run():
    case = _sample_case(5)
    case["provenance"] |= {"review_rounds": 2, "stop": "held_concerns"}
    query = _query(_body("The maintainer added a commit.", case=case)[0])
    assert query["review_rounds"] == "2" and query["builds"] == "target 263.7307.200"
    assert "123456" not in json.dumps(query) and "hub_run" not in query
    assert "The factory used 2 fix attempts and 2 review rounds on it." in query["observed"]
    assert "How its last run ended: before confirmation, the factory held the pull request in draft" in query["observed"]
    assert "had an unconfirmed fix" in query["observed"]


def test_body_takes_review_rounds_from_the_run_end_comment_for_an_older_marker():
    case = _sample_case(5)
    assert "review_rounds" not in _query(_body("The maintainer added a commit.", case=case)[0])
    case["run_report"] = {"review_rounds": 1, "outcome": "pr_opened"}
    query = _query(_body("The maintainer added a commit.", case=case)[0])
    assert query["review_rounds"] == "1" and "pr_opened" not in json.dumps(query)
    assert "Outcome of the run that published it last: pr_opened." in pr_eval._evidence(case)["facts:1"]


def test_body_redacts_a_repository_split_across_a_findings_fields():
    comment, note = _body("The maintainer added a commit.",
                          _fields("The coder missed a check in owner/", "Demo_Plugin rules did not cover it."))
    query = _query(comment)
    assert note == "commented"
    assert "Finding 1 (fix, missing context, #review): The coder missed a check in [redacted]" in query["observed"]
    assert "Finding 1 (fix, missing context, #review): [redacted] rules did not cover it." in query["cause"]


@pytest.mark.parametrize("text, shown", [
    ("Use `a && b` and `<T>` in `x*y`.", "Use `a && b` and `<T>` in `x*y`."),
    ("a <b>bold</b> **x** _y_ ~z~ | t", r"a \<b\>bold\</b\> \*\*x\*\* \_y\_ \~z\~ \| t"),
    ("[link](https://evil.example/x) and ![img](i.png)", r"\[link\]\(`https://evil.example/x)` and \!\[img\]\(i.png\)"),
    ("see www.example.com, me@example.com", "see `www.example.com,` `me@example.com`"),
    ("ping @someone and @org/team, not a@b", "ping `@someone` and `@org/team`, not a@b"),
    ("refs #12, gh-3, owner/repo#4 and owner/repo@abcdef1", "refs `#12`, `gh-3`, `owner/repo#4` and `owner/repo@abcdef1`"),
    ("&amp; &#64; \\ stay literal", r"\&amp; \&\#64; \\ stay literal"),
    ("# Heading\n> quote\n\n1. one", r"\# Heading \> quote 1. one"),
    ("1. first", r"1\. first"),
    ("- item", r"\- item"),
    ("unpaired ` tick", r"unpaired \` tick"),
    ("``a`b``", "``a`b``"),
    ("caf\u00e9 \u2014 \u03c0 \U0001f600", "caf\u00e9 \u2014 \u03c0 \U0001f600"),
    ("an unpaired `@someone", r"an unpaired \``@someone`"),
    ("caf\u00e9@someone and \u306f#12", "caf\u00e9`@someone` and \u306f`#12`"),
    ("`a`@x and `a`https://e.example/", "`a` `@x` and `a` `https://e.example/`"),
    ("@x`a` and https://e.example/`a`", "`@x` `a` and `https://e.example/` `a`"),
    ("``a`b``@x and @x``a`b``", "``a`b`` `@x` and `@x` ``a`b``"),
    ("``a`b``https://e.example/", "``a`b`` `https://e.example/`"),
    ("https://e.example/``a`b``", "`https://e.example/` ``a`b``"),
    ("me@example.com-#1", "`me@example.com-` `#1`"),
    ("_@someone_ and __@org/team__", r"\_`@someone`\_ and \_\_`@org/team`\_\_"),
    ("_#12_ __gh-3__ _o/r#4_ _o/r@abcdef1_", r"\_`#12`\_ \_\_`gh-3`\_\_ \_`o/r#4`\_ \_`o/r@abcdef1`\_"),
    ("_o_x/r_y#4_ a_gh-3_b", r"\_`o_x/r_y#4`\_ a\_gh-3\_b"),
    ("@under_score", "`@under_score`"),
])
def test_explanation_is_posted_inert(text, shown):
    assert pr_eval.inert(text) == shown


def test_the_comment_shows_the_explanation_as_written(monkeypatch):
    raw = _evaluation("The coder's `ReadAction` fix broke <b>x</b>; see @someone and #12.")
    failed, posts = _comment_with_writes(monkeypatch, raw)
    assert failed == []
    body = posts[0][1]["body"]
    assert body.startswith(r"The coder's `ReadAction` fix broke \<b\>x\</b\>; see `@someone` and `#12`.")
    assert body.splitlines()[-1] == pr_eval.MARKER


@pytest.mark.parametrize("from_env", [False, True])
def test_the_private_hubs_repository_is_never_public(monkeypatch, from_env):
    raw = _evaluation("The private-hub run, from owner/private-hub, missed an edge case.",
                      "The Owner/PrivateHub settings in src/private-hub caused it.")
    monkeypatch.setenv("GITHUB_REPOSITORY", HUB)
    failed, posts = _comment_with_writes(monkeypatch, raw, hub="" if from_env else HUB)
    assert failed == []
    body = posts[0][1]["body"]
    assert body.startswith(r"The private-hub run, from \[redacted\], missed an edge case.")
    assert HUB not in body.lower() and "owner/privatehub" not in body.lower()
    assert ("Finding 1 (fix, missing context, #review): The [redacted] settings in src/private-hub caused it."
            in _query(body)["observed"])


def test_comment_rechecks_the_pr_after_listing_its_comments(monkeypatch):
    case = _sample_case(5)
    monkeypatch.setattr(pr_eval, "body", lambda *a: ("Explanation", "commented"))
    live, writes = _live(case), []

    def fake_api(path, *, token="GH_TOKEN", method="GET", payload=None):
        if method == "POST":
            writes.append(path)
            return {}
        if "/comments" in path:
            live["state"] = "open"  # reopened while the comments were listed
            return []
        return live

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    gathered = {"version": 1, "repo": REPO, "bot": BOT, "cases": [case]}
    assert pr_eval.comment(gathered, None, TREE, REPO) == []
    assert writes == []


@pytest.mark.parametrize("last_page,age_days,warns", [(100, 1, True), (99, 1, False), (100, 30, False)])
def test_gather_warns_when_the_listing_cap_ends_it_inside_the_window(monkeypatch, capsys, last_page, age_days,
                                                                     warns):
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(days=1)).isoformat()
    last = (now - timedelta(days=age_days)).isoformat()
    # Labelled, so none is a candidate.
    pr = _pr(1, closed_at=recent, labels=[pr_eval.LABEL])

    def fake_api(path, **kw):
        if path.endswith("page=5"):
            return [pr] * (last_page - 1) + [{**pr, "updated_at": last}]
        return [pr] * 100

    monkeypatch.setattr(pr_eval, "_api", fake_api)
    assert pr_eval.gather(REPO, HUB, "compat-bot", now=now)["cases"] == []
    assert ("500-PR cap" in capsys.readouterr().out) is warns
