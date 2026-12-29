"""Pausing at a usage limit and resuming on a later run: the state block, the routes, picking a paused
PR, the resumed worktree (real git, local remotes) and publishing (gh mocked)."""
import json
from pathlib import Path

import pytest

from factory import gradle_bound, nodes, pause, publish, quota, repo_ops, routes
from factory.repo_ops import sh

SHA_A, SHA_B, SHA_C = "a" * 40, "b" * 40, "c" * 40
NOW = 1_800_000_000.0
RUN = "e" * 32  # the run's id, in its write's done marker


CONCERN = {"n": 1, "reviewer": "codex:sol", "kind": "correctness", "text": "A.kt:1 -->x"}
ROUND = {"sha": SHA_B, "reviews": [{"reviewer": "codex:sol", "role": "required", "verdict": "request_changes",
                                    "summary": "s"}],
         "concerns": [CONCERN], "skipped": "claude:opus: 5h 60% used, over 50%", "guards_only": "", "trusted": True,
         "answers": None}


def block(**over) -> pause.Paused:
    p = pause.Paused(build="263.1", version="2026.3", channel="release", also_fix=[], attempts=2, role="coder",
                     cli="claude", reason="claude usage limit", resets_at=NOW - 60, paused_at=NOW - 3600,
                     head=SHA_A, round=json.loads(json.dumps(ROUND)), charged=1,
                     leftover_reasons={"use B": "none on 233"})
    for k, v in over.items():
        setattr(p, k, v)
    return p


def body_with(p: pause.Paused, text: str = "Paused: ...") -> str:
    return pause.with_block(text, pause.render(p))


# ---------------------------------------------------------------- the block

def test_the_block_round_trips_and_survives_a_comment_end():
    p = block()
    body = body_with(p)
    assert "-->x" not in body.split("<!--", 1)[1].rsplit("-->", 1)[0]  # the concern can't end the comment
    assert pause.parse(body) == p
    assert pause.parse(pause.with_block(body, pause.render(block(attempts=3)))).attempts == 3  # replaced, not added
    assert pause.with_block(body, None) == "Paused: ..."


def _bad_round(**over):
    return {"round": {**ROUND, **over}}


@pytest.mark.parametrize("bad", [{"build": "x"}, {"attempts": "2"}, {"also_fix": ["nonsense"]}, {"head": "short"},
                                 {"role": "pm"}, {"leftover_reasons": {"a": 1}}, {"charged": 3}, {"charged": -1},
                                 {"charged": "1"}, _bad_round(sha="short"), _bad_round(trusted="yes"),
                                 _bad_round(concerns=[{**CONCERN, "kind": "style"}]),
                                 _bad_round(concerns=[{**CONCERN, "n": 2}]),
                                 _bad_round(reviews=[{**ROUND["reviews"][0], "role": "deep"}]),
                                 _bad_round(answers={"1": {"status": "maybe", "text": ""}}),
                                 _bad_round(answers={"9": {"status": "fixed", "text": ""}})])
def test_a_bad_block_is_refused(bad):
    data = {**json.loads(pause.render(block())[len("<!-- compat-factory-state "):-len(" -->")]), **bad}
    with pytest.raises(ValueError):  # as hand-edited: render itself only writes valid blocks
        pause.parse(f"Paused\n\n<!-- compat-factory-state {json.dumps(data)} -->")
    with pytest.raises(ValueError):
        pause.parse("no block here")


def test_a_long_body_is_cut_but_keeps_its_block():
    body = pause.with_block("x" * 100_000, pause.render(block()))
    assert len(body) <= pause.MAX_BODY + 50 and pause.parse(body) == block()


@pytest.mark.parametrize("answers", [None, {"1": {"status": "declined", "text": "speculative"}}])
def test_restore_brings_back_the_round_and_what_it_owes(answers):
    """Paused after the round (owing its answer) or after the answer (verify and publish left)."""
    paused = block(round={**ROUND, "answers": answers})
    restored = pause.restore(pause.parse(body_with(paused)))
    assert (restored["attempts"], restored["charged_attempts"]) == (2, 1)
    assert restored["reviewed_sha"] == SHA_B and restored["review"]["concerns"] == [CONCERN]
    assert restored["answers"] == answers and restored["review_trusted"] is True
    assert routes.round_done(restored) and routes.owes_answer(restored) is (answers is None)
    assert "guards_only" not in restored["review"]


def test_an_older_block_reviews_again_and_charges_every_attempt():
    old = json.loads(pause.render(block())[len("<!-- compat-factory-state "):-len(" -->")])
    for key in ("round", "charged"):
        del old[key]  # a block written before the fields
    old.update(review={"verdict": "approve", "concerns": [], "summary": "s"}, reviewed_sha=SHA_B,
               concern_counts=[3, 3])  # the old review fields: ignored
    restored = pause.restore(pause.parse(f"<!-- compat-factory-state {json.dumps(old)} -->"))
    assert restored["charged_attempts"] == restored["attempts"] == 2
    assert "review" not in restored and not routes.round_done(restored)


