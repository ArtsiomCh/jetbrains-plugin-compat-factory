"""The run's one GitHub write, as data (docs/design.md, "Publishing"). Every write is a terminal node's: a
new PR (open_pr, escalate, a first pause), a resumed PR finished or paused again, a hand-over, or the
checked tag. The node describes it as an Intent; execute() does it, in the node for local runs, or, for a
run continued from `prepare`, from the recorded file in a job that runs no agent-edited code
(`run.py publish`, rebuilt by checked())."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import uuid
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Literal, get_args

from . import limits, routes
from . import pause as pause_mod
from .exception_sources import FLAT_TEST, resource_roots, source_kind, source_packages, test_root
from .gradle_bound import check_bound
from .repo_ops import (SetupError, add_label, added_paths, comment_pr, comments_text, current_remote, gh_env, guard_checks, has_label, head_prs,
                       parse_pr_url, pr_view, protected_paths, remove_label, rev, run, sh, sh_stdout, tail, update_pr)

VERSION = 1
PENDING = "publish_pending"
REFUSED = "publish_refused"
KINDS = ("pr", "resumed", "hand_over", "tag")
LABEL_TEXT = "The factory continues this PR on a nightly run"
CONFIRMATION_HOLD = "a correctness or compatibility concern lacks fresh confirmation"
DRAFT_HEADER = "Draft for a human review: {}. Check that, then mark it ready.\n\n"
# selfeval's public run stats, written next to the recorded intent.
STATS_FILE = "retro-stats.json"
MAX_STATS_BYTES = 16_384
# Why a run ended (selfeval._stop). Here because selfeval imports this module.
Stop = Literal["finished", "held_concerns", "nothing_to_change", "coder_limit", "reviewer_limit",
               "reviewer_failed", "job_time", "attempts_used", "target_not_verified", "no_progress", "maintainer",
               "handed_over", "error", "interrupted", "unknown"]
_STOPS = frozenset({"", *get_args(Stop)})  # "": not recorded


def checked_tag(build: str) -> str:
    """Marks a build verified with nothing to change. A tag, not a branch: one is pushed per
    checked build, and tags stay out of the branch list."""
    return f"compat-checked/{build}"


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
    label: str = ""         # pr: added only on creation (a first pause)
    label_text: str = ""
    cleanup: bool = False   # pr: a cleanup PR someone opened meanwhile is refused
    number: int = 0         # resumed, hand_over
    url: str = ""
    lease: str = ""         # resumed, hand_over: the PR head the run started from
    prior_body: str = ""    # the same head can be paused again with a later review
    op: str = ""            # the run's id: in a resumed or hand-over write's done marker (done_marker); every
                            # recorded write has it, and checked() takes only the prepared run's
    block: str | None = None  # resumed: the state block to leave; None ends the pause (the label goes)
    progress: dict = field(default_factory=dict)  # resumed: see progress()
    ready: bool = False
    held: bool = False      # pr (a draft) or resumed (not ready): finished, held for a human (nodes.held_reason)
    comment: str = ""       # hand_over
    tag: str = ""
    attempts: int = 0
    # For the provenance marker only; load() takes them from STATS_FILE, never from the intent itself.
    review_rounds: int | None = None
    stop: str = ""
    pinned_base: str = ""
    limits: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)


# Paused fields that come from the PR's own block at publish time, not from the run.
_PRIOR = ("role", "cli", "reason", "resets_at", "paused_at")


def progress(state) -> dict:
    """The run's part of a resumed PR's progress block; _progress_block adds the pause it came from."""
    p = asdict(pause_mod.from_state(state, role="", cli="", reason="", resets_at=None, paused_at=0, head=""))
    return {k: v for k, v in p.items() if k not in (*_PRIOR, "head", "pending_head")
            and (k != "limits" or v is not None)}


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
    return replace(intent, **_run_stats(Path(path)))


def _run_stats(intent: Path) -> dict:
    """review_rounds and stop from the run's stats beside the intent, checked; nothing else of that untrusted
    file. A missing or unusable file leaves them unknown: it must never cost the write."""
    unknown = {"review_rounds": None, "stop": ""}
    path = intent.with_name(STATS_FILE)
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_STATS_BYTES or info.st_nlink != 1:
            return unknown
        with path.open("rb") as file:
            raw = file.read(MAX_STATS_BYTES + 1)
        if len(raw) > MAX_STATS_BYTES:
            return unknown
        data = json.loads(raw)
        rounds, stop = data["review_rounds"], data.get("stop", "")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return unknown
    return {"review_rounds": rounds if type(rounds) is int and 0 <= rounds <= 9999 else None,
            "stop": stop if isinstance(stop, str) and stop in _STOPS else ""}


_SHA = re.compile(r"[0-9a-f]{40}")
_BRANCH = re.compile(r"compat(-cleanup)?/[0-9]+(\.[0-9]+)+")
EXCEPTION_BRANCH = re.compile(r"exception/[a-f0-9]{64}")
EXCEPTION_MESSAGE = "Fix a reported plugin exception"
REVIEW_REF = "refs/factory/exception-review"


def exception_commit(repo, base, tree, *, write=False):
    # The prepared base fixes the timestamp too. Recompute the exact object at the trust boundary,
    # including every header, so neither extra parents nor arbitrary metadata can reach the PR.
    stamp = sh_stdout(["git", "show", "-s", "--format=%ct", base], cwd=repo).strip()
    identity = f"compat-factory <compat-factory@users.noreply.github.com> {stamp} +0000"
    data = (f"tree {tree}\nparent {base}\nauthor {identity}\ncommitter {identity}\n\n{EXCEPTION_MESSAGE}\n")
    cmd = ["git", "hash-object", "-t", "commit", "--stdin"]
    if write:
        cmd.append("-w")
    return subprocess.check_output(cmd, cwd=repo, input=data.encode("ascii"), timeout=30).decode().strip()


def check_exception_commit(repo, base, sha):
    tree = sh_stdout(["git", "rev-parse", f"{sha}^{{tree}}"], cwd=repo).strip()
    if exception_commit(repo, base, tree) != sha:
        raise Refused("exception commit does not match the prepared base and fixed metadata")


def exception_sources(repo, base, sha):
    raw = sh_stdout(["git", "diff", "--raw", "--no-abbrev", "--no-renames", "-z", base, sha, "--"], cwd=repo)
    fields = raw.split("\0")
    if fields.pop() or len(fields) % 2:
        return False
    production = False
    flat_packages = None
    test_roots = set()
    try:
        resources = resource_roots(repo, base)
    except (OSError, RuntimeError):
        return False
    for header, path in zip(fields[::2], fields[1::2]):
        entry = re.fullmatch(r":(000000|100644|100755) (000000|100644|100755) ([0-9a-f]+) ([0-9a-f]+) ([AMD])", header)
        if not entry or path.startswith(resources):
            return False
        if FLAT_TEST.fullmatch(path):
            test_roots.add("tests")
            continue
        source = source_kind(path)
        if not source:
            return False
        if source == "test" and path.startswith("src/test/"):
            test_roots.add("src/test")
        if source == "flat":
            # Only a production package present on the pinned base can authorize this wider root.
            if flat_packages is None:
                flat_packages = {p.rsplit("/", 1)[0] for p, _ in source_packages(repo, base) if source_kind(p) == "flat"}
            if path.rsplit("/", 1)[0] not in flat_packages:
                return False
        production |= source != "test" and entry[3] != entry[4]
    if not production or not test_roots:
        return production
    try:
        return test_roots == {test_root(repo, base)}
    except (OSError, RuntimeError):
        return False


_TYPES = {"draft": bool, "cleanup": bool, "ready": bool, "held": bool, "number": int, "progress": dict,
          "attempts": int, "review_rounds": int, "limits": dict, "evidence": dict}


def _invalid(i: Intent) -> str:
    """What a node never records: an empty sha would make a push refspec delete the ref."""
    for f in fields(Intent):
        value, wanted = getattr(i, f.name), _TYPES.get(f.name, str)
        if not (type(value) is wanted or (f.name in ("block", "review_rounds") and value is None)):
            return f"{f.name} isn't a {wanted.__name__}"
    if i.kind not in KINDS:
        return f"unknown kind {i.kind!r}"
    if i.ready and i.block is not None:
        return "a PR marked ready keeps no pause block"
    if i.held and not ((i.kind == "pr" and i.draft and not i.label)
                       or (i.kind == "resumed" and not i.ready and i.block is None)):
        return "only a finished draft is held for review"
    if i.kind != "hand_over" and not _SHA.fullmatch(i.sha):
        return f"a {i.kind} write needs the commit's full sha, not {i.sha!r}"
    if i.kind in ("pr", "resumed") and not (_BRANCH.fullmatch(i.branch) or
            (i.kind == "pr" and EXCEPTION_BRANCH.fullmatch(i.branch) and not (i.cleanup or i.label or i.block))):
        return f"not a factory branch: {i.branch!r}"
    if i.kind in ("pr", "resumed") and i.branch == i.base:
        return f"{i.branch!r} is the PR's base"
    if i.kind == "tag" and not re.fullmatch(r"compat-checked/[0-9]+(\.[0-9]+)+", i.tag):
        return f"not a checked tag: {i.tag!r}"
    if i.kind in ("resumed", "hand_over") and not (type(i.number) is int and i.number > 0):
        return f"no PR number: {i.number!r}"
    if i.kind == "resumed" and not _SHA.fullmatch(i.lease):
        return f"no lease: {i.lease!r}"
    if i.kind in ("resumed", "hand_over") and not re.fullmatch(r"[0-9a-f]{32}", i.op):
        return f"no write id: {i.op!r}"
    return ""


def new_op() -> str:
    return uuid.uuid4().hex


def done_marker(op: str) -> str:
    """Left by a write that unlabels a paused PR, just before the label goes: a retry that finds the PR
    unlabelled tells its own finished write (the marker) from the maintainer's takeover (none) without
    touching the PR, and detect_target doesn't resume a draft that holds one. The run's random id: only
    those who can read its artifacts know it before it's posted."""
    return f"<!-- compat-factory-done {op} -->"


