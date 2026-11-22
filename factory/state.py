"""Graph state for the plugin-compatibility factory."""
from __future__ import annotations

import operator
from typing import Annotated, Literal, NotRequired, TypedDict


class Problem(TypedDict):
    kind: str          # compatibility | deprecated | internal | experimental | ... | build
    text: str
    source: str        # report file or "gradle"


class Decision(TypedDict, total=False):
    action: Literal["approve", "revise", "reject"]
    note: str


class FactoryState(TypedDict):
    # ---- input -------------------------------------------------------------
    repo_path: NotRequired[str]        # local checkout of the plugin repo ...
    repo_url: NotRequired[str]         # ... or a URL to clone (for hosted runtimes)
    base_branch: NotRequired[str]      # default "main"
    product_code: NotRequired[str]     # JetBrains product to track, default "IIU"
    channel: NotRequired[str]          # "release" or "eap"
    target_build: NotRequired[str]     # e.g. "253.28294.334"; detected when absent
    target_version: NotRequired[str]   # e.g. "2025.3"
    platform_version: NotRequired[str] # also compile against this platform (optional)
    max_fix_attempts: NotRequired[int] # default 3
    auto_gate: NotRequired[bool]       # skip the interrupt; the draft PR review is the gate
    verify_cmd: NotRequired[list[str]] # override the Gradle verification command
    codex_review_wait: NotRequired[int] # minutes to wait for Codex's PR review; 0 = skip
    also_fix: NotRequired[list[str]]   # manual cleanup run: verifier kinds to remove too (CLEANUP_KINDS)

    # ---- working state -----------------------------------------------------
    branch: NotRequired[str]           # compat/<build>, or compat-cleanup/<build> with also_fix
    # also_fix progress, measured on clean verifies only (a failed build leaves no reports):
    goal_baseline: NotRequired[int]    # distinct goal usages at the first clean verify
    goal_prev: NotRequired[int]        # ... at the clean verify before the latest one
    goal_count: NotRequired[int]       # ... at the latest clean verify
    goal_at_pr: NotRequired[list[str]] # goal usages left when the PR opened; Codex fixes must not add any
    leftover_reasons: NotRequired[dict[str, str]]  # usage text -> why the agent left it
    start_problems: NotRequired[list[Problem]]  # the first verify's problems, for the reviewer
    platform_sources: NotRequired[dict[str, str]]  # label -> unpacked IntelliJ sources ({} = unavailable)
    sources_resolved: NotRequired[dict[str, dict]]  # role (target, oldest) -> branch, label, path or None
    worktree: NotRequired[str]
    build_ok: NotRequired[bool]
    problems: NotRequired[list[Problem]]
    has_changes: NotRequired[bool]     # commits ahead of the base branch
    attempts: NotRequired[int]
    review: NotRequired[dict]
    decision: NotRequired[Decision]
    pr_url: NotRequired[str]
    phase: NotRequired[str]            # "codex_review" once Codex's PR comments are being addressed
    pr_head: NotRequired[str]          # PR head before the Codex fixes; restored if they fail checks
    codex_findings: NotRequired[list[dict]]  # Codex inline comments: id, path, line, body
    codex_verdicts: NotRequired[list[dict]]  # agent's verdicts: id, verdict (fixed | not_an_issue), reason
    codex_changed: NotRequired[bool]   # the agent committed changes for the Codex comments
    # running | already_handled | already_compatible | pr_opened | escalated | rejected
    # | nothing_to_fix | goal_not_met (also_fix runs)
    status: NotRequired[str]

    # Append-only audit log; every node adds lines, the PR body includes it.
    history: Annotated[list[str], operator.add]