def test_from_state_keeps_the_round_with_its_answers():
    state = {"target_build": "263.1", "target_version": "2026.3", "attempts": 3, "charged_attempts": 2,
             "review": {k: v for k, v in ROUND.items() if k not in ("sha", "trusted", "answers")},
             "reviewed_sha": SHA_B, "answers": {"1": {"status": "fixed", "text": "guarded"}}, "review_trusted": False,
             "start_problems": [{"kind": "compatibility", "text": "gone", "source": "s"},
                                {"kind": "deprecated", "text": "not asked for", "source": "s"}],
             "goal_count": 3}
    p = pause.from_state(state, role="coder", cli="claude", reason="r", resets_at=None, paused_at=NOW, head=SHA_A)
    assert p.charged == 2 and p.round["sha"] == SHA_B and p.round["trusted"] is False
    assert [q["text"] for q in p.start_problems] == ["gone"]
    restored = pause.restore(pause.parse(body_with(p)))
    assert restored["answers"] == {"1": {"status": "fixed", "text": "guarded"}} and restored["review_trusted"] is False
    assert restored["goal_count"] == 3 and restored["start_problems"][0]["text"] == "gone"
    assert pause.from_state({**state, "review": {}}, role="coder", cli="claude", reason="r", resets_at=None,
                            paused_at=NOW, head=SHA_A).round is None  # no round yet: the resumed run reviews


# ---------------------------------------------------------------- routes

def test_only_ci_usage_limits_pause():
    coder = {"auto_gate": True, "agent_unavailable": "claude usage limit", "coder_limit": {"cli": "claude"},
             "attempts": 1, "build_ok": False, "problems": [{"kind": "compatibility", "text": "x", "source": "s"}]}
    assert routes.after_verify(coder) == "pause"
    assert routes.after_verify({**coder, "attempts": 5}) == "escalate"  # no attempts left to resume with
    assert routes.after_verify({**coder, "attempts": 5, "charged_attempts": 4}) == "pause"  # one wasn't charged
    assert routes.after_verify({**coder, "auto_gate": False}) == "escalate"
    reviewer = {"auto_gate": True, "review_unavailable": "x", "reviewer_limit": {"cli": "codex"}}
    assert routes.after_review(reviewer) == "pause"
    assert routes.after_review({**reviewer, "reviewer_limit": None}) == "escalate"  # a login or a bad verdict
    raised = {"auto_gate": True, **coder, "build_ok": True, "problems": [],
              "review": {"concerns": [{"n": 1, "reviewer": "r", "kind": "tests", "text": "t"}]}}
    assert routes.after_review(raised) == "pause"  # the answer is owed: the resumed run gives it
    assert routes.after_review({**raised, "review": {"concerns": []}}) == "open_pr"


def test_a_coder_stopped_at_its_limit_on_the_last_attempt_pauses_uncharged():
    """The usage limit stopped attempt 5 and its edits were discarded: not charged, so the resumed run gets
    it back; no new commit, so no verify first."""
    state = {"auto_gate": True, "agent_unavailable": "claude usage limit", "coder_limit": {"cli": "claude"},
             "work_to_ship": True, "attempts": 5, "charged_attempts": 4, "attempt_result": "unfinished"}
    assert routes.after_fix(state) == "pause"
    assert routes.after_fix({**state, "charged_attempts": 5}) == "verify"  # charged: nothing to resume with
    assert routes.after_fix({**state, "attempt_result": "committed"}) == "verify"


def test_a_resumed_run_never_ends_without_its_draft():
    resumed = {"resume": {"number": 7}, "auto_gate": True}
    assert routes.after_verify({**resumed, "build_ok": True, "problems": [], "has_changes": False}) == "hand_over"
    assert routes.after_fix({**resumed, "agent_unavailable": "x", "work_to_ship": False}) == "hand_over"
    cleanup = {**resumed, "build_ok": True, "problems": [], "also_fix": ["deprecated"], "goal_baseline": 2,
               "goal_count": 2, "goal_prev": 2}
    assert routes.after_verify(cleanup) == "hand_over"
    assert routes.after_detect({"status": "running", "hand_over": "x"}) == "hand_over"
    assert routes.after_prepare({"hand_over": "x"}) == "hand_over" and routes.after_prepare({}) == "bump_versions"


# ---------------------------------------------------------------- picking a paused PR

def pr(number=7, p=None, branch="compat/263.1", draft=True, head=SHA_A, body=None):
    return {"number": number, "url": f"https://github.com/o/r/pull/{number}", "state": "OPEN", "isDraft": draft,
            "headRefName": branch, "headRefOid": head, "labels": [{"name": pause.LABEL}], "baseRefName": "main",
            "body": body if body is not None else body_with(p or block())}