DONE = "<!-- compat-factory-done "
PROVENANCE = "compat-factory-provenance"
_PROVENANCE_BLOCK = re.compile(r"\n*<!-- " + PROVENANCE + r" (\{[^\n]*?\}) -->")
_BUILD = re.compile(r"[0-9]+(?:\.[0-9]+)+")
FACTORY_TREE = Path(__file__).resolve().parents[1]


def factory_sha(tree: Path = FACTORY_TREE) -> str:
    sha = rev(tree, "HEAD") if (tree / ".git").exists() else ""
    return sha if _SHA.fullmatch(sha) else ""


@dataclass(frozen=True)
class Provenance:
    base_sha: str
    head_sha: str
    factory_sha: str
    run_id: str
    attempts: int
    mode: str
    target_build: str
    github_run_id: str = ""  # the publishing workflow run's; "" outside Actions
    github_run_attempt: str = ""
    # Absent from markers written before 2026-12-20; pr_eval then reads the run-end comment's report link.
    review_rounds: int | None = None
    stop: str = ""  # a Stop, or "" when unknown

    def __post_init__(self):
        def text(pattern: str):
            return lambda v: isinstance(v, str) and re.fullmatch(pattern, v)

        checks = {"base_sha": text(_SHA.pattern), "head_sha": text(_SHA.pattern), "factory_sha": text(_SHA.pattern),
                  "run_id": text(r"[0-9a-f]{32}"), "attempts": lambda v: type(v) is int and v >= 0,
                  "mode": lambda v: v in ("compat", "cleanup"), "target_build": text(_BUILD.pattern),
                  "github_run_id": text(r"(?:[0-9]{1,20})?"), "github_run_attempt": text(r"(?:[0-9]{1,20})?"),
                  "review_rounds": lambda v: v is None or (type(v) is int and 0 <= v <= 9999),
                  "stop": lambda v: isinstance(v, str) and v in _STOPS}
        if bad := [name for name, ok in checks.items() if not ok(getattr(self, name))]:
            raise ValueError(f"invalid factory provenance: {', '.join(bad)}")

    def render(self) -> str:
        data = {key: value for key, value in asdict(self).items() if value not in ("", None)}
        return f"<!-- {PROVENANCE} {json.dumps(data, separators=(',', ':'))} -->"


