"""Codex's GitHub code review on the factory's PR: read its comments, reply to each one.

Codex reviews the PR on OpenAI's side under the maintainer's ChatGPT plan (enable Code review and
Automatic reviews for the repo in Codex settings), so this part needs no Codex login in CI (the
reviewer's is codex_login.py). All calls go through
`gh` in the worktree, whose `origin` remote gives `{owner}/{repo}`.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .repo_ops import sh_stdout

# The Codex GitHub app's login (seen on TerminaLinker PR 1, 2026-11-22); any Bot whose login
# contains "codex" also counts.
DEFAULT_CODEX_BOTS = "chatgpt-codex-connector[bot]"
REVIEW_REQUEST = "@codex review"
REPLY_PREFIX = "compat-factory: "


def pr_number(pr_url: str) -> int:
    return int(pr_url.rstrip("/").rsplit("/", 1)[-1])


def is_codex(user: dict | None) -> bool:
    if not user:
        return False
    login = user.get("login", "")
    bots = {b.strip() for b in os.environ.get("FACTORY_CODEX_BOT", DEFAULT_CODEX_BOTS).split(",")}
    return login in bots or (user.get("type") == "Bot" and "codex" in login.lower())


def _gh_json(path: str, cwd: str | Path):
    return json.loads(sh_stdout(["gh", "api", path], cwd=cwd, timeout=300))


def codex_activity(pr: int, cwd: str | Path) -> dict:
    """Codex's reviews, PR comments, inline comments and reactions on the PR, and whether anyone
    asked it to review."""
    base = f"repos/{{owner}}/{{repo}}"
    issue_comments = _gh_json(f"{base}/issues/{pr}/comments?per_page=100", cwd)
    return {
        "reviews": [x for x in _gh_json(f"{base}/pulls/{pr}/reviews?per_page=100", cwd) if is_codex(x.get("user"))],
        "comments": [x for x in issue_comments if is_codex(x.get("user"))],
        "inline": [x for x in _gh_json(f"{base}/pulls/{pr}/comments?per_page=100", cwd) if is_codex(x.get("user"))],
        # A review in progress may show only an eyes reaction before its summary comment.
        "reacted": any(is_codex(x.get("user"))
                       for x in _gh_json(f"{base}/issues/{pr}/reactions?per_page=100", cwd)),
        "requested": any((x.get("body") or "").strip() == REVIEW_REQUEST for x in issue_comments),
    }


def has_any_activity(activity: dict) -> bool:
    return bool(activity["reviews"] or activity["comments"] or activity["inline"] or activity["reacted"])


# What Codex posts (TerminaLinker PR 1, 2026-11-22, a review without findings):
# - right away, a "Codex Review Summary" PR comment carrying `<!-- codex-review-state:v1
#   {"code_review": {"commit_sha", "status", "has_any_findings", ...}} -->`, status "running",
#   edited in place to "completed" with has_any_findings false;
# - just before that edit, a `<!-- codex-review-receipt:v1 -->` comment: "Didn't find any major
#   issues" and "**Reviewed commit:** `<10-char sha>`"; then a thumbs-up on the PR.
# With findings (inferred, not yet seen): a PR review on the commit with inline comments.
_STATE = re.compile(r"codex-review-state:v1\s*(\{.*?\})\s*-->", re.S)
_RECEIPT = re.compile(r"codex-review-receipt:v1.*?Didn't find any major issues.*?"
                      r"Reviewed commit:\**\s*`([0-9a-f]{7,40})`", re.S)
_FAILED = {"failed", "error", "errored", "cancelled", "canceled", "timed_out", "skipped"}


def review_state(comments: list[dict], head: str) -> dict | None:
    """code_review for `head` from Codex's summary comment; None if no summary names `head`.
    Unparseable states are skipped, never raised: the PR is already open."""
    found = None
    for c in comments:
        for m in _STATE.finditer(c.get("body") or ""):
            try:
                cr = json.loads(m.group(1)).get("code_review")
            except (ValueError, AttributeError):
                continue
            if isinstance(cr, dict) and cr.get("commit_sha") == head:
                found = cr
    return found


def _receipt_clean(comments: list[dict], head: str) -> bool:
    return any((m := _RECEIPT.search(c.get("body") or "")) and head.startswith(m.group(1)) for c in comments)


def review_outcome(activity: dict, head: str) -> tuple[bool, list[dict], str]:
    """(finished, inline comments to address, note for the history) for the review of `head`.

    Findings are only the inline comments of Codex reviews on `head`: a review and its comments
    are created in one call, so they can't be read half-posted, and older commits' comments don't
    count. Clean needs explicit evidence (has_any_findings false, or the receipt); anything else
    keeps waiting, and the timeout reports the state."""
    reviews = [r for r in activity["reviews"] if r.get("commit_id") == head]
    ids = {r.get("id") for r in reviews}
    inline = [c for c in activity["inline"] if c.get("pull_request_review_id") in ids]
    state = review_state(activity["comments"], head)
    status = (state or {}).get("status")
    if status in _FAILED:
        return True, [], f"Codex review ended with status {status!r}"
    if (state and status == "completed" and state.get("has_any_findings") is False) \
            or _receipt_clean(activity["comments"], head):
        return True, [], ""
    if state and (status != "completed" or state.get("has_any_findings") is not True):
        return False, [], ""
    if not reviews:  # findings announced, review not posted yet; or no summary at all
        return False, [], ""
    if inline:
        return True, inline, ""
    links = ", ".join(r.get("html_url", "") for r in reviews)
    return True, [], f"Codex review has no inline comments; read it on the PR: {links}"


def codex_findings(inline: list[dict]) -> list[dict]:
    return [{"id": c["id"], "path": c.get("path", ""), "line": c.get("line") or c.get("original_line"),
             "body": c.get("body", "")}
            for c in inline if is_codex(c.get("user")) and not c.get("in_reply_to_id")]


VERDICTS = ("fixed", "not_an_issue")


def read_verdicts(path: Path, finding_ids: set[int]) -> list[dict]:
    """The agent's verdicts for known comments, deleted so it is never committed. Entries with an
    unknown id or verdict are dropped (those comments get the no-verdict reply); missing or
    malformed file -> []."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    finally:
        path.unlink(missing_ok=True)
    verdicts = []
    for v in data if isinstance(data, list) else []:
        if not isinstance(v, dict) or v.get("verdict") not in VERDICTS:
            continue
        try:
            vid = int(v.get("id"))
        except (TypeError, ValueError):
            continue
        if vid in finding_ids:
            verdicts.append({"id": vid, "verdict": v["verdict"], "reason": str(v.get("reason") or "")})
    return verdicts


def reply_text(verdict: dict | None, fix_sha: str | None, dropped: str | None) -> str:
    """dropped: why the fixes weren't pushed, e.g. "the fix didn't pass the ... checks"."""
    reason = (verdict or {}).get("reason", "").strip()
    kind = (verdict or {}).get("verdict")
    if kind == "not_an_issue":
        text = f"Not changed: {reason}"
    elif kind == "fixed" and fix_sha:
        text = f"Fixed in {fix_sha}. {reason}"
    elif kind == "fixed" and dropped:
        text = f"Confirmed, but {dropped}, so it wasn't pushed. Left for a human. {reason}"
    elif kind == "fixed":
        text = f"Marked as fixed, but no code changed. Left for a human. {reason}"
    else:
        text = "No verdict on this comment. Left for a human."
    return REPLY_PREFIX + text.strip()


def post_reply(pr: int, comment_id: int, body: str, cwd: str | Path) -> None:
    sh_stdout(["gh", "api", "-X", "POST", f"repos/{{owner}}/{{repo}}/pulls/{pr}/comments/{comment_id}/replies",
               "-f", f"body={body}"], cwd=cwd, timeout=300)
