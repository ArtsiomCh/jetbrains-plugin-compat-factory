"""Codex's GitHub code review on the factory's PR: read its comments, reply to each one.

Codex reviews the PR on OpenAI's side under the maintainer's ChatGPT plan (enable Code review and
Automatic reviews for the repo in Codex settings), so CI needs no Codex login. All calls go through
`gh` in the worktree, whose `origin` remote gives `{owner}/{repo}`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .repo_ops import sh_stdout

# Unconfirmed login of the Codex GitHub app; any Bot whose login contains "codex" also counts.
DEFAULT_CODEX_BOTS = "chatgpt-codex-connector[bot]"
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


def codex_activity(pr: int, cwd: str | Path) -> dict[str, list[dict]]:
    base = f"repos/{{owner}}/{{repo}}"
    return {key: [x for x in _gh_json(f"{base}/{path}?per_page=100", cwd) if is_codex(x.get("user"))]
            for key, path in (("reviews", f"pulls/{pr}/reviews"),
                              ("comments", f"issues/{pr}/comments"),
                              ("inline", f"pulls/{pr}/comments"))}


def review_finished(activity: dict[str, list[dict]]) -> bool:
    """Codex reacts with eyes first, then posts either a review or a 'no major issues' comment."""
    return bool(activity["reviews"] or activity["comments"])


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