@pytest.fixture
def picking(monkeypatch, tmp_path):
    monkeypatch.setattr(pause, "now", lambda: NOW)
    monkeypatch.setattr(nodes, "_detect_build", lambda s: {"status": "already_handled", "history": ["checked"]})
    prs = []
    monkeypatch.setattr(nodes, "labelled_prs", lambda label, cwd, repo=None: prs)
    monkeypatch.setattr(nodes, "select_remote", lambda *args: "origin")
    monkeypatch.setattr(nodes, "check_remote", lambda *args: "o/r")
    return prs, {"repo_path": str(tmp_path), "resume_mode": "due", "base_branch": "main"}


def test_new_work_goes_first(picking, monkeypatch):
    prs, state = picking
    prs.append(pr())
    monkeypatch.setattr(nodes, "_detect_build", lambda s: {"status": "running", "target_build": "264.1"})
    assert nodes.detect_target(state)["target_build"] == "264.1"


def test_a_due_paused_pr_resumes_with_its_state(picking):
    prs, state = picking
    prs.extend([pr(5, block(resets_at=NOW + 600)), pr(6, draft=False), pr(7)])
    update = nodes.detect_target(state)
    assert update["status"] == "running" and update["resume"] == {
        "number": 7, "url": prs[2]["url"], "head": SHA_A, "body": prs[2]["body"]}
    assert update["branch"] == "compat/263.1" and update["attempts"] == 2 and update["resume_heads"] == [SHA_A]
    assert update["charged_attempts"] == 1 and update["reviewed_sha"] == SHA_B
    assert "PR 5" not in str(update)  # its limit hasn't reset
    assert nodes.detect_target({**state, "resume_mode": "any"})["resume"]["number"] == 5  # a manual run: at once
    assert nodes.detect_target({**state, "resume_mode": ""})["status"] == "already_handled"  # not asked to


@pytest.mark.parametrize("entry, why", [
    (pr(body="no block"), "can't be read"),
    ({**pr(), "baseRefName": "release-1"}, "now targets release-1"),
    (pr(p=block(paused_at=NOW - 8 * 86400)), "more than 7 days"),
    (pr(branch="compat-cleanup/263.1"), "doesn't match"),  # a cleanup branch with no also_fix kinds
])
def test_a_paused_pr_the_factory_gives_up_is_handed_over(picking, entry, why):
    prs, state = picking
    prs.append(entry)
    update = nodes.detect_target(state)
    assert update["status"] == "running" and why in update["hand_over"]


# ---------------------------------------------------------------- the resumed worktree

def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1]


@pytest.fixture
def paused_branch(tmp_path, monkeypatch, bare_github):
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "factory")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "factory@example.com")
    remote, checkout = tmp_path / "remote.git", tmp_path / "plugin"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(checkout))
    (checkout / "A.kt").write_text("val a = 1\n")
    (checkout / "B.kt").write_text("val b = 1\n")
    git(checkout, "add", "-A")
    git(checkout, "commit", "-qm", "base")
    git(checkout, "push", "-q", "origin", "main")
    git(checkout, "checkout", "-qb", "compat/263.1")
    (checkout / "A.kt").write_text("val a = 2\n")
    git(checkout, "commit", "-qam", "fix\n\nFactory-Attempt: 1")
    git(checkout, "push", "-q", "origin", "compat/263.1")
    head = git(checkout, "rev-parse", "HEAD").strip()
    git(checkout, "checkout", "-q", "main")
    state = {"repo_path": str(checkout), "base_branch": "main", "branch": "compat/263.1", "target_build": "263.1",
             "resume": {"number": 7, "url": "u", "head": head}, "resume_heads": [head]}
    return state, checkout, head


def test_a_resume_starts_from_the_paused_head(paused_branch):
    state, checkout, head = paused_branch
    update = nodes.prepare_worktree(state)
    assert "hand_over" not in update and "base_merged" not in update
    assert git(update["worktree"], "rev-parse", "HEAD").strip() == head
    assert update["history"] == [f"Worktree {Path(update['worktree']).name} at compat/263.1"]


def test_a_moved_base_is_merged_in(paused_branch):
    state, checkout, head = paused_branch
    (checkout / "B.kt").write_text("val b = 2\n")
    git(checkout, "commit", "-qam", "upstream")
    git(checkout, "push", "-q", "origin", "main")
    update = nodes.prepare_worktree(state)
    wt = update["worktree"]
    assert update["base_merged"] and "hand_over" not in update
    assert git(wt, "rev-list", "--parents", "-n1", "HEAD").split()[1:] == [head, git(checkout, "rev-parse", "main").strip()]
    assert Path(wt, "A.kt").read_text() == "val a = 2\n" and Path(wt, "B.kt").read_text() == "val b = 2\n"


