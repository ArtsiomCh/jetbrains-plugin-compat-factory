"""A paused run: when an AI is at its usage limit, the work waits in a draft PR labelled LABEL, and the
next nightly run picks it up (docs/design.md, "Pause and resume"). The PR body carries the state Git can't
give back, as a hidden JSON block the factory writes. Only the maintainer can edit a private repo's
PR body; a hand-edited block can change when the run resumes, its attempts left, the review round it
continues from or the PR text, not the code, which comes from the branch and is verified again."""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field, fields, replace

from . import limits, transcripts
from .repo_ops import BLOCKING_KINDS, CLEANUP_KINDS, START_TEXT_CHARS
from .routes import ANSWER_STATUSES, CONCERN_KINDS, HOLDING_KINDS

LABEL = "compat-factory-paused"
# Longer, the run hands the PR over: a weekly limit, or a pause nobody resumes.
MAX_PAUSE_DAYS = 7
# GitHub refuses a PR body over 65,536 characters.
MAX_BODY = 65_000
BLOCK = re.compile(r"\n*<!-- compat-factory-state (\{.*?\}) -->", re.S)
_SHA = re.compile(r"[0-9a-f]{40}")
_BUILD = re.compile(r"\d+(\.\d+)+")
MAX_TEXT, MAX_REASONS = 2000, 200


@dataclass
class Paused:
    build: str
    version: str
    channel: str
    also_fix: list[str]
    attempts: int           # launched, discarded ones included: not all leave a Factory-Attempt commit
    role: str               # coder | reviewer: the AI at its limit; time: the CI job ran out (cli "")
    cli: str
    reason: str
    resets_at: float | None
    paused_at: float        # the first pause, for MAX_PAUSE_DAYS
    head: str               # the commit the factory pushed
    pending_head: str = ""  # the commit a resumed run is about to push (a crash after the push)
    goal_baseline: int | None = None
    goal_count: int | None = None  # at the last clean verify: the cleanup's no-progress rule holds across the pause ...
    goal_prev: int | None = None   # ... and the one before, for a resume on the same commit
    goal_sha: str = ""             # HEAD at that clean verify (nodes.goal_progress)
    leftover_reasons: dict[str, str] = field(default_factory=dict)
    # What the fixes answer (verify's first problems), for the resumed reviewer: the resumed run's
    # first verify comes after the fixes.
    start_problems: list[dict] = field(default_factory=list)
    charged: int | None = None  # attempts charged to the limit; None (an older block): all launched ones
    # The run's review round, so the resumed run continues with its answer, verify or publish instead of
    # reviewing again: {sha, reviews, concerns, skipped, trusted, answers}. None (an older block's review
    # fields are ignored): the round runs again.
    round: dict | None = None
    limits: dict | None = None


# The block's share of the body; the rest is the readable text, cut first.
BLOCK_BUDGET = 30_000


def _encode(data: dict) -> str:
    # < and > escaped: a "-->" in a concern would end the comment early.
    text = json.dumps(data, sort_keys=True).replace("<", "\\u003c").replace(">", "\\u003e")
    return f"<!-- compat-factory-state {text} -->"


def _round_data(r: dict) -> dict:
    """The round's fields a resume needs, its texts cut. Every concern stays: a dropped one could be what
    holds the PR as a draft (render drops the whole round instead)."""
    concerns = [{"n": c.get("n"), "reviewer": str(c.get("reviewer", ""))[:200], "kind": c.get("kind"),
                 "text": str(c.get("text", ""))[:MAX_TEXT]} for c in r.get("concerns") or []]
    answers = r.get("answers")
    return {"sha": r.get("sha", ""), "skipped": str(r.get("skipped", ""))[:MAX_TEXT], "trusted": r.get("trusted", True),
            "guards_only": str(r.get("guards_only", ""))[:MAX_TEXT],
            "reviews": [{"reviewer": str(v.get("reviewer", ""))[:200], "role": v.get("role"), "verdict": v.get("verdict"),
                         "summary": str(v.get("summary", ""))[:MAX_TEXT]} for v in (r.get("reviews") or [])[:2]],
            "concerns": concerns,
            "answers": None if answers is None else {
                k: {"status": a.get("status"), "text": str(a.get("text", ""))[:MAX_TEXT]}
                for k, a in answers.items()}}


def _cut_round(data: dict, size: int) -> None:
    """The round's prose cut to `size`; numbers, kinds and answer statuses stay."""
    if not (r := data["round"]):
        return
    for items, key in ((r["reviews"], "summary"), (r["concerns"], "text"), ((r["answers"] or {}).values(), "text")):
        for item in items:
            item[key] = item[key][:size]


