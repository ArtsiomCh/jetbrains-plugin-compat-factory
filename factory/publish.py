"""The run's one GitHub write, as data (docs/design.md, "Publishing"). Every write is a terminal node's: a
new PR (open_pr, escalate, a first pause), a resumed PR finished or paused again, a hand-over, or the
checked tag. The node describes it as an Intent; execute() does it, in the node for local runs, or later
from the recorded file (`run.py publish`), which lets publishing move to a job that runs no agent-edited
code. Today that step runs in the same job."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import pause as pause_mod
from .repo_ops import (add_label, comment_pr, has_label, open_prs, parse_pr_url, pr_view, remove_label, run, sh,
                       sh_stdout, tail, update_pr)

VERSION = 1
PENDING = "publish_pending"
KINDS = ("pr", "resumed", "hand_over", "tag")


@dataclass
class Intent:
    kind: str
    worktree: str
    done: str               # the log line; {url} is replaced with the PR's
    sha: str = ""           # the commit pushed (pr, resumed) or tagged: the worktree's HEAD at the end
    branch: str = ""
    base: str = ""
    title: str = ""
    body: str = ""
    draft: bool = False
    label: str = ""         # pr: added once it's open (a first pause), then the title and body again
    label_text: str = ""
    cleanup: bool = False   # pr: a cleanup PR someone opened meanwhile is refused
    number: int = 0         # resumed, hand_over
    url: str = ""
    lease: str = ""         # resumed: the PR head the run started from
    block: str | None = None  # resumed: the state block to leave; None ends the pause (label and block go)
    progress: dict = field(default_factory=dict)  # resumed: see progress()
    ready: bool = False
    comment: str = ""       # hand_over
    tag: str = ""


# Paused fields that come from the PR's own block at publish time, not from the run.
_PRIOR = ("role", "cli", "reason", "resets_at", "paused_at")


def progress(state) -> dict:
    """The run's part of a resumed PR's progress block; _progress_block adds the pause it came from."""
    p = asdict(pause_mod.from_state(state, role="", cli="", reason="", resets_at=None, paused_at=0, head=""))
    return {k: v for k, v in p.items() if k not in (*_PRIOR, "head", "pending_head")}


def record(intent: Intent, path: str | Path) -> None:
    """Replaced, not appended: a NET_RETRY of the node records the same write again."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"version": VERSION, **asdict(intent)}), encoding="utf-8")
    os.replace(tmp, path)


def load(path: str | Path) -> Intent:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.pop("version", None) != VERSION:
        raise ValueError(f"{path}: not a version {VERSION} publish intent")
    known = {f.name for f in fields(Intent)}
    if unknown := set(data) - known:
        raise ValueError(f"{path}: unknown field(s) {', '.join(sorted(unknown))}")
    intent = Intent(**data)
    if problem := _invalid(intent):
        raise ValueError(f"{path}: {problem}")
    return intent


_SHA = re.compile(r"[0-9a-f]{40}")
_BRANCH = re.compile(r"compat(-cleanup)?/\d+(\.\d+)+")


def _invalid(i: Intent) -> str:
    """What a node never records: an empty sha would make a push refspec delete the ref."""
    if i.kind not in KINDS:
        return f"unknown kind {i.kind!r}"
    if i.kind != "hand_over" and not _SHA.fullmatch(i.sha):
        return f"a {i.kind} write needs the commit's full sha, not {i.sha!r}"
    if i.kind in ("pr", "resumed") and not _BRANCH.fullmatch(i.branch):
        return f"not a factory branch: {i.branch!r}"
    if i.kind == "tag" and not re.fullmatch(r"compat-checked/\d+(\.\d+)+", i.tag):
        return f"not a checked tag: {i.tag!r}"
    if i.kind in ("resumed", "hand_over") and not (type(i.number) is int and i.number > 0):
        return f"no PR number: {i.number!r}"
    if i.kind == "resumed" and not _SHA.fullmatch(i.lease):
        return f"no lease: {i.lease!r}"
    return ""


def status(i: Intent) -> str:
    """From the write, not recorded with it: the workflow's notify step trusts it."""
    if i.kind == "pr":
        return "paused" if i.label else "escalated" if i.draft else "pr_opened"
    if i.kind == "resumed":
        # `is not None`, as execute: an empty block still keeps the label.
        return "still_paused" if i.block is not None else "pr_opened" if i.ready else "escalated"
    return {"hand_over": "handed_over", "tag": "already_compatible"}[i.kind]


def execute(i: Intent) -> dict:
    """The node's update: status, pr_url and the log line. Idempotent, so NET_RETRY (or `run.py publish`'s
    own retry) can repeat it after any step succeeded."""
    if i.kind == "tag":
        sh(["git", "push", "origin", f"{i.sha}:refs/tags/{i.tag}"], cwd=i.worktree, check=True, timeout=300)
        return {"status": status(i), "history": [i.done]}
    if i.kind == "hand_over":
        # The label first: a retry after it then doesn't post the comment twice (a 404 on removal is fine).
        remove_label(i.number, i.worktree, pause_mod.LABEL)
        comment_pr(i.number, i.worktree, i.comment)
        url = i.url
    elif i.kind == "pr":
        url = _push_and_pr(i)
        if i.label:
            # At once: unlabelled, the draft would only mark its build handled, and no run would pick it
            # up. A crash between the two calls leaves a draft titled [paused] to label by hand.
            number = int(url.rstrip("/").rsplit("/", 1)[1])
            add_label(number, i.worktree, i.label, i.label_text)
            update_pr(number, i.worktree, title=i.title, body=i.body)  # when _push_and_pr found it (a retry)
    else:
        try:
            url = _publish_resumed(i)
        except NotOurs as e:
            return {"status": "already_handled", "history": [f"{e}; left as it is"]}
    return {"pr_url": url, "status": status(i), "history": [i.done.replace("{url}", url)]}