def test_a_conflicting_base_hands_over(paused_branch):
    state, checkout, head = paused_branch
    (checkout / "A.kt").write_text("val a = 3\n")
    git(checkout, "commit", "-qam", "upstream edit of the same line")
    git(checkout, "push", "-q", "origin", "main")
    update = nodes.prepare_worktree(state)
    assert "conflicts" in update["hand_over"]
    assert git(update["worktree"], "status", "--porcelain") == ""  # the merge was aborted


def test_someone_elses_push_hands_over_but_a_recorded_one_resumes(paused_branch):
    state, checkout, head = paused_branch
    git(checkout, "checkout", "-q", "compat/263.1")
    (checkout / "C.kt").write_text("class C\n")
    git(checkout, "add", "-A")
    git(checkout, "commit", "-qm", "the maintainer's commit")
    git(checkout, "push", "-q", "origin", "compat/263.1")
    pushed = git(checkout, "rev-parse", "HEAD").strip()
    git(checkout, "checkout", "-q", "main")
    assert "someone pushed" in nodes.prepare_worktree(state)["hand_over"]
    # The factory's own push from a run that died before its PR update: recorded as pending first.
    update = nodes.prepare_worktree({**state, "resume_heads": [head, pushed]})
    assert "hand_over" not in update and update["resume"]["head"] == pushed


def test_a_resume_keeps_a_round_that_still_covers_the_branch(paused_branch):
    state, checkout, head = paused_branch
    reviewed = {**state, "review": {"concerns": []}, "reviewed_sha": head, "answers": {}}
    update = nodes.prepare_worktree(reviewed)
    assert "review" not in update and "base_merged" not in update


def test_a_base_merged_in_since_the_round_runs_it_again(paused_branch):
    state, checkout, head = paused_branch
    (checkout / "B.kt").write_text("val b = 2\n")
    git(checkout, "commit", "-qam", "upstream")
    git(checkout, "push", "-q", "origin", "main")
    update = nodes.prepare_worktree({**state, "review": {"concerns": []}, "reviewed_sha": head, "answers": {}})
    assert update["base_merged"] and update["review"] == {} and update["answers"] is None
    assert "The review round runs again: the review round saw the branch before main was merged in" in update["history"]
    assert not routes.round_done({**state, **update})


def test_a_round_of_a_commit_off_the_branch_runs_again(paused_branch):
    state, checkout, head = paused_branch
    update = nodes.prepare_worktree({**state, "review": {"concerns": []}, "reviewed_sha": SHA_C, "answers": {}})
    assert update["review"] == {} and update["reviewed_sha"] == ""
    assert any("isn't on the branch" in h for h in update["history"])


# ---------------------------------------------------------------- publishing

@pytest.fixture
def gh(monkeypatch):
    calls = []
    monkeypatch.setattr(publish, "update_pr", lambda n, cwd, **f: calls.append(("update", n, f)))
    monkeypatch.setattr(publish, "add_label", lambda n, cwd, name, d="": calls.append(("label+", n, name)))
    monkeypatch.setattr(publish, "remove_label", lambda n, cwd, name: calls.append(("label-", n, name)))
    monkeypatch.setattr(publish, "comment_pr", lambda n, cwd, body: calls.append(("comment", n, body)))
    monkeypatch.setattr(nodes, "head_sha", lambda wt: SHA_C)
    monkeypatch.setattr(pause, "now", lambda: NOW)
    monkeypatch.setattr(publish, "ready_issues", lambda repo, base, sha: [])
    return calls


def paused_state(**over):
    if resume := over.get("resume"):
        resume.setdefault("body", body_with(block(head=resume["head"])))
    state = {"worktree": ".", "branch": "compat/263.1", "base_branch": "main", "target_build": "263.1",
             "target_version": "2026.3", "auto_gate": True, "attempts": 1, "history": [], "run_id": RUN,
             "review_unavailable": "codex is at its usage limit", "reviewer_limit": {"cli": "codex", "resets_at": NOW},
             "review": {k: v for k, v in ROUND.items() if k not in ("sha", "trusted", "answers")},
             "reviewed_sha": SHA_B, "answers": None}
    return {**state, **over}


def test_a_first_pause_opens_a_labelled_draft(gh, monkeypatch):
    opened = []
    monkeypatch.setattr(publish, "_push_and_pr", lambda i, lease=None, **kwargs: opened.append((i.title, i.body, i.draft))
                        or "https://github.com/o/r/pull/9")
    update = nodes.pause(paused_state())
    title, body, draft = opened[0]
    assert draft and title == "[paused] Compatibility with 2026.3" and update["status"] == "paused"
    assert f"until {quota.utc(NOW)}" in body and pause.LABEL in body
    p = pause.parse(body)
    assert (p.role, p.cli, p.head, p.attempts, p.paused_at) == ("reviewer", "codex", SHA_C, 1, NOW)
    assert ("label+", 9, pause.LABEL) in gh