def render(p: Paused) -> str:
    """Within BLOCK_BUDGET: what a resume can do without goes first, the round last (then the resumed
    run reviews again)."""
    # The texts agents and tools wrote, redacted before the cuts and the encoding below; the typed
    # fields (commits, counts) stay as they are, so the block still parses.
    secrets = transcripts.secret_values()
    p = replace(p, **{f: transcripts.redact_data(getattr(p, f), secrets)
                      for f in ("reason", "round", "leftover_reasons", "start_problems")})
    data = asdict(p)
    if p.limits is None:
        del data["limits"]
    else:
        data["limits"] = limits.validate(p.limits)
    data["reason"] = str(p.reason)[:MAX_TEXT]
    if p.round:
        data["round"] = _round_data(p.round)
    data["leftover_reasons"] = {str(k)[:MAX_TEXT]: str(v)[:MAX_TEXT]
                                for k, v in list(p.leftover_reasons.items())[:MAX_REASONS]}
    data["start_problems"] = [{"kind": str(q.get("kind", "")), "text": str(q.get("text", ""))[:START_TEXT_CHARS],
                               "source": str(q.get("source", ""))[:200]} for q in p.start_problems[:60]]
    shrink = [
        lambda d: d.update(start_problems=[]),
        lambda d: d.update(leftover_reasons={k[:300]: v[:300] for k, v in d["leftover_reasons"].items()}),
        *(lambda d, size=size: _cut_round(d, size) for size in (600, 200, 80)),
        lambda d: d.update(round=None),
        lambda d: d.update(leftover_reasons={}),
    ]
    block = _encode(data)
    for step in shrink:
        if len(block) <= BLOCK_BUDGET:
            break
        step(data)
        block = _encode(data)
    return block


