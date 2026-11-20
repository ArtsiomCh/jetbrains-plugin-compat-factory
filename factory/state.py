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

    # ---- working state -----------------------------------------------------
    branch: NotRequired[str]           # compat/<branch-number>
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
    status: NotRequired[str]           # running | already_handled | already_compatible | pr_opened | escalated | rejected

    # Append-only audit log; every node adds lines, the PR body includes it.
    history: Annotated[list[str], operator.add]