def test_older_retry_cannot_undo_a_later_pause_at_the_same_head(gh, monkeypatch):
    monkeypatch.setattr(gradle_bound, "_script_at", lambda repo, ref: "")
    view = pr(9, block(head=SHA_C), head=SHA_C)
    monkeypatch.setattr(publish, "pr_view", lambda *args: view)
    monkeypatch.setattr(publish, "factory_sha", lambda: SHA_B)
    monkeypatch.setattr(publish, "sh", lambda *a, **k: pytest.fail("no push"))
    first = paused_state(resume=nodes._resume_update(view, "main", NOW, True)["resume"],
                         pinned_base=SHA_A, attempts=3, paused_at=NOW - 3600)
    assert nodes.pause(first)["status"] == "still_paused"
    view.update(gh.pop()[2])
    assert nodes.pause(first)["status"] == "still_paused" and not gh
    second = {**first, "resume": nodes._resume_update(view, "main", NOW, True)["resume"],
              "attempts": 4, "run_id": "1" * 32, "reviewed_sha": SHA_C}
    assert nodes.pause(second)["status"] == "still_paused"
    view.update(gh.pop()[2])
    saved = pause.parse(view["body"])
    assert saved.attempts == 4 and saved.round["sha"] == SHA_C
    assert nodes.pause(first)["status"] == "already_handled" and not gh
    assert nodes.hand_over(first)["status"] == "already_handled" and not gh


def test_a_resumed_publish_records_the_head_before_pushing(gh, monkeypatch):
    pushes = []
    monkeypatch.setattr(publish, "sh", lambda cmd, **k: pushes.append((cmd, len(gh))) or (0, ""))
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: pr(9, block(head=SHA_A)))
    monkeypatch.setattr(publish, "run", lambda cmd, **k: (0, "", ""))
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A}, review_unavailable="",
                         reviewer_limit=None, review={"verdict": "approve", "concerns": [], "summary": "ok"})
    update = nodes.open_pr(state)
    assert update["status"] == "pr_opened"
    pending = pause.parse(gh[0][2]["body"])
    assert pending.pending_head == SHA_C and pushes[0][1] == 1  # recorded, then pushed
    assert f"--force-with-lease=compat/263.1:{SHA_A}" in pushes[0][0]
    assert gh[1][2]["title"] == "Compatibility with 2026.3" and pause.parse(gh[1][2]["body"]).head == SHA_C
    # The label goes last, after the body says this write finished; the hidden block stays.
    assert gh[-1] == ("label-", 9, pause.LABEL) and publish.done_marker(RUN) in gh[-2][2]["body"]


def test_a_retried_publish_doesnt_push_twice(gh, monkeypatch):
    """NET_RETRY after this node's own push (and gh pr ready): the PR head and readiness are its own."""
    pushes = []
    monkeypatch.setattr(publish, "sh", lambda cmd, **k: pushes.append(cmd) or (0, ""))
    view = pr(9)
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: view)
    monkeypatch.setattr(publish, "run", lambda cmd, **k: (0, "", ""))
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A}, review_unavailable="",
                         reviewer_limit=None, review={"verdict": "approve", "concerns": [], "summary": "ok"})
    assert nodes.open_pr(state)["status"] == "pr_opened"
    pending, final = gh[0][2], gh[1][2]
    pushes.clear()
    view.update(pending, headRefOid=SHA_C)
    assert nodes.open_pr(state)["status"] == "pr_opened" and pushes == []
    view.update(final, isDraft=False)
    monkeypatch.setattr(publish, "run", lambda cmd, **k: pytest.fail("already ready"))
    gh.clear()
    assert nodes.open_pr(state)["status"] == "pr_opened" and pushes == []
    assert gh[-1] == ("label-", 9, pause.LABEL)


def test_a_finished_write_retried_after_a_lost_response_changes_nothing(gh, monkeypatch):
    """The label went and the response was lost: the PR, unlabelled with this write's marker, is done."""
    done = pr(9)
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: done)
    monkeypatch.setattr(publish, "sh", lambda cmd, **k: (0, ""))
    monkeypatch.setattr(publish, "run", lambda cmd, **k: (0, "", ""))
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A}, review_unavailable="",
                         reviewer_limit=None, review={"verdict": "approve", "concerns": [], "summary": "ok"})
    nodes.open_pr(state)
    done.update(gh[1][2], labels=[], headRefOid=SHA_C, isDraft=False)
    gh.clear()
    monkeypatch.setattr(publish, "sh", lambda cmd, **k: pytest.fail("no push"))
    update = nodes.open_pr(state)
    assert (update["status"], update["pr_url"], gh) == ("pr_opened", done["url"], [])
    # Without the marker it's the maintainer's takeover: left alone.
    done["body"] = done["body"].replace(publish.done_marker(RUN), "")
    assert nodes.open_pr(state)["status"] == "already_handled" and gh == []