def _push_and_pr(i: Intent) -> str:
    wt = i.worktree
    if i.cleanup:
        # detect_target's open-PR check may be hours old (another run, or a PR reopened while this
        # one waited at the gate), and the lease below accepts a tip fetched after that PR's push.
        # A PR at our own HEAD is this write's earlier attempt (retry), not someone else's.
        if theirs := [p for p in open_prs(wt) if p["headRefName"] == i.branch and p.get("headRefOid") != i.sha]:
            raise RuntimeError(f"cleanup PR {theirs[0]['url']} was opened while this run worked; "
                               "not overwriting it")
    # The lease: a branch left by a run that died before opening its PR is factory-owned (detect_target
    # found no PR for it) and is replaced; the lease still refuses if the branch moved since
    # prepare_worktree's fetch (origin/<branch>, or none). The recorded commit, not whatever HEAD is now.
    # 5 min, not sh's hour: the job's time guard leaves budget.PUBLISH for the push and the PR calls.
    sh(["git", "push", f"--force-with-lease={i.branch}", "origin", f"{i.sha}:refs/heads/{i.branch}"],
       cwd=wt, check=True, timeout=300)
    existing = [p for p in open_prs(wt) if p["headRefName"] == i.branch]
    if existing:
        return existing[0]["url"]
    out = sh_stdout(["gh", "pr", "create", "--base", i.base, "--head", i.branch,
                     "--title", i.title, "--body", i.body] + (["--draft"] if i.draft else []), cwd=wt)
    return parse_pr_url(out)


class NotOurs(Exception):
    """The resumed PR changed hands during the run: closed, merged, marked ready, unlabelled (the
    maintainer took it) or pushed to. Nothing is published."""


def _progress_block(i: Intent, prior: pause_mod.Paused, head: str, pending_head: str = "") -> str:
    """The resumed PR's block with this run's progress (attempts, review, reasons) and the pause it
    came from: what a run after a crash here restores."""
    return pause_mod.render(pause_mod.Paused(**i.progress, **{k: getattr(prior, k) for k in _PRIOR},
                                             head=head, pending_head=pending_head))


def _publish_resumed(i: Intent) -> str:
    """Updates the resumed draft. Each step is safe to repeat (NET_RETRY, or the next night after a
    crash): the commit about to be pushed and this run's progress are recorded first, so a later run
    accepts the push as the factory's (prepare_worktree) and keeps the attempts it used; the block stays
    until the PR is ready and unlabelled, and the label goes last, so a run that dies early leaves the
    PR resumable. block None: finishing (ready or escalated), the block goes at the end."""
    wt, number, local = i.worktree, i.number, i.sha
    pr = pr_view(number, wt)
    remote = pr["headRefOid"]
    if pr["state"] != "OPEN" or not has_label(pr, pause_mod.LABEL) or pr.get("baseRefName") != i.base:
        raise NotOurs(f"PR {pr['url']} is no longer open, labelled {pause_mod.LABEL} and based on {i.base}")
    if remote not in (i.lease, local):  # local: this write's own push, before a retry
        raise NotOurs(f"PR {pr['url']} was pushed to during the run")
    if not pr.get("isDraft") and not (i.ready and remote == local):  # ready: this write's, before a retry
        raise NotOurs(f"PR {pr['url']} was marked ready by someone")
    try:
        prior = pause_mod.parse(pr["body"])
    except ValueError as e:  # prepare_worktree read it at the start: a hand edit since
        raise NotOurs(f"PR {pr['url']}'s state block was edited during the run ({e})") from e
    if remote != local:
        update_pr(number, wt, body=pause_mod.with_block(pr["body"], _progress_block(i, prior, i.lease, local)))
        # The lease: the PR head this run started from. A merge commit or new commits fast-forward it.
        sh(["git", "push", f"--force-with-lease={i.branch}:{i.lease}", "origin",
            f"{local}:refs/heads/{i.branch}"], cwd=wt, check=True, timeout=300)
    update_pr(number, wt, title=i.title, body=pause_mod.with_block(i.body, i.block or _progress_block(i, prior, local)))
    if i.ready and pr.get("isDraft"):
        rc, out, err = run(["gh", "pr", "ready", str(number)], cwd=wt, timeout=300)
        if rc != 0:  # unverified with a fine-grained PAT (2026-11-29); the maintainer can do it
            comment_pr(number, wt, f"The factory couldn't mark this PR ready for review; please do: "
                                   f"{tail(out + err, 3)}")
    if i.block is None:
        remove_label(number, wt, pause_mod.LABEL)
        update_pr(number, wt, body=pause_mod.with_block(i.body, None))
    return pr["url"]