def parse_provenance(body: str) -> Provenance:
    blocks = _PROVENANCE_BLOCK.findall(body)
    if len(blocks) != 1:
        raise ValueError("expected one factory provenance marker")
    try:
        return Provenance(**json.loads(blocks[0]))
    except TypeError as error:
        raise ValueError("invalid factory provenance fields") from error


def _run_number(name: str) -> str:
    value = os.environ.get(name, "")
    return value if re.fullmatch(r"[0-9]{1,20}", value) else ""


def _pr_body(i: Intent, block: str | None) -> str:
    if EXCEPTION_BRANCH.fullmatch(i.branch):
        return i.body
    mode = "cleanup" if i.branch.startswith("compat-cleanup/") else "compat"
    marker = ""
    try:
        if i.op:
            base = i.pinned_base or rev(i.worktree, f"refs/remotes/{current_remote()}/{i.base}")
            marker = Provenance(base, i.sha, factory_sha(), i.op, i.attempts, mode, i.branch.split("/", 1)[1],
                                _run_number("GITHUB_RUN_ID"), _run_number("GITHUB_RUN_ATTEMPT"), i.review_rounds,
                                i.stop).render()
    except ValueError as error:
        print(f"Provenance marker omitted: {error}")
    suffix = "\n\n".join(part for part in (marker, block) if part)
    return pause_mod.with_block(_PROVENANCE_BLOCK.sub("", i.body), suffix or None)


def status(i: Intent) -> str:
    """From the write, not recorded with it: the workflow's notify step trusts it."""
    if i.kind == "pr":
        return ("paused" if i.label else "held_as_draft" if i.held else "escalated" if i.draft else "pr_opened")
    if i.kind == "resumed":
        # `is not None`, as execute: an empty block still keeps the label.
        return ("still_paused" if i.block is not None else "pr_opened" if i.ready
                else "held_as_draft" if i.held else "escalated")
    return {"hand_over": "handed_over", "tag": "already_compatible"}[i.kind]


def reconcile(i: Intent, lease: str | None) -> dict:
    """After an uncertain push, reuse only the original lease or this intent's exact result."""
    if i.kind in ("pr", "tag"):
        if problem := _invalid(i):
            raise Refused(f"not a factory write: {problem}")
        ref = f"refs/heads/{i.branch}" if i.kind == "pr" else f"refs/tags/{i.tag}"
        out = sh_stdout(["git", "ls-remote", "--refs", current_remote(), ref], cwd=i.worktree, timeout=300)
        tip = next((line.split()[0] for line in out.splitlines() if line.endswith("\t" + ref)), "")
        if i.kind == "tag":
            if tip == i.sha:
                return {"status": status(i), "history": [i.done]}
            if tip:
                raise Refused(f"Remote {ref} points at another commit")
        else:
            if tip not in (lease or "", i.sha):
                raise RuntimeError(f"Push rejected: remote {ref} changed since preparation")
            matching = []
            for pr in head_prs(i.branch, i.worktree, "all"):
                if pr.get("isCrossRepository") or pr["headRefName"] != i.branch:
                    continue
                if EXCEPTION_BRANCH.fullmatch(i.branch):
                    return {"status": "already_handled", "history": ["Exception PR already exists"]}
                if pr["headRefOid"] != i.sha:
                    continue
                if pr.get("state") in ("CLOSED", "MERGED"):
                    return {"status": "already_handled", "history": [f"PR {pr['url']} already closed"]}
                if pr.get("baseRefName", i.base) != i.base or tip != i.sha:
                    raise Refused(f"PR {pr['url']} no longer matches the saved write")
                matching.append(pr)
            if i.draft and matching:
                return _existing_draft(_initial_pr(i), matching)
            return execute(i, lease, pushed=tip == i.sha)
    return execute(i, lease)