def test_the_recorded_progress_survives_a_crash_after_the_push(gh, monkeypatch):
    monkeypatch.setattr(publish, "sh", lambda cmd, **k: (0, ""))
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: pr(9, block(head=SHA_A, attempts=1)))
    monkeypatch.setattr(publish, "run", lambda cmd, **k: (0, "", ""))
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A}, attempts=2, review_unavailable="",
                         reviewer_limit=None, review={"verdict": "approve", "concerns": [], "summary": "ok"})
    state["resume"]["body"] = body_with(block(attempts=1))
    nodes.open_pr(state)
    recorded = pause.parse(gh[0][2]["body"])
    assert (recorded.head, recorded.pending_head, recorded.attempts) == (SHA_A, SHA_C, 2)  # this run's attempts
    assert (recorded.role, recorded.paused_at) == ("coder", NOW - 3600)  # the pause it came from, the first one


@pytest.mark.parametrize("node, over", [
    ("open_pr", {"review_unavailable": "", "reviewer_limit": None,
                 "review": {"verdict": "approve", "concerns": [], "summary": "ok"}}),
    ("pause", {}),
    ("escalate", {"reviewer_limit": None}),
])
def test_a_recorded_resumed_write_does_what_the_node_would(gh, monkeypatch, tmp_path, node, over):
    """CI records the write (start --intent) and `run.py publish` does it later: the same calls, in the
    same order, with the progress block rendered from the PR's prior block at publish time."""
    pushes = []
    monkeypatch.setattr(publish, "sh", lambda cmd, **k: pushes.append(cmd) or (0, ""))
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: pr(9, block(head=SHA_A)))
    monkeypatch.setattr(publish, "run", lambda cmd, **k: (0, "", ""))
    # Everything the progress block carries, through JSON: non-ASCII and "<" text, None counts, nested dicts.
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A}, attempts=2, also_fix=["deprecated"],
                         branch="compat-cleanup/263.1", leftover_reasons={"use <A>": "kept: no successor on 233, é"},
                         start_problems=[{"kind": "deprecated", "text": "use <A>", "source": "s"}],
                         goal_baseline=3, goal_count=2, goal_prev=None, charged_attempts=1,
                         answers={"1": {"status": "declined", "text": "not <ours>"}}, **over)
    direct = getattr(nodes, node)(state)
    calls, gh[:], pushed = list(gh), [], list(pushes)
    pushes.clear()
    path = tmp_path / "intent.json"
    recorded = getattr(nodes, node)({**state, "intent_file": str(path)})
    assert recorded["status"] == publish.PENDING and gh == [] and pushes == []
    later = publish.execute(publish.load(path))
    assert (gh, pushes) == (calls, pushed)
    assert {k: later[k] for k in ("status", "pr_url", "history")} == {k: direct[k] for k in ("status", "pr_url", "history")}


def test_a_resumed_pr_that_changed_hands_is_left_alone(gh, monkeypatch):
    unlabelled = {**pr(9), "labels": []}
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: unlabelled)
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A})
    assert nodes.escalate(state)["status"] == "already_handled" and gh == []


def test_the_done_marker_survives_the_cut_to_githubs_limit(gh, monkeypatch):
    monkeypatch.setattr(publish, "sh", lambda cmd, **k: (0, ""))
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: pr(9, block(head=SHA_A)))
    monkeypatch.setattr(publish, "run", lambda cmd, **k: (0, "", ""))
    monkeypatch.setattr(nodes, "_pr_body", lambda state, header: "x" * 70_000)
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A}, reviewer_limit=None)
    nodes.escalate(state)
    final = gh[-2][2]["body"]
    assert final.endswith(publish.done_marker(RUN)) and len(final) <= 65_536


def test_a_takeover_after_the_final_update_isnt_read_as_this_write(gh, monkeypatch):
    """Unlabelled with this write's marker, but someone pushed since: not this write's finished PR."""
    moved = {**pr(9, block(head=SHA_C)), "labels": [], "headRefOid": SHA_B}
    moved["body"] += "\n\n" + publish.done_marker(RUN)
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: moved)
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A}, reviewer_limit=None)
    assert nodes.escalate(state)["status"] == "already_handled" and gh == []


def test_a_labelled_draft_a_run_already_finished_is_handed_over_not_resumed():
    finished = pr(9, block(resets_at=NOW - 60))
    finished["body"] += "\n\n" + publish.done_marker(RUN)
    update = nodes._resume_update(finished, "main", NOW, any_time=False)
    assert "already finished it" in update["hand_over"]


