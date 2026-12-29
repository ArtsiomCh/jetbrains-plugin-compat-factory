"""Pure routing functions for the factory runner."""
from __future__ import annotations

from .repo_ops import goal_texts, has_blocking, reason_for

# 3 ran out on a deprecated cleanup with real concerns left (2026-11-29); the job's
# time guard (budget.py) keeps 5 within its 6 hours by pausing what doesn't fit.
DEFAULT_MAX_FIX_ATTEMPTS = 5
# Chosen by the reviewer (agents.Concern), never the coder. One of the first two declined or unanswered
# holds the PR as a draft (nodes.held_reason).
CONCERN_KINDS = ("correctness", "compatibility", "tests", "other")
HOLDING_KINDS = CONCERN_KINDS[:2]
ANSWER_STATUSES = ("fixed", "declined", "unanswered")


def round_done(state) -> bool:
    """The run's one review round ran (nodes.review); a retry_review clears it for a new one."""
    return bool(state.get("review"))


def owes_answer(state) -> bool:
    """The round raised concerns, and no attempt has answered them yet (nodes.fix)."""
    return bool((state.get("review") or {}).get("concerns")) and state.get("answers") is None


def removal_round(state) -> bool:
    """A cleanup still removes usages: not after the review round, nor after a maintainer's revise."""
    return not round_done(state) and not state.get("revised")


def answer_of(state, n: int) -> dict:
    """{"status": fixed | declined | unanswered, "text"} for concern n."""
    return (state.get("answers") or {}).get(str(n)) or {"status": "unanswered", "text": ""}


def open_concerns(state) -> list[dict]:
    """The round's correctness and compatibility concerns that weren't fixed."""
    return [c for c in (state.get("review") or {}).get("concerns") or []
            if c.get("kind") in HOLDING_KINDS and answer_of(state, c["n"])["status"] != "fixed"]


def _within_budget(state) -> bool:
    """Charged attempts: one a usage limit stopped and whose edits were discarded isn't (nodes.fix). A state
    without the count (an old checkpoint or pause block) charges every launched attempt."""
    charged = state.get("charged_attempts")
    return (state.get("attempts", 0) if charged is None else charged) < state.get("max_fix_attempts",
                                                                                 DEFAULT_MAX_FIX_ATTEMPTS)


def attempts_left(state) -> bool:
    # A coder at its usage limit would fail every attempt the same way: the run ships what it has.
    return not state.get("agent_unavailable") and not state.get("out_of_time") and _within_budget(state)


def _time_up(state) -> str | None:
    """The job's time ran out before a phase (budget.py): park the work for the next run, or end
    when there is none. Before the other checks: no phase may start."""
    if not state.get("out_of_time"):
        return None
    # Attempts spent on a branch with any commit (even just the bump) pause too: starting over each night
    # would repeat a build too hard for one job forever, at the maintainer's quota.
    spent = state.get("attempts", 0) and state.get("has_changes")
    if state.get("auto_gate") and (state.get("work_to_ship") or spent):
        return "pause"
    return _ends(state, "out_of_time")


def _can_pause(state) -> bool:
    """CI only (an interactive run has a human at the gate), and only for a usage limit, which resets:
    a required reviewer that couldn't run, or a coder with attempts left for the resumed run."""
    if not state.get("auto_gate"):
        return False
    if state.get("review_unavailable"):
        return bool(state.get("reviewer_limit"))
    return bool(state.get("coder_limit")) and _within_budget(state)


def _ends(state, node: str) -> str:
    """A resumed run that would end without a PR (its draft exists) hands the draft over instead, so no
    labelled draft is left behind."""
    return "hand_over" if state.get("resume") else node


def _finish(state) -> str:
    """No interactive gate on CI: merging the PR is the maintainer's gate (nodes.open_pr decides ready or a
    held draft)."""
    return "open_pr" if state.get("auto_gate") else "human_gate"


def after_detect(state) -> str:
    if state.get("status") == "already_handled":
        return "done"
    return "hand_over" if state.get("hand_over") else "prepare_worktree"