def _initial_pr(i: Intent) -> Intent:
    pause = pause_mod.BLOCK.search(i.body) if i.label else None
    return replace(i, body=_pr_body(i, pause.group(0).strip() if pause else None))


def execute(i: Intent, lease: str | None = None, *, pushed: bool = False) -> dict:
    """The node's update: status, pr_url and the log line. Idempotent, so NET_RETRY (or `run.py publish`'s
    own retry) can repeat it after any step succeeded. lease: a new PR branch's expected tip ("" = must
    not exist), from a prepared run (checked()); None leaves it to the fetched <remote>/<branch>."""
    # Every write, not only a loaded one: checked() and an in-process run build their own, and on a plan
    # without branch protection nothing on GitHub keeps the token's push off the default branch.
    if problem := _invalid(i):
        raise Refused(f"not a factory write: {problem}")
    if i.kind == "tag":
        sh(["git", "push", "--no-follow-tags", current_remote(), f"{i.sha}:refs/tags/{i.tag}"], cwd=i.worktree,
           check=True, timeout=300)
        return {"status": status(i), "history": [i.done]}
    if i.kind == "hand_over":
        if not _hand_over(i):
            return {"status": "already_handled",
                    "history": [f"PR {i.url} is no longer the factory's paused draft; left as it is"]}
        url = i.url
    elif i.kind == "pr":
        i = _initial_pr(i)
        result = _push_and_pr(i, lease, pushed=pushed)
        if isinstance(result, dict):
            return result
        url = result
        if i.label:
            number = int(url.rstrip("/").rsplit("/", 1)[1])
            add_label(number, i.worktree, i.label, i.label_text)
    else:
        try:
            url = _publish_resumed(i)
        except NotOurs as e:
            return {"status": "already_handled", "history": [f"{e}; left as it is"]}
    return {"pr_url": url, "status": status(i), "history": [i.done.replace("{url}", url)]}


def _hand_over(i: Intent) -> bool:
    """Comment, then unlabel: the label goes last, so a retry finds its own comment (the marker) on a
    PR still labelled and only unlabels it. False: the PR changed hands, nothing written. Not covered:
    a takeover between the check and the comment leaves the comment; a label that can't be removed
    leaves a commented draft the next run may resume."""
    pr, marker = pr_view(i.number, i.worktree), done_marker(i.op)
    labelled = pr["state"] == "OPEN" and has_label(pr, pause_mod.LABEL)
    if labelled and (pr.get("body") or "").replace("\r\n", "\n") != i.prior_body:
        return False
    if not (labelled and pr.get("isDraft") and pr.get("headRefOid") == i.lease):
        if marker not in comments_text(i.number, i.worktree):
            return False
        if labelled:  # this write's comment already handed it over (a push since changes nothing)
            remove_label(i.number, i.worktree, pause_mod.LABEL)
        return True
    if marker not in comments_text(i.number, i.worktree):
        comment_pr(i.number, i.worktree, f"{i.comment}\n\n{marker}")
    remove_label(i.number, i.worktree, pause_mod.LABEL)
    return True


def _branch_prs(i: Intent) -> list[dict]:
    """This repo's open PRs from the branch: a fork's PR can have the same branch name."""
    prs = (head_prs(i.branch, i.worktree, "all") if EXCEPTION_BRANCH.fullmatch(i.branch)
           else head_prs(i.branch, i.worktree))
    return [p for p in prs if p["headRefName"] == i.branch and not p.get("isCrossRepository")]


def _retry_body(expected_body: str, actual: str, *, first_pause=False) -> str:
    try:
        marker = parse_provenance(actual)
        expected = parse_provenance(expected_body)
        if (marker.run_id == expected.run_id and expected.github_run_id
                and marker.github_run_id == expected.github_run_id
                and expected.github_run_attempt and marker.github_run_attempt):
            original = replace(expected, github_run_attempt=marker.github_run_attempt)
            expected_body = expected_body.replace(expected.render(), original.render(), 1)
            if first_pause and pause_mod.BLOCK.search(expected_body):
                stamp = pause_mod.parse(actual).paused_at
                if type(stamp) not in (float, int) or not 0 < stamp <= pause_mod.now():
                    return ""
                block = replace(pause_mod.parse(expected_body), paused_at=stamp)
                expected_body = expected_body.replace(_block_of(expected_body), pause_mod.render(block), 1)
    except ValueError:
        pass  # Without valid provenance only an exact match can succeed.
    return expected_body