def _str_list(value, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
        raise ValueError(f"{name} isn't a list of strings")
    return value


def _no_constant(name: str):
    raise ValueError(f"{name} isn't a number")


def _valid_round(r) -> bool:
    if r is None:
        return True
    if not isinstance(r, dict) or not isinstance(r.get("sha"), str) or not _SHA.fullmatch(r["sha"]):
        return False
    reviews, concerns, answers = r.get("reviews"), r.get("concerns"), r.get("answers")
    numbers = [c.get("n") for c in concerns] if isinstance(concerns, list) and all(isinstance(c, dict) for c in concerns) else None
    return (all(isinstance(r.get(k), str) for k in ("skipped", "guards_only")) and isinstance(r.get("trusted"), bool)
            and isinstance(reviews, list) and len(reviews) <= 2 and all(
                isinstance(v, dict) and v.get("role") in ("required", "second")
                and v.get("verdict") in ("approve", "request_changes")
                and isinstance(v.get("reviewer"), str) and isinstance(v.get("summary"), str) for v in reviews)
            and numbers is not None and numbers == list(range(1, len(numbers) + 1)) and all(
                c.get("kind") in CONCERN_KINDS and isinstance(c.get("text"), str) and isinstance(c.get("reviewer"), str)
                for c in concerns)
            and (answers is None or (isinstance(answers, dict) and all(
                k in {str(n) for n in numbers} and isinstance(a, dict) and a.get("status") in ANSWER_STATUSES
                and isinstance(a.get("text"), str) for k, a in answers.items()))))


def parse(body: str) -> Paused:
    """The block in a PR body, checked. ValueError when it's missing or wrong."""
    m = BLOCK.search(body or "")
    if not m:
        raise ValueError("no compat-factory-state block")
    try:
        # NaN or Infinity as a time would keep a pause from ever expiring.
        data = json.loads(m.group(1), parse_constant=_no_constant)
    except ValueError as e:
        raise ValueError(f"unreadable state block: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("the state block isn't an object")
    if "limits" in data:
        data["limits"] = limits.validate(data["limits"])
    known = {f.name for f in fields(Paused)}
    try:
        p = Paused(**{k: v for k, v in data.items() if k in known})
    except TypeError as e:
        raise ValueError(f"the state block misses a field: {e}") from e
    checks = [
        (isinstance(p.build, str) and _BUILD.fullmatch(p.build), "build"),
        (isinstance(p.version, str) and 0 < len(p.version) <= 40, "version"),
        (p.channel in ("release", "eap"), "channel"),
        (set(_str_list(p.also_fix, "also_fix")) <= set(CLEANUP_KINDS), "also_fix"),
        (type(p.attempts) is int and 0 <= p.attempts <= 20, "attempts"),
        (p.role in ("coder", "reviewer", "time"), "role"),
        ((p.cli == "") if p.role == "time" else p.cli in ("claude", "codex"), "cli"),
        (isinstance(p.reason, str), "reason"),
        (p.resets_at is None or isinstance(p.resets_at, (int, float)), "resets_at"),
        (isinstance(p.paused_at, (int, float)), "paused_at"),
        (isinstance(p.head, str) and _SHA.fullmatch(p.head), "head"),
        (p.pending_head == "" or (isinstance(p.pending_head, str) and _SHA.fullmatch(p.pending_head)), "pending_head"),
        (p.goal_baseline is None or (type(p.goal_baseline) is int and p.goal_baseline >= 0), "goal_baseline"),
        (p.goal_count is None or (type(p.goal_count) is int and p.goal_count >= 0), "goal_count"),
        (p.goal_prev is None or (type(p.goal_prev) is int and p.goal_prev >= 0), "goal_prev"),
        (p.goal_sha == "" or (isinstance(p.goal_sha, str) and _SHA.fullmatch(p.goal_sha)), "goal_sha"),
        (isinstance(p.start_problems, list) and all(
            isinstance(q, dict) and all(isinstance(q.get(k), str) for k in ("kind", "text", "source"))
            for q in p.start_problems), "start_problems"),
        (isinstance(p.leftover_reasons, dict)
         and all(isinstance(k, str) and isinstance(v, str) for k, v in p.leftover_reasons.items()), "leftover_reasons"),
        (p.charged is None or (type(p.charged) is int and type(p.attempts) is int and 0 <= p.charged <= p.attempts),
         "charged"),
        (_valid_round(p.round), "round"),
    ]
    if bad := [name for ok, name in checks if not ok]:
        raise ValueError(f"bad state block field(s): {', '.join(bad)}")
    if p.limits and p.round and not p.limits["hold"] and any(
            c["kind"] in HOLDING_KINDS for c in p.round["concerns"]):
        raise ValueError("missing review hold")
    return p


def with_block(body: str, block: str | None) -> str:
    """The body with its state block replaced (None: removed), cut to fit GitHub's limit. Until none is
    left: removing one block can join the text around it into another, which parse would read first."""
    text = body or ""
    while (stripped := BLOCK.sub("", text)) != text:
        text = stripped
    text = text.rstrip()
    room = max(MAX_BODY - (len(block) + 2 if block else 0), 1000)  # render keeps a block within BLOCK_BUDGET
    if len(text) > room:
        text = text[:room - 40].rstrip() + "\n\n... (cut to fit GitHub's limit)"
    return f"{text}\n\n{block}" if block else text


def eligible(p: Paused, now: float, any_time: bool = False) -> bool:
    return any_time or p.resets_at is None or now >= p.resets_at


def expired(p: Paused, now: float) -> bool:
    return now - p.paused_at > MAX_PAUSE_DAYS * 86400


def restore(p: Paused) -> dict:
    """The graph state a resumed run starts from. The goal counts come back as they were; whether the
    first verify keeps goal_prev waits for the worktree's head (nodes._prepare_resume, goal_progress), and
    whether the round still covers the branch, for its head and a base merge (nodes._prepare_resume)."""
    update = {"attempts": p.attempts, "charged_attempts": p.attempts if p.charged is None else p.charged,
              "also_fix": p.also_fix, "channel": p.channel, "paused_at": p.paused_at,
              "leftover_reasons": p.leftover_reasons, "goal_sha": p.goal_sha}
    for key in ("goal_baseline", "goal_count", "goal_prev", "limits"):
        if getattr(p, key) is not None:
            update[key] = getattr(p, key)
    if p.start_problems:
        update["start_problems"] = p.start_problems
    if r := p.round:
        update.update(review={k: r[k] for k in ("reviews", "concerns", "skipped", "guards_only") if r[k] or k != "guards_only"},
                      reviewed_sha=r["sha"], answers=r["answers"], review_trusted=False if p.limits else r["trusted"])
    return update


def from_state(state: dict, *, role: str, cli: str, reason: str, resets_at: float | None, paused_at: float,
               head: str, pending_head: str = "") -> Paused:
    """The block for the run's current progress."""
    review, sha = state.get("review") or None, state.get("reviewed_sha", "")
    round_ = {**review, "sha": sha, "trusted": state.get("review_trusted", True),
              "answers": state.get("answers")} if review and sha else None
    counts = limits.validate(state["limits"]) if "limits" in state else None
    if counts and review and any(c["kind"] in HOLDING_KINDS for c in review.get("concerns", [])):
        counts["hold"] = True
    kinds = set(state.get("also_fix") or [])
    seen, answered = set(), []
    for q in state.get("start_problems") or []:  # what the reviewer is shown (agents._notices)
        if (q.get("kind") in BLOCKING_KINDS or q.get("kind") in kinds) and q.get("text") not in seen:
            seen.add(q.get("text"))
            answered.append(q)
    return Paused(build=state["target_build"], version=state["target_version"], channel=state.get("channel", "release"),
                  also_fix=list(state.get("also_fix") or []), attempts=state.get("attempts", 0), role=role, cli=cli,
                  reason=reason, resets_at=resets_at, paused_at=paused_at, head=head, pending_head=pending_head,
                  goal_baseline=state.get("goal_baseline"), goal_count=state.get("goal_count"),
                  goal_prev=state.get("goal_prev"), goal_sha=state.get("goal_sha", ""),
                  leftover_reasons=state.get("leftover_reasons") or {}, start_problems=answered,
                  charged=state.get("charged_attempts", state.get("attempts", 0)), round=round_,
                  limits=counts)


def now() -> float:
    return time.time()