def after_prepare(state) -> str:
    """A resumed PR whose head someone else pushed, or whose base doesn't merge."""
    if state.get("exception") and state.get("status") == "diagnosis":
        return "end"
    return "hand_over" if state.get("hand_over") else "bump_versions"


def after_fix(state) -> str:
    """The coder at its usage limit: nothing worth a PR (nodes._work_to_ship) ends without a draft, and an
    attempt that left no new commit pauses at once (CI), since a verify would only check the last one again."""
    if stop := _time_up(state):
        return stop
    if state.get("agent_unavailable"):
        if not state.get("work_to_ship"):
            return _ends(state, "agent_unavailable")
        if state.get("attempt_result") != "committed" and _can_pause(state):
            return "pause"
    return "verify"


def _after_round(state) -> str:
    """After the review round: one attempt answers its concerns, then only repairs follow (after_verify). No
    second round and, in a cleanup, no new removal round: usages left below the baseline ship."""
    if owes_answer(state):
        if attempts_left(state):
            return "fix"
        if _can_pause(state):
            return "pause"
    if state.get("also_fix") and state.get("goal_count", 0) >= state.get("goal_baseline", 0):
        return _ends(state, "cleanup_done")
    return _finish(state)


def _after_clean_cleanup_verify(state) -> str:
    """--also-fix: keep fixing only while each attempt removes usages and some left have no reason
    from the coder; ship only real progress. Zero left isn't required: a replacement may be missing
    in the oldest supported build."""
    baseline, count, prev = state.get("goal_baseline", 0), state.get("goal_count", 0), state.get("goal_prev")
    # Usages the coder explained leaving stay as they are in another attempt, which then only uses
    # up one the review could need (a CI replay, 2026-11-25: attempt 2 changed nothing).
    reasons = state.get("leftover_reasons") or {}
    left = goal_texts(state.get("problems", []), state.get("also_fix", []))
    explained = bool(left) and all(reason_for(reasons, t) for t in left)
    if count and not explained and attempts_left(state) and (prev is None or count < prev):
        return "fix"
    if count < baseline:
        return "review"
    return "pause" if _can_pause(state) else _ends(state, "cleanup_done")


def after_verify(state) -> str:
    if stop := _time_up(state):
        return stop
    problems = state.get("problems", [])
    if state.get("exception") and not state.get("has_changes"):
        if not state.get("attempts") and state.get("build_ok") and not has_blocking(problems) and attempts_left(state):
            return "fix"
        return "diagnosis"
    if state.get("build_ok") and not has_blocking(problems):
        if not removal_round(state):
            return _after_round(state)
        if state.get("also_fix"):
            return _after_clean_cleanup_verify(state)
        return "review" if state.get("has_changes", True) else _ends(state, "no_changes")
    # The verifier config doesn't cover the target: that's the maintainer's setup, not the agent's to
    # change, so don't spend fix attempts on it.
    if any(p["kind"] == "unverified" for p in problems):
        return "escalate"
    if attempts_left(state):
        return "fix"
    return "pause" if _can_pause(state) else "escalate"


def after_review(state) -> str:
    if stop := _time_up(state):
        return stop
    if has_blocking(state.get("problems", [])):
        # Guards the review found (a retry_review after commits made at the gate): verify's to repair.
        if attempts_left(state):
            return "fix"
        return "escalate" if state.get("auto_gate") else "human_gate"
    if state.get("review_unavailable"):
        # Never fix: nothing would check the result. The maintainer can retry_review at the gate.
        if not state.get("auto_gate"):
            return "human_gate"
        return "pause" if _can_pause(state) else "escalate"
    return _after_round(state)


def after_gate(state) -> str:
    action = (state.get("decision") or {}).get("action", "reject")
    return {"approve": "open_pr", "revise": "fix", "retry_review": "review"}.get(action, "done")


def after_open_pr(state) -> str:
    """A local ready PR the guards refused goes back to the maintainer (nodes._publish)."""
    return "human_gate" if state.get("status") == "publish_refused" else "end"