def _existing_draft(i: Intent, prs: list[dict]) -> dict:
    if len(prs) != 1:
        raise Refused(f"Ambiguous drafts from {i.branch}")
    pr = pr_view(prs[0]["number"], i.worktree)
    actual = (pr.get("body") or "").replace("\r\n", "\n")
    if i.label:
        # A crash before labelling and a maintainer removing the label look identical.
        try:
            if parse_provenance(actual).run_id != i.op or not has_label(pr, i.label):
                raise Refused(f"Paused PR from {i.branch} no longer matches the saved write")
        except ValueError as error:
            raise Refused("Cannot identify the paused PR's operation") from error
    if (pr.get("state") != "OPEN" or pr.get("isDraft") is not True
            or pr.get("headRefName") != i.branch or pr.get("headRefOid") != i.sha
            or pr.get("baseRefName") != i.base or pr.get("title") != i.title
            or actual != _retry_body(i.body.replace("\r\n", "\n"), actual, first_pause=bool(i.label))):
        raise Refused(f"Draft PR from {i.branch} no longer matches the saved write")
    url = pr["url"]
    return {"pr_url": url, "status": status(i), "history": [i.done.replace("{url}", url)]}


def _push_and_pr(i: Intent, lease: str | None = None, *, pushed: bool = False) -> str | dict:
    wt = i.worktree
    # detect_target's open-PR check may be hours old (another run, a PR reopened while this one waited
    # at the gate), and the lease below accepts a tip fetched after that PR's push. A PR at our own
    # commit is this write's earlier attempt (a retry), not someone else's.
    prs = _branch_prs(i)
    if EXCEPTION_BRANCH.fullmatch(i.branch) and prs:
        return {"status": "already_handled", "history": ["Exception PR already exists"]}
    if i.draft and prs:
        return _existing_draft(i, prs)
    if theirs := [p for p in prs if p.get("headRefOid") != i.sha]:
        raise RuntimeError(f"PR {theirs[0]['url']} from {i.branch} was opened while this run worked; "
                           "not overwriting it")
    # The lease: a branch left by a run that died before opening its PR is factory-owned (detect_target
    # found no PR for it) and is replaced; the lease still refuses if the branch moved since
    # prepare_worktree's fetch (<remote>/<branch>, or none). The recorded commit, not whatever HEAD is now.
    # 5 min, not sh's hour: the job's time guard leaves budget.PUBLISH for the push and the PR calls.
    if not pushed:
        if lease is None:
            lease = rev(wt, f"refs/remotes/{current_remote()}/{i.branch}")
        expect = f"refs/heads/{i.branch}:{lease}"
        sh(["git", "push", "--no-follow-tags", f"--force-with-lease={expect}", current_remote(),
            f"{i.sha}:refs/heads/{i.branch}"], cwd=wt, check=True, timeout=300)
    prs = _branch_prs(i)
    if EXCEPTION_BRANCH.fullmatch(i.branch) and prs:
        return {"status": "already_handled", "history": ["Exception PR already exists"]}
    if i.draft and prs:
        return _existing_draft(i, prs)
    if existing := [p for p in prs if p.get("baseRefName", i.base) == i.base]:
        return existing[0]["url"]
    # The body on stdin: a failed call's error shows its command line, which the log would then show
    # (a run's text must not reach workflow commands), and Windows limits a command line to 32k.
    out = sh_stdout(["gh", "pr", "create", "--base", i.base, "--head", i.branch, "--title", i.title,
                     "--body-file", "-"] + (["--draft"] if i.draft else []), cwd=wt, input=i.body, env=gh_env(wt))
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
    accepts the push as the factory's (prepare_worktree) and keeps the attempts it used. block None:
    finishing (ready or escalated); the label goes last, after the body gets this write's done marker,
    so a run that dies early leaves the PR resumable, and a retry that finds it unlabelled knows its own
    finished write from a takeover. The hidden block stays in the finished PR: no run picks an
    unlabelled one."""
    wt, number, local = i.worktree, i.number, i.sha
    pr = pr_view(number, wt)
    remote = pr["headRefOid"]
    done = done_marker(i.op)
    actual = (pr.get("body") or "").replace("\r\n", "\n")
    try:
        prior = pause_mod.parse(i.prior_body)
    except ValueError as e:
        raise NotOurs(f"PR {pr['url']} has no saved pause to resume") from e
    pending = pause_mod.with_block(i.prior_body, _progress_block(i, prior, i.lease, local))
    body = _pr_body(i, i.block or _progress_block(i, prior, local)).replace("\r\n", "\n")
    if i.block is None:
        body += f"\n\n{done}"
    result = remote == local and actual == _retry_body(body, actual) and pr.get("title") == i.title
    if (i.block is None and pr["state"] == "OPEN" and not has_label(pr, pause_mod.LABEL)
            and result and pr.get("baseRefName") == i.base
            and pr.get("isDraft") is (not i.ready)):
        # This write finished; its response was lost. Not told apart: a takeover in the seconds
        # between the final body update and the label removal.
        return pr["url"]
    if pr["state"] != "OPEN" or not has_label(pr, pause_mod.LABEL) or pr.get("baseRefName") != i.base:
        raise NotOurs(f"PR {pr['url']} is no longer open, labelled {pause_mod.LABEL} and based on {i.base}")
    if remote not in (i.lease, local):  # local: this write's own push, before a retry
        raise NotOurs(f"PR {pr['url']} was pushed to during the run")
    if not pr.get("isDraft") and not (i.ready and result):
        raise NotOurs(f"PR {pr['url']} was marked ready by someone")
    if not (result or (remote == i.lease and actual == i.prior_body)
            or (local != i.lease and actual == pending)):
        raise NotOurs(f"PR {pr['url']}'s pause changed during the run")
    if remote != local:
        update_pr(number, wt, body=pending)
        # The lease: the PR head this run started from. A merge commit or new commits fast-forward it.
        sh(["git", "push", "--no-follow-tags", f"--force-with-lease={i.branch}:{i.lease}", current_remote(),
            f"{local}:refs/heads/{i.branch}"], cwd=wt, check=True, timeout=300)
    if not result:
        update_pr(number, wt, title=i.title, body=body)
    if i.ready and pr.get("isDraft"):
        rc, out, err = run(["gh", "pr", "ready", str(number)], cwd=wt, timeout=300, env=gh_env(wt))
        # A lost response fails too: look again. One comment per write, retries included.
        # Works with the hub App's token (2026-12-03); if it fails, the comment asks the maintainer.
        if rc != 0 and pr_view(number, wt).get("isDraft"):
            note = f"<!-- compat-factory-ready {i.op} -->"
            if note not in comments_text(number, wt):
                comment_pr(number, wt, f"The factory couldn't mark this PR ready for review; please do: "
                                       f"{tail(out + err, 3)}\n\n{note}")
    if i.block is None:
        remove_label(number, wt, pause_mod.LABEL)
    return pr["url"]


# ---------------------------------------------------------------- checked publishing (a prepared run)

class Refused(Exception):
    """Nothing is published: the write isn't one the factory makes (execute), or a prepared run's
    recorded write doesn't fit what prepare recorded (checked). Not retried."""