@pytest.mark.parametrize("still_draft, commented, comments", [(True, False, 1), (True, True, 0), (False, False, 0)])
def test_a_failed_gh_pr_ready_asks_the_maintainer_once(gh, monkeypatch, still_draft, commented, comments):
    """A lost response looks like a failure: only a PR still a draft gets the comment, and only once."""
    views = iter([pr(9, block(head=SHA_A)), {**pr(9), "isDraft": still_draft}])
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: next(views))
    monkeypatch.setattr(publish, "sh", lambda cmd, **k: (0, ""))
    monkeypatch.setattr(publish, "run", lambda cmd, **k: (1, "", "HTTP 502"))
    note = f"<!-- compat-factory-ready {RUN} -->"
    monkeypatch.setattr(publish, "comments_text", lambda n, cwd: note if commented else "")
    state = paused_state(resume={"number": 9, "url": "u", "head": SHA_A}, review_unavailable="",
                         reviewer_limit=None, review={"verdict": "approve", "concerns": [], "summary": "ok"})
    nodes.open_pr(state)
    posted = [c for c in gh if c[0] == "comment"]
    assert len(posted) == comments and all(note in c[2] for c in posted)


@pytest.fixture
def paused_pr(monkeypatch):
    """The paused draft as GitHub shows it, with the comments posted so far."""
    view, comments = {**pr(9), "headRefOid": SHA_A}, []
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: view)
    monkeypatch.setattr(publish, "comments_text", lambda n, cwd: "\n".join(comments))
    return view, comments


def test_a_hand_over_comments_then_unlabels(gh, paused_pr):
    resume = {"number": 9, "url": "u", "head": SHA_A, "body": paused_pr[0]["body"]}
    update = nodes.hand_over({"worktree": ".", "resume": resume, "hand_over": "merging main conflicts", "run_id": RUN})
    assert update["status"] == "handed_over" and gh[-1] == ("label-", 9, pause.LABEL)
    assert gh[0][0] == "comment" and "conflicts" in gh[0][2] and publish.done_marker(RUN) in gh[0][2]
    # Routed by routes._ends, with no reason set: no KeyError.
    nodes.hand_over({"worktree": ".", "resume": resume, "run_id": "1" * 32})
    assert "nothing more to do" in gh[-2][2]


def test_a_hand_over_retried_after_its_comment_doesnt_comment_again(gh, paused_pr):
    view, comments = paused_pr
    comments.append("handed over\n\n" + publish.done_marker(RUN))
    state = {"worktree": ".", "resume": {"number": 9, "url": "u", "head": SHA_A}, "hand_over": "x", "run_id": RUN}
    state["resume"]["body"] = view["body"]
    assert nodes.hand_over(state)["status"] == "handed_over" and gh == [("label-", 9, pause.LABEL)]
    # Then the label went too and that response was lost: done, nothing written.
    view["labels"], gh[:] = [], []
    assert nodes.hand_over(state)["status"] == "handed_over" and gh == []
    # Or someone pushed after the comment, before the label went: the comment handed it over already.
    view.update(labels=[{"name": pause.LABEL}], headRefOid=SHA_B)
    assert nodes.hand_over(state)["status"] == "handed_over" and gh == [("label-", 9, pause.LABEL)]


def test_every_run_gets_its_id_at_detect(monkeypatch, plugin_cwd):
    monkeypatch.setattr(nodes, "_detect", lambda state: {"status": "already_handled", "history": []})
    state = {"repo_path": ".", "base_branch": "main"}
    first, given = nodes.detect_target(state), nodes.detect_target({**state, "run_id": RUN})
    assert len(first["run_id"]) == 32 and given["run_id"] == RUN


@pytest.mark.parametrize("change", [{"labels": []}, {"state": "CLOSED"}, {"isDraft": False}, {"headRefOid": SHA_B}])
def test_a_hand_over_of_a_pr_that_changed_hands_writes_nothing(gh, paused_pr, change):
    paused_pr[0].update(change)
    state = {"worktree": ".", "resume": {"number": 9, "url": "u", "head": SHA_A}, "hand_over": "x", "run_id": RUN}
    assert nodes.hand_over(state)["status"] == "already_handled" and gh == []


def test_the_block_stays_within_its_budget():
    many = [{**CONCERN, "n": n, "text": "e" * 2000} for n in range(1, 51)]
    huge = block(leftover_reasons={f"use {i}": "r" * 2000 for i in range(200)},
                 round={**ROUND, "concerns": many, "answers": {str(n): {"status": "declined", "text": "d" * 2000}
                                                               for n in range(1, 51)}},
                 start_problems=[{"kind": "deprecated", "text": "t" * 300, "source": "s"}] * 60)
    rendered = pause.render(huge)
    assert len(rendered) <= pause.BLOCK_BUDGET
    p = pause.parse(f"x\n\n{rendered}")
    # The round goes before the reasons: without it the resumed run only reviews again.
    assert p.head == SHA_A and p.attempts == 2 and p.round is None and p.start_problems == []


