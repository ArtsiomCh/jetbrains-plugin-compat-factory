"""Graph state for the plugin-compatibility factory."""
from __future__ import annotations

from typing import Literal, NotRequired, TypedDict


class Problem(TypedDict):
    kind: str          # compatibility | deprecated | internal | experimental | ... | build
    text: str
    source: str        # report file or "gradle"


class Decision(TypedDict, total=False):
    action: Literal["approve", "revise", "reject", "retry_review"]
    note: str


class FactoryState(TypedDict):
    exception: NotRequired[dict]
    # ---- input -------------------------------------------------------------
    repo_path: NotRequired[str]        # local checkout of the plugin repo ...
    repo_url: NotRequired[str]         # ... or a URL to clone (for hosted runtimes)
    remote: NotRequired[str]
    remote_identity: NotRequired[str]
    base_branch: NotRequired[str]      # discovered from GitHub when omitted
    product_code: NotRequired[str]     # JetBrains product to track, default "IIU"
    channel: NotRequired[str]          # "release" or "eap"
    target_build: NotRequired[str]     # e.g. "253.28294.334"; detected when absent
    target_version: NotRequired[str]   # e.g. "2025.3"
    platform_version: NotRequired[str] # also compile against this platform (optional)
    max_fix_attempts: NotRequired[int] # default 5
    auto_gate: NotRequired[bool]       # skip the prompt; merging the PR is the gate
    verify_cmd: NotRequired[list[str]] # override the Gradle verification command
    also_fix: NotRequired[list[str]]   # manual cleanup run: verifier kinds to remove too (CLEANUP_KINDS)
    resume_mode: NotRequired[str]      # due | any: with no new build, continue a paused draft (factory/pause.py)
    intent_file: NotRequired[str]      # prepared run: record the GitHub write for `run.py publish`
    run_id: NotRequired[str]           # random, one per run: its write's id (publish.done_marker)
    self_eval: NotRequired[str]
    agent_roles: NotRequired[dict[str, str]]
    orchestrator: NotRequired[str]
    limits: NotRequired[dict]
    coordination: NotRequired[dict]
    custom_coder: NotRequired[bool]
    verify_only: NotRequired[bool]
    initial_attempts: NotRequired[int]

    # ---- working state -----------------------------------------------------
    branch: NotRequired[str]           # compat/<build>, or compat-cleanup/<build> with also_fix
    # also_fix progress, measured on clean verifies only (a failed build leaves no reports):
    goal_baseline: NotRequired[int]    # distinct goal usages at the first clean verify
    goal_prev: NotRequired[int]        # ... at the clean verify before the latest one
    goal_count: NotRequired[int]       # ... at the latest clean verify
    leftover_reasons: NotRequired[dict[str, str]]  # usage text -> why the agent left it
    start_problems: NotRequired[list[Problem]]  # the first verify's problems, for the reviewer
    platform_sources: NotRequired[dict[str, str]]  # label -> unpacked IntelliJ sources ({} = unavailable)
    sources_resolved: NotRequired[dict[str, dict]]  # role (target, oldest) -> branch, label, path or None
    worktree: NotRequired[str]
    pinned_base: NotRequired[str]
    from_prep: NotRequired[bool]
    build_ok: NotRequired[bool]
    problems: NotRequired[list[Problem]]
    has_changes: NotRequired[bool]     # commits ahead of the base branch
    coder_notes: NotRequired[str]      # the latest attempt's working notes, for the next one (nodes.fix)
    attempts: NotRequired[int]         # launched: names transcripts, patches and Factory-Attempt trailers
    charged_attempts: NotRequired[int]  # count against max_fix_attempts (routes._within_budget)
    attempt_result: NotRequired[str]   # the latest attempt's: committed | no_changes | unfinished | not_started
    # The review round ({reviews, concerns, skipped}, nodes.review); {} until it ran. Concerns are numbered
    # {n, reviewer, kind, text}.
    review: NotRequired[dict]
    reviewed_sha: NotRequired[str]     # HEAD the round saw: later commits went unreviewed
    review_trusted: NotRequired[bool]  # False: the round came through a block checked publishing can't vouch for
    answers: NotRequired[dict | None]  # concern n -> {status, text}; None while the answer is owed
    revised: NotRequired[bool]         # the maintainer chose revise: no review, no removal round (routes)
    review_unavailable: NotRequired[str]  # why the required reviewer didn't run ("" once it does)
    agent_unavailable: NotRequired[str]   # why the coder can't continue (usage limit; "" after an attempt that ran)
    work_to_ship: NotRequired[bool]    # then: the branch holds more than the factory's bump
    coder_limit: NotRequired[dict | None]     # {cli, resets_at}: the coder stopped at its usage limit
    reviewer_limit: NotRequired[dict | None]  # {cli, resets_at}: the required reviewer is at its usage limit
    resume: NotRequired[dict]          # {number, url, head, body}: this run continues a paused draft
    resume_heads: NotRequired[list[str]]  # heads the factory pushed or was about to push there
    hand_over: NotRequired[str]        # why the paused draft goes to the maintainer instead
    paused_at: NotRequired[float]      # the first pause of this work (epoch seconds)
    base_merged: NotRequired[bool]     # the base was merged into the resumed branch
    out_of_time: NotRequired[bool]     # the CI job's time ran out before a phase (factory/budget.py)
    verified_sha: NotRequired[str]     # HEAD at the latest verify
    goal_sha: NotRequired[str]         # HEAD at the latest clean verify (goal_count's)
    keep_goal_prev: NotRequired[bool]  # a resumed run's first clean verify keeps goal_prev (nodes.goal_progress)
    decision: NotRequired[Decision]
    pr_url: NotRequired[str]
    # running | already_handled | already_compatible | pr_opened | held_as_draft | escalated | rejected
    # | nothing_to_fix | goal_not_met (also_fix runs) | agent_unavailable | out_of_time | paused | still_paused
    # | handed_over | publish_pending (recorded to intent_file; `run.py publish` reports the final one)
    status: NotRequired[str]

    # Append-only audit log; every node adds lines, the PR body includes it.
    history: list[str]
    # The same run as facts, for the retrospective and its public report (selfeval.py): attempt, verify, review
    # (one per reviewer of a round), coordinator and answer events in order. Empty in older checkpoints.
    timeline: list[dict]