def require_bound(repo, base, sha, build):
    try:
        return check_bound(repo, base, sha, build)
    except SetupError as e:
        raise Refused(str(e)) from e


MAX_TITLE, MAX_TEXT = 256, 65_536  # GitHub's limits
MAX_BUNDLE = 1 << 30
# In the rebuilt repository: the prepared base and the pushed commit, for the report's names (selfeval.py).
BASE_REF, RESULT_REF = "refs/factory/base", "refs/factory/result"
_PROGRESS_KEYS = {f.name for f in fields(pause_mod.Paused)} - {*_PRIOR, "head", "pending_head", "limits"}


def _check_limits(i: Intent, state: dict, allowed: str) -> None:
    """Compute can add a hold. It cannot attest to a fresh review or erase prepare's hold."""
    try:
        floor = limits.validate(state.get("limits", limits.initial()))
        current = limits.validate(i.limits)
        block = pause_mod.parse(allowed or i.block) if allowed or i.block else None
        if block and block.limits != current:
            raise ValueError
        if i.kind == "resumed" and limits.validate(i.progress.get("limits")) != current:
            raise ValueError
        if i.evidence and (not current["hold"] or not i.held):
            raise ValueError
        if any(current[k] < floor[k] for k in ("decisions", "consults", "grills", "corrected", "spent", "hold")):
            raise ValueError
        for review in (state.get("review"), i.progress.get("round"), block and block.round):
            if review and any(c["kind"] in routes.HOLDING_KINDS for c in review["concerns"]) and not current["hold"]:
                raise ValueError
        if current["hold"] and is_ready(i):
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError) as e:
        raise Refused("missing or inconsistent orchestration limits or review hold") from e


def checked(i: Intent, record: dict, repo: Path, bundle: Path | None) -> tuple[Intent, str | None]:
    out, lease = candidate(i, record, repo, bundle)
    if out.held and i.evidence:
        from .confirmation import apply_receipt
        out = apply_receipt(i, out, record, repo, os.environ.get("FACTORY_CONFIRMATION", ""))
    if record["state"].get("exception"):
        proven = os.environ.get("FACTORY_REGRESSION") == regression_receipt(record, out.sha)
        draft = out.draft or not proven or record["state"]["exception"].get("inferred", False)
        body = ("Proposed fix for a reported runtime failure. Please review the code before merging.\n\n"
                + ("A matching regression failed on base and passed on this commit." if proven else
                   "Matching regression not confirmed. Reproduce and validate the fix before marking ready."))
        if out.held:
            body += "\n\nReview the final revision and resolve any concerns before marking ready."
        out = replace(out, title=EXCEPTION_MESSAGE, body=body, draft=draft, held=draft,
                      done="Exception PR: {url}")
    return out, lease


def regression_receipt(record, head):
    return ":".join((_run_id(record), record["base_sha"], head, record["state"]["exception"]["fingerprint"]))