def test_no_concern_is_dropped_alone():
    """Concern 51 holds the draft: the block keeps it, or drops the whole round (reviewed again)."""
    many = [{**CONCERN, "n": n, "kind": "other", "text": "e"} for n in range(1, 52)]
    many[50]["kind"] = "correctness"
    answers = {str(n): {"status": "declined", "text": "d"} for n in range(1, 51)}
    restored = pause.restore(pause.parse(body_with(block(round={**ROUND, "concerns": many, "answers": answers}))))
    assert [c["n"] for c in routes.open_concerns(restored)] == [51]
    huge = [{**CONCERN, "n": n} for n in range(1, 1001)]
    assert pause.parse(body_with(block(round={**ROUND, "concerns": huge}))).round is None


def test_a_large_round_is_shortened_before_it_is_dropped():
    many = [{**CONCERN, "n": n, "text": "e" * 1400} for n in range(1, 13)]
    answers = {str(n): {"status": "declined", "text": "d" * 1000} for n in range(1, 13)}
    rendered = pause.render(block(round={**ROUND, "concerns": many, "answers": answers}))
    assert len(rendered) <= pause.BLOCK_BUDGET
    restored = pause.restore(pause.parse(rendered))
    assert len(restored["review"]["concerns"]) == len(restored["answers"]) == 12
    assert len(restored["review"]["concerns"][0]["text"]) == 600
    assert [c["n"] for c in routes.open_concerns(restored)] == list(range(1, 13))


def test_an_interrupted_push_leaves_its_answers_owed(gh, paused_branch, monkeypatch):
    """Publish writes the body, answers included, before the push: a run that dies between them must not
    take those answers for the old head."""
    state, checkout, head = paused_branch

    def no_push(cmd, **k):
        raise RuntimeError("push failed")

    monkeypatch.setattr(publish, "sh", no_push)
    monkeypatch.setattr(publish, "pr_view", lambda n, cwd: pr(9, block(head=head), head=head))
    with pytest.raises(RuntimeError, match="push failed"):
        nodes.open_pr(paused_state(resume={"number": 9, "url": "u", "head": head}, review_unavailable="",
                                   reviewer_limit=None, reviewed_sha=head,
                                   answers={"1": {"status": "fixed", "text": "unpushed"}}))
    body = gh[0][2]["body"]
    assert pause.parse(body).round["answers"]["1"]["text"] == "unpushed"
    monkeypatch.setattr(nodes, "head_sha", repo_ops.head_sha)  # gh's fake
    resumed = {**state, **nodes._resume_update(pr(9, body=body, head=head), "main", NOW, any_time=False)}
    resumed.update(nodes.prepare_worktree(resumed))
    assert "hand_over" not in resumed and resumed["reviewed_sha"] == head and resumed["review"]["concerns"]
    assert resumed["answers"] is None and routes.owes_answer(resumed)


def test_a_resume_on_the_counted_commit_keeps_that_comparison(paused_branch):
    """A time pause before the next attempt (counts 5 -> 3 at the last clean verify, of the PR head):
    the resumed verify must compare 3 with 5 again, not read the pending fix as a stall; after a base
    merge too, since no attempt ran between."""
    state, checkout, head = paused_branch
    assert nodes.prepare_worktree({**state, "goal_sha": head})["keep_goal_prev"] is True
    assert nodes.prepare_worktree({**state, "goal_sha": SHA_C})["keep_goal_prev"] is False  # an attempt since


def test_a_time_pause_round_trips():
    p = block(role="time", cli="", resets_at=NOW)
    assert pause.parse(body_with(p)).role == "time"
    with pytest.raises(ValueError):
        pause.parse(body_with(block(role="time", cli="claude")))
    with pytest.raises(ValueError):
        pause.parse(body_with(block(role="coder", cli="")))


# ---------------------------------------------------------------- quota

def test_the_fake_limit_fires_once_per_role(monkeypatch):
    monkeypatch.setenv(quota.FAKE_LIMIT_ENV, "reviewer")
    monkeypatch.setattr(quota, "_readings", {})
    assert quota.read("codex", "coder") == quota.Quota()
    assert quota.read("codex", "reviewer").limited and not quota.read("codex", "reviewer").limited
    monkeypatch.setenv(quota.FAKE_LIMIT_ENV, "coder:2")  # attempt 2: attempt 1 leaves work to pause with
    assert [quota.read("claude", "coder").limited for _ in range(3)] == [False, True, False]