def candidate(i: Intent, record: dict, repo: Path, bundle: Path | None) -> tuple[Intent, str | None]:
    """The write to carry out, rebuilt from `record` (prep.json, trusted) and git, with only what `i`
    (written next to agent-edited code, untrusted) may decide: which kind of end the run reached, the
    commit (from `bundle`, checked to build on the prepared one), and the PR's text. `repo`: rebuilt
    from prepare's bundle (prep.materialize), so origin and its refs are the prepared ones. Also
    returns the new PR branch's lease.
    Not checkable here: that the run verified and reviewed what it claims. A tampered run can still
    publish code that passes the guards, or tag a build as checked; the merge stays the maintainer's."""
    state, resume = record["state"], record["state"].get("resume")
    if evidence := state.get("exception"):
        branch = "exception/" + evidence["fingerprint"]
        if (not EXCEPTION_BRANCH.fullmatch(branch) or record["branch"] != branch or i.branch != branch
                or i.kind != "pr" or i.label or i.block is not None or i.cleanup or i.tag or resume
                or state.get("also_fix") or record["branch_sha"] or i.base != record["base"]
                or i.pinned_base != record["base_sha"] or i.attempts < 1 or i.base == branch):
            raise Refused("exception write does not match preparation")
    elif EXCEPTION_BRANCH.fullmatch(i.branch) or EXCEPTION_BRANCH.fullmatch(record.get("branch", "")):
        raise Refused("exception branch outside exception preparation")
    if record["verify_only"]:
        raise Refused("a verify-only run publishes nothing")
    # A write recorded by another run (an earlier one's file next to this record) could otherwise pass:
    # a tag only needs the prepared base, which runs for two builds can share.
    if not i.op:  # recorded before every write carried its run's id
        raise Refused("the recorded write has no run id; rerun from prepare")
    if i.op != _run_id(record):
        raise Refused("the recorded write is another run's: its id isn't the prepared run's")
    if i.kind not in (("resumed", "hand_over") if resume else ("pr", "tag")):
        raise Refused(f"a {i.kind} write doesn't fit a {'resumed' if resume else 'new'} run")
    for name, limit in (("title", MAX_TITLE), ("body", MAX_TEXT), ("comment", MAX_TEXT)):
        if len(getattr(i, name)) > limit:
            raise Refused(f"the {name} is over {limit} characters")
    if re.search(r"[\x00-\x1f\x7f]", i.title):  # a title is on gh's command line, which errors show
        raise Refused("the title has control characters")
    # The PR's own block is the only one the next run may read: any other marker, even a broken one,
    # could become a block once text around it changes.
    allowed = _block_of(i.body) if i.kind == "pr" and i.label else ""
    if any(m in text for m in _MARKERS for text in (i.title, i.body.replace(allowed, "", 1), i.comment)):
        raise Refused("the PR text holds a factory marker")
    if i.kind in ("pr", "resumed"):
        _check_limits(i, state, allowed)
    base_sha, branch, build = record["base_sha"], record["branch"], state["target_build"]
    if i.kind == "tag":
        if state.get("also_fix") or i.sha != base_sha:
            raise Refused("a checked tag goes only on the prepared base, and never from a cleanup run")
        tag = checked_tag(build)
        if i.tag != tag:
            raise Refused(f"{i.tag} isn't the prepared target's tag {tag}")
        require_bound(repo, base_sha, base_sha, build)
        return Intent(kind="tag", worktree=str(repo), sha=base_sha, tag=tag, done=f"Pushed tag {tag}"), None
    if i.kind == "hand_over":
        return Intent(kind="hand_over", worktree=str(repo), number=resume["number"], url=resume["url"],
                      lease=resume["head"], prior_body=resume["body"], op=_run_id(record),
                      comment=i.comment, done="Handed over {url}"), None
    if bundle is None:
        raise Refused(f"a {i.kind} write needs the run's bundle")
    sha = _import(repo, bundle, branch)
    sh(["git", "update-ref", BASE_REF, base_sha], cwd=repo)  # unchecked: without it the report drops its texts
    if i.sha != sha:
        raise Refused(f"the bundle's {branch} is {sha[:7]}, not the recorded {i.sha[:7]}")
    since = record["head"] if resume else base_sha  # a resumed run's head contains the PR's and the base merge
    if sh(["git", "merge-base", "--is-ancestor", since, sha], cwd=repo)[0] != 0:
        raise Refused(f"{sha[:7]} doesn't build on the prepared {since[:7]}")
    names = sh_stdout(["git", "diff", "--no-renames", "--name-only", "-z", f"{base_sha}...{sha}"], cwd=repo)
    issues = protected_paths(n for n in names.split("\0") if n)
    if state.get("exception"):
        check_exception_commit(repo, base_sha, sha)
        if not exception_sources(repo, base_sha, sha):
            raise Refused("exception fixes require production code and source-only edits")
        if i.evidence:
            sh(["git", "fetch", "-q", "--no-tags", str(bundle.resolve()), f"+{REVIEW_REF}:{REVIEW_REF}"],
               cwd=repo, check=True)
    else:
        require_bound(repo, base_sha, sha, build)
    if is_ready(i) or state.get("exception"):
        issues += ready_issues(repo, base_sha, sha)  # the prepared base is the merge base
    if issues:
        raise Refused("the commits break the guards: " + "; ".join(sorted(set(issues))))
    common = dict(worktree=str(repo), sha=sha, branch=branch, base=record["base"], title=i.title,
                  review_rounds=i.review_rounds, stop=i.stop, limits=i.limits)
    if i.kind == "pr":
        if i.label and (i.label != pause_mod.LABEL or not i.draft):
            raise Refused(f"label {i.label!r} on a {'draft' if i.draft else 'ready'} PR")
        body = pause_mod.with_block(i.body, _canonical(_block_of(i.body), record, sha) if i.label else None)
        attempts = pause_mod.parse(body).attempts if i.label else i.attempts
        _keep_attempts(attempts, record, pause_mod.parse(body).charged if i.label else None)
        out = Intent(kind="pr", **common, body=body, draft=i.draft, held=i.held, label=i.label, op=_run_id(record),
                     attempts=attempts, label_text=LABEL_TEXT if i.label else "", cleanup=bool(state.get("also_fix")),
                     done="")
        return replace(out, done=f"{status(out)}: {{url}}"), record["branch_sha"]
    if set(i.progress) - {"limits"} != _PROGRESS_KEYS:
        raise Refused("the progress has other fields than a pause block's")
    progress = {**i.progress, **_target(record), "round": _untrusted(i.progress.get("round"))}
    try:  # renders and parses as the PR's block will, with any prior pause
        pause_mod.parse(pause_mod.render(pause_mod.Paused(**progress, role="time", cli="", reason="",
                                                          resets_at=None, paused_at=0, head=sha)))
    except Exception as e:  # anything a malformed field raises is a refusal, not a crash
        raise Refused(f"the progress isn't a valid pause block: {e!r}"[:500]) from e
    _keep_attempts(progress["attempts"], record, progress["charged"])
    block = _canonical(i.block, record, sha) if i.block is not None else None
    out = Intent(kind="resumed", **common, body=i.body, number=resume["number"], url=resume["url"],
                 lease=resume["head"], prior_body=resume["body"], block=block, progress=progress,
                 ready=i.ready, held=i.held, op=_run_id(record),
                 attempts=progress["attempts"], done="")
    return replace(out, done=f"{status(out)}: {{url}}"), None


def is_ready(i: Intent) -> bool:
    return (i.kind == "pr" and not i.draft) or (i.kind == "resumed" and i.ready)


def ready_issues(repo: str | Path, base: str, sha: str) -> list[str]:
    """The review's guards on the commit a ready PR publishes, from the merge base as review diffs: a
    commit made after the review (the maintainer's, at the gate) would otherwise go out unchecked."""
    return guard_checks(sh_stdout(["git", "diff", "--no-ext-diff", "--no-textconv", f"{base}...{sha}"], cwd=repo),
                        added_paths(repo, f"{base}...{sha}"))


def _import(repo: Path, bundle: Path, branch: str) -> str:
    """The commit the run's bundle holds for `branch`, and nothing else from it."""
    if bundle.stat().st_size > MAX_BUNDLE:
        raise Refused(f"{bundle} is over {MAX_BUNDLE >> 20} MB")
    rc, out = sh(["git", "bundle", "verify", "-q", str(bundle.resolve())], cwd=repo)
    if rc != 0:
        raise Refused(f"{bundle} isn't a usable bundle:\n{tail(out, 5)}")
    rc, out = sh(["git", "fetch", "-q", "--no-tags", str(bundle.resolve()), f"+refs/heads/{branch}:{RESULT_REF}"],
                 cwd=repo, timeout=1800)
    if rc != 0 or not (sha := rev(repo, RESULT_REF)):
        raise Refused(f"{bundle} has no commit for {branch}:\n{tail(out, 5)}")
    return sha


def _target(record: dict) -> dict:
    state = record["state"]
    return {"build": state["target_build"], "version": state["target_version"],
            "channel": state.get("channel", "release"), "also_fix": list(state.get("also_fix") or [])}


def _untrusted(round_):
    """The review round a pause block carries, marked as not vouched for: a run checked publishing can't trust
    wrote it, and the next run continues from it without reviewing (pause.restore). That run's PR says so
    (nodes._header_notes). Not dropped: a forged round could only claim what a tampered run can already
    publish itself, and re-reviewing every resumed branch would bring back a second round."""
    return {**round_, "trusted": False} if isinstance(round_, dict) else round_
_MARKERS = ("compat-factory-state", "compat-factory-done", "compat-factory-ready", PROVENANCE)


def _run_id(record: dict) -> str:
    """Prepare's: a run's id chosen by the run could be an earlier write's, whose marker on the PR would
    pass for this write's."""
    op = record["state"].get("run_id", "")
    if not re.fullmatch(r"[0-9a-f]{32}", op):
        raise Refused("the prepared run has no run id")
    return op


def _keep_attempts(attempts, record: dict, charged=None) -> None:
    """A resumed run starts with the attempts prepare restored, launched and charged; fewer would buy the
    next run more."""
    state = record["state"]
    if not (type(attempts) is int and attempts >= state.get("attempts", 0)):
        raise Refused(f"attempts {attempts!r} is below the {state.get('attempts', 0)} the run started with")
    floor = state.get("charged_attempts", state.get("attempts", 0))
    if charged is not None and not (type(charged) is int and charged >= floor):
        raise Refused(f"charged attempts {charged!r} is below the {floor} the run started with")


def _block_of(body: str) -> str:
    m = pause_mod.BLOCK.search(body)
    if not m:
        raise Refused("a first pause's body has no state block")
    return m.group(0).strip()


def _canonical(block: str, record: dict, head: str) -> str:
    """The pause block as prepare's target, the pushed commit and the publisher's clock say (the first
    pause's time: prepare's for a pause continued, now for a first one), with the run's own counts and
    texts."""
    try:
        p = pause_mod.parse(block)
        _keep_attempts(p.attempts, record, p.charged)
        return pause_mod.render(replace(p, **_target(record), round=_untrusted(p.round), head=head, pending_head="",
                                        paused_at=record["state"].get("paused_at") or pause_mod.now()))
    except Refused:
        raise
    except Exception as e:
        raise Refused(f"the pause block is unusable: {e!r}"[:500]) from e
