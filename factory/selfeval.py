"""Best-effort run retrospective. Only ReportStats crosses into publishing."""
from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from itertools import islice
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode

from . import snapshots
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from . import agents, budget, limits, publish, quota, routes, transcripts
from .agents import (EFFORTS, _codex_failure, _prompt, agent_spec, claude_reviewer_command, is_usage_limit,
                     raise_if_login_failed, reviewer_command)
from .hub import REPO, REPORT_FORM
from .orchestration.decisions import ESCALATION_REASONS, Action
from .repo_ops import LAUNCH_FAILED_RC, TIMEOUT_RC, TRANSCRIPTS_ENV, SetupError, run, untrusted_env

SETTING = "FACTORY_SELF_EVAL"
STATS_FILE, MAX_STATS_BYTES = publish.STATS_FILE, publish.MAX_STATS_BYTES
MAX_URL = 6000
MAX_FINDINGS = 5
MAX_TITLE = 100
# What the prompts ask for in each public text, and where Guard shortens one: models overshoot, and the
# headroom keeps an overshoot whole.
PUBLIC_TEXT_TARGET, MAX_PUBLIC_TEXT = 400, 700
PUBLIC_FIELDS = ("observed", "cause", "proposal")
MAX_EVENTS = 40
# The concerns given to the evaluator: each one, and all together.
MAX_CONCERN, MAX_CONCERNS = 1000, 24_000
MAX_OUTPUT_BYTES = 24_000
TIMEOUT = 300
# What compute still does after this step: upload the out artifact and the transcripts. Pushes and the PR are
# the publish job's, so budget.PUBLISH would skip exactly the budget-stopped runs.
RESERVE = 90
MIN_EVAL = 60
_CODEX = "codex:gpt-6.2-sol:high"
_CLAUDE = "claude:opus:high"
_CODEX_OFF = ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "browser_use", "computer_use", "in_app_browser")
DEFAULT_EVALUATORS = {"claude": _CLAUDE, "codex": _CODEX}


def setting(value: str) -> str:
    if value in ("auto", "off"):
        return value
    try:
        _, model, effort = agents.parse_spec(value)
        if not model or not effort:
            raise ValueError
    except ValueError:
        raise ValueError(f"{SETTING}: expected auto, off or vendor:model:effort (claude or codex)") from None
    return value


def for_roles(value: str, roles: dict[str, str]) -> str:
    selected = agents.role_vendors(roles)
    if setting(value) == "auto" and len(selected) == 1:
        return DEFAULT_EVALUATORS[next(iter(selected))]
    return value


def codex_available() -> bool:
    if (flag := os.environ.get("FACTORY_CODEX_AVAILABLE")) in ("true", "false"):
        return flag == "true"
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return False
    rc, _, _ = run(["codex", "login", "status"], timeout=5, env=untrusted_env(keep_ai_login="codex"))
    return rc == 0


def resolve(value: str) -> str:
    value = setting(value)
    if value == "auto":
        return _CODEX if codex_available() else _CLAUDE
    if value.startswith("codex:") and not codex_available():
        raise ValueError(f"{SETTING}: a Codex evaluator requires a Codex login")
    return value


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PublicFinding(_Model):
    stage: Literal["detect", "prepare", "bump", "verify", "fix", "review", "gate", "publish", "run"]
    kind: Literal["missing_context", "unclear_rule", "wrong_instruction", "routing", "budget", "tooling"]
    rule_pointer: str
    confidence: Literal["low", "medium", "high"]
    # Cleaned by Guard, not validated here: a text is never rejected.
    observed: str = ""
    cause: str = ""
    proposal: str = ""


class Finding(PublicFinding):
    observed: str  # required in the output schema
    cause: str
    proposal: str
    evidence_pointer: str
    counterfactual: str

    @model_validator(mode="before")
    @classmethod
    def invalid_pointers(cls, value):
        if isinstance(value, dict):
            value = {**value, **{key: "" for key in ("rule_pointer", "evidence_pointer")
                                 if not isinstance(value.get(key), str)}}
        return value

    @field_validator("counterfactual")
    @classmethod
    def prose_length(cls, value: str) -> str:
        if len(value) > 1200 or not value.strip():
            raise ValueError("expected a short counterfactual")
        return value


class Evaluation(_Model):
    no_actionable_finding: bool
    findings: list[Finding]

    @model_validator(mode="after")
    def exactly_one_result(self):
        if len(self.findings) > MAX_FINDINGS:
            raise ValueError("too many findings")
        if self.no_actionable_finding == bool(self.findings):
            raise ValueError("choose findings or no_actionable_finding")
        return self


Outcome = Literal["already_handled", "already_compatible", "pr_opened", "held_as_draft", "escalated", "rejected",
                  "nothing_to_fix", "goal_not_met", "agent_unavailable", "out_of_time", "paused", "still_paused",
                  "handed_over", "publish_refused", "setup_error", "failed", "aborted", "in_progress"]
Count = Annotated[int, Field(ge=0, le=9999)]


Lines = Annotated[list[Annotated[int, Field(ge=0, le=99_999_999)]], Field(max_length=2)]  # added, removed; [] unknown
Windows = Annotated[dict[Annotated[str, Field(pattern=r"^(5h|7d|[0-9]{1,6}min)$")], Annotated[int, Field(ge=0, le=999)]],
                    Field(max_length=4)]
_PUBLIC_MODELS = {
    "claude": re.compile(r"(?:opus|sonnet|haiku)|claude-(?:opus|sonnet|haiku)(?:-[0-9]+)+"),
    "codex": re.compile(r"gpt-[0-9]+(?:\.[0-9]+)*(?:-(?:sol|astra|luna|codex|mini))?"),
}


def _public_spec(value):
    if not isinstance(value, str) or value == "guards":
        return value
    cli, _, rest = value.partition(":")
    if cli not in _PUBLIC_MODELS:
        return "custom"
    model, _, effort = rest.partition(":")
    if len(model) <= 64 and effort in EFFORTS[cli] and _PUBLIC_MODELS[cli].fullmatch(model):
        return value
    return cli


Spec = Annotated[str, BeforeValidator(_public_spec)]


class AttemptEvent(_Model):
    event: Literal["attempt"]
    attempt: Count
    coder: Spec
    result: Literal["committed", "no_changes", "unfinished"]
    stopped: Literal["", "usage_limit", "timeout", "turn_limit", "no_message", "job_time", "error"]
    lines: Lines
    branch_lines: Lines
    quota: Windows


class VerifyEvent(_Model):
    event: Literal["verify"]
    attempt: Count
    blocking: Count


class ReviewEvent(_Model):
    """One reviewer of a round; a skipped second reviewer has its own."""
    event: Literal["review"]
    attempt: Count
    reviewer: Spec
    role: Literal["required", "second"] = "required"  # a timeline from before the second reviewer
    verdict: Literal["approve", "request_changes", "skipped"]
    concerns: Count
    quota: Windows


class AnswerEvent(_Model):
    event: Literal["answer"]
    attempt: Count
    fixed: Count
    declined: Count
    unanswered: Count


_DETAILS = {
    "inspect": {"verification", "review"},
    "escalate": ESCALATION_REASONS,
    "consult": {""} | {f"received {n}/{size} valid proposals" for size in (1, 2) for n in range(size + 1)},
    "grill": {""} | {f"accepted {a}, rejected {r}, missing {size - a - r}"
                     for size in (1, 2) for a in range(size + 1) for r in range(size - a + 1)},
    "fallback": {"escalation requested", "limit", "session reused", "invalid decision", "provider failure",
                 "usage limit", "timeout", "unavailable"},
    "advice": {"yes", "no"},
}


class CoordinatorEvent(_Model):
    event: Literal["coordinator"]
    phase: Literal["verify", "review", "fix"]
    route: Literal["review", "fix", "human_gate", "open_pr"]
    action: Action | Literal["fallback", "advice"]
    detail: Annotated[str, Field(max_length=48)]

    @model_validator(mode="after")
    def checked_detail(self):
        if self.detail not in _DETAILS.get(self.action, ("",)):
            raise ValueError("unknown coordinator detail")
        if (self.phase == "fix") != (self.action == "advice") or (self.phase == "fix" and self.route != "fix"):
            raise ValueError("invalid advice handoff")
        return self


Event = Annotated[AttemptEvent | VerifyEvent | ReviewEvent | AnswerEvent | CoordinatorEvent, Field(discriminator="event")]
Stop = publish.Stop
_BUILD = r"[0-9]{1,9}(?:\.[0-9]{1,9}){1,4}"


class ReportStats(_Model):
    factory_sha: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    mode: Literal["compat", "cleanup"]
    outcome: Outcome
    attempts: Count
    review_rounds: Count
    stop: Stop = "unknown"
    target_build: Annotated[str, Field(pattern=rf"^(?:{_BUILD})?$")] = ""
    timeline: Annotated[list[Event], Field(max_length=MAX_EVENTS)] = []
    findings: Annotated[list[PublicFinding], Field(max_length=MAX_FINDINGS)]


def _rules(tree: Path) -> tuple[set[str], str]:
    design = tree / "docs" / "design.md"
    prompts = tree / "factory" / "prompts"
    if design.is_symlink() or design.resolve() != design or prompts.resolve() != prompts:
        raise ValueError("factory rule paths must be inside the factory tree")
    text = design.read_text(encoding="utf-8")
    sections = re.split(r"^#{2,6} (.+)$", text, flags=re.M)
    pointers, excerpts = set(), []
    for heading, content in zip(sections[1::2], sections[2::2]):
        slug = re.sub(r"[^a-z0-9_ -]", "", heading.lower()).replace(" ", "-")
        pointer = f"docs/design.md#{slug}"
        pointers.add(pointer)
        excerpts.append(f"{pointer}\n{content.strip()[:500]}")
    for path in sorted(prompts.glob("*.md")):
        if path.is_file() and not path.is_symlink():
            pointer = path.relative_to(tree).as_posix()
            pointers.add(pointer)
            excerpts.append(f"{pointer}\n{path.read_text(encoding='utf-8')[:300]}")
    return pointers, "\n\n".join(excerpts)


def _stop(state: dict, outcome: str) -> str:
    """Why the run ended, from the fields that routed it there, checked in nodes.escalate's order."""
    ends = {"pr_opened": "finished", "already_handled": "nothing_to_change", "already_compatible": "nothing_to_change",
            "nothing_to_fix": "nothing_to_change", "rejected": "maintainer", "handed_over": "handed_over",
            "publish_refused": "error", "setup_error": "error", "failed": "error", "aborted": "interrupted",
            "in_progress": "interrupted", "held_as_draft": "held_concerns"}
    if outcome in ends:
        return ends[outcome]
    if outcome == "escalated" and any(p.get("kind") == "unverified" for p in state.get("problems") or []):
        return "target_not_verified"
    if state.get("review_unavailable"):
        return "reviewer_limit" if state.get("reviewer_limit") else "reviewer_failed"
    if state.get("agent_unavailable"):
        return "coder_limit"
    if state.get("out_of_time"):
        return "job_time"
    if outcome == "goal_not_met":
        return "no_progress"
    if outcome == "escalated":
        return "attempts_used" if not routes.attempts_left(state) else "unknown"
    return "unknown"


_EVENT = TypeAdapter(Event)


def _raw_timeline(state: dict) -> list[dict]:
    entries = state.get("timeline")
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _priority_indices(events: list) -> list[int]:
    # A late series of retries must not hide the reason Python took over.
    return sorted({e.action: i for i, e in enumerate(events)
                   if e.event == "coordinator" and e.action in ("escalate", "fallback")}.values())


def _timeline(state: dict) -> list:
    """The run's events without their texts or malformed entries."""
    events = []
    for raw in _raw_timeline(state):
        try:
            event = {**raw, "concerns": len(raw["concerns"])} if raw["event"] == "review" else dict(raw)
            if event["event"] == "attempt":
                event.pop("origin", None)  # private attempt evidence
            events.append(_EVENT.validate_python(event))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    if len(events) <= MAX_EVENTS:
        return events
    keep = set(_priority_indices(events))
    for i in reversed(range(len(events))):
        if len(keep) == MAX_EVENTS:
            break
        keep.add(i)
    return [events[i] for i in sorted(keep)]


def _count(n: int, what: str) -> str:
    return f"{n or 'no'} {what}{'' if n == 1 else 's'}"


_STOPPED_TEXT = {"": "didn't finish", "usage_limit": "hit a usage limit", "timeout": "ran out of its time",
                 "turn_limit": "hit the turn limit", "no_message": "left no usable commit message",
                 "job_time": "was cut off at the job's deadline", "error": "failed"}
_STOP_TEXT = {
    "finished": "The run finished and its pull request is ready for the maintainer.",
    "held_concerns": "Before confirmation, the factory held the pull request in draft because a correctness "
                     "or compatibility concern was declined, went unanswered or had an unconfirmed fix.",
    "nothing_to_change": "The run stopped because there was nothing to change.",
    "coder_limit": "The run stopped because the coder was at its usage limit.",
    "reviewer_limit": "The run stopped because the reviewer was at its usage limit.",
    "reviewer_failed": "The run stopped because the reviewer failed.",
    "job_time": "The run stopped because the job ran out of time.",
    "attempts_used": "The run stopped because its attempts were used up.",
    "target_not_verified": "The run stopped because the target build wasn't verified.",
    "no_progress": "The run stopped because the cleanup made no progress.",
    "maintainer": "The maintainer stopped the run.",
    "handed_over": "The run handed its paused pull request over to the maintainer.",
    "error": "The run stopped on an error.",
    "interrupted": "The run was interrupted.",
}


def _sentences(events: list, stop: str) -> list[str]:
    out, attempted = [], set()

    def on(spec: str, windows: dict[str, int]) -> str:
        used = ", ".join(f"{name} {n}%" for name, n in windows.items())
        return f"({spec}{f'; quota used before it: {used}' if used else ''})"

    previous = None
    for e in events:
        boundary = (e.phase, e.route) if e.event == "coordinator" else None
        if e.event == "coordinator":
            if e.action == "advice":
                out.append(f"Advice supplied to fix: {e.detail}.")
            else:
                fact = (f"Python fallback ({e.detail})" if e.action == "fallback"
                        else f"{e.action} {e.detail}".rstrip())
                if previous == boundary:
                    out[-1] = out[-1][:-1] + f", {fact}."
                else:
                    out.append(f"Coordinator after {e.phase} ({e.route}): {fact}.")
        elif e.event == "verify":
            # A resume or the timeline cutoff can leave a check without its attempt.
            when = ""
            if e.attempt == 0:
                when = " before any new attempt"
            elif e.attempt in attempted:
                when = f" after attempt {e.attempt}"
            out.append(f"The check{when} found {_count(e.blocking, 'blocking problem')}.")
        elif e.event == "review":
            who = on(e.reviewer, e.quota)
            if e.verdict == "skipped":
                out.append(f"The second reviewer {who} was skipped in the review of attempt {e.attempt}.")
            else:
                verdict = "approved" if e.verdict == "approve" else "requested changes"
                out.append(f"The {e.role} reviewer {who} of attempt {e.attempt} {verdict} with "
                           f"{_count(e.concerns, 'concern')}.")
        elif e.event == "answer":
            out.append(f"Attempt {e.attempt} answered the review: {e.fixed} fixed, {e.declined} declined, "
                       f"{e.unanswered} unanswered.")
        else:
            attempted.add(e.attempt)
            who = f"Attempt {e.attempt} {on(e.coder, e.quota)}"
            total = " and the whole branch changed +{}/-{}".format(*e.branch_lines) if len(e.branch_lines) == 2 else ""
            if e.result == "committed":
                size = " +{}/-{} lines".format(*e.lines) if len(e.lines) == 2 else ""
                out.append(f"{who} committed{size}{total}.")
            elif e.result == "no_changes":
                out.append(f"{who} changed nothing.")
            else:
                out.append(f"{who} {_STOPPED_TEXT[e.stopped]}, and its edits were discarded.")
        previous = boundary
    return out + ([_STOP_TEXT[stop]] if stop in _STOP_TEXT else [])


REDACTED = "[redacted]"
ELLIPSIS = "\u2026"
# Fixed markers where the factory left public text out, so the reader sees that something is missing.
NO_TEXT = "[no text]"
LEFT_OUT_LINK = "[left out to fit the link]"
LEFT_OUT_FILE = "[left out to fit the stats file]"


def _visible(text: str) -> str:
    """Without control and format characters (bidi overrides, zero-width and tag characters), which could hide
    or reorder what the reader sees, and with spaces and blank lines collapsed."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n\n")
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf"))
    lines = (re.sub(r"[^\S\n]+", " ", line).strip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# Besides the known values: compute's secrets aren't known to the publisher. A long run of token characters
# that starts like a known kind of token or switches between letters and digits as random text does. Git's
# short and full commit ids pass; a known secret is redacted whatever it looks like.
_TOKEN = re.compile(r"[A-Za-z0-9+=_-]{20,}")
_TOKEN_KIND = re.compile(r"(?:gh[pousr]_|github_pat_|glpat-|sk-(?:ant|proj)-|xox[abprs]-|AKIA|ASIA|AIza|eyJ)[A-Za-z0-9]")
_COMMIT = re.compile(r"[0-9a-f]{7,16}|[0-9a-f]{40}|[0-9a-f]{64}")
_FLIP = re.compile(r"(?<=[0-9])[A-Za-z]|(?<=[A-Za-z])[0-9]")


def _likely_secret(token: str) -> bool:
    core = token.strip("+=_-")
    if _COMMIT.fullmatch(core):
        return False
    return bool(_TOKEN_KIND.match(core)) or len(_FLIP.findall(core)) >= max(4, len(core) // 8)


def _split_secret(pieces: list[str]) -> bool:
    """Whether a token glued from adjacent texts' pieces is one secret split across them. False when an end
    piece is unrelated: a whole token of its own that passes (a commit id before the next text's first word),
    or a plain word the rest is a secret without (a text ending in "Reason" before one starting with ghp_).
    A known token kind's prefix too short to be redacted alone makes the rest of the run its continuation.
    Guard.clean tries the shorter runs of texts too."""
    if not _likely_secret("".join(pieces)):
        return False
    prefixed = bool(_TOKEN_KIND.match(pieces[0])) and len(pieces[0]) < 20
    for last, end, rest in ((False, pieces[0], pieces[1:]), (True, pieces[-1], pieces[:-1])):
        if last and prefixed:
            continue
        if len(end) >= 20 and not _likely_secret(end):
            return False
        if not _TOKEN_KIND.match(end) and len(_FLIP.findall(end)) < 2 and _likely_secret("".join(rest)):
            return False
    return True


def _replace(text: str, spans: list[tuple[int, int]]) -> str:
    """REDACTED for each span; overlapping or adjacent spans read as one."""
    parts, at = [], 0
    for start, end in sorted(spans):
        if start > at:
            parts.append(text[at:start])
        if end > at:
            if not parts or parts[-1] != REDACTED:
                parts.append(REDACTED)
            at = end
    return "".join([*parts, text[at:]])


def shorten(text: str, limit: int = MAX_PUBLIC_TEXT) -> str:
    """At most limit characters, ending in an ellipsis when cut: after the last sentence in the second half,
    else at a word, else mid-word."""
    if len(text) <= limit:
        return text
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)", text[:limit - 1])]
    if ends and ends[-1] >= limit // 2:
        return f"{text[:ends[-1]]} {ELLIPSIS}"
    space = max(text.rfind(" ", 0, limit), text.rfind("\n", 0, limit))
    if space >= limit // 2:
        return text[:space].rstrip(" \n,;:-\u2013\u2014") + ELLIPSIS
    return text[:limit - 1] + ELLIPSIS


# What notifies or adds a cross-reference when the form is submitted as an issue: mentions, issue numbers,
# owner/repo#N and @sha, and GitHub URLs of an issue, PR, discussion or commit. Other URLs match as "url" so
# nothing inside them is wrapped. ASCII, as GitHub's names are.
# A mention may follow underscores that open italics (_@name_), not a word's own (me_@example.com). Trailing
# underscores close the italics. pr_eval uses it too.
MENTION = (r"(?<![a-z0-9])(?<![a-z0-9]_)(?<![a-z0-9]__)@[a-z0-9](?:[\w-]*[a-z0-9-])?"
           r"(?:/[\w.-]*[a-z0-9.-])?")
CROSS_REFERENCE = (
    r"(?:[a-z0-9.-][\w.-]*/[\w.-]+(?:#[0-9]+|@[0-9a-f]{7,64})"
    r"|(?<![a-z0-9])(?<![a-z0-9]_)(?<![a-z0-9]__)(?:(?<!&)#|gh-)[0-9]+)(?=_*\b)")
_REFERENCE = re.compile(
    r"(?P<ref>(?:https?://(?:www\.)?|www\.)github\.com/[\w.-]+/[\w.-]+/(?:issues|pull|discussions|commit)/\w+"
    rf"(?:#[\w-]+)?|{MENTION}|{CROSS_REFERENCE})|(?P<url>\b[a-z][a-z0-9+.-]*://[^\s,;()<>`]+)", re.I | re.A)
_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
_FENCE = re.compile(r"(`{3,})[^`]*|(~{3,}).*")
# A line that starts a new markdown block, which no code span crosses: blank, list item, quote, table
# row, thematic break or setext underline.
_BLOCK = re.compile(r"$|(?:[-+*]|[0-9]+[.)])(?: |$)|>|\||(?P<rule>[-*_])(?: *(?P=rule)){2,}$|(?:=+|-+)$")
# A "<" without an escape: it could open raw HTML, which hides text and ignores code spans; generics vanish.
_HTML = re.compile(r"(?<!\\)((?:\\\\)*)<")
# An escaped character, or a backtick run.
_TICKS = re.compile(r"\\.|`+", re.S)


def _neutral_block(text: str) -> str:
    """One markdown block with its references as code spans and its code spans as they are. An unpaired
    backtick run is escaped, so it can't pair with an added one."""
    out, prose, at = [], [], 0

    def flush(before_span: bool) -> None:
        part = _HTML.sub(r"\1\\<", "".join(prose))
        prose.clear()
        done = 0
        for m in _REFERENCE.finditer(part):
            if m["url"]:
                continue
            head = part[done:m.start()]
            # An odd backslash would escape the added backtick; touching backticks would merge into one run.
            if (len(head) - len(head.rstrip("\\"))) % 2:
                head += "\\"
            elif not head and not done and out and out[-1].endswith("`"):
                head = " "
            out.extend((head, f"`{m[0]}`"))
            done = m.end()
        rest = part[done:]
        if before_span and not rest and out and out[-1].endswith("`"):
            rest = " "
        out.append(rest)

    while m := _TICKS.search(text, at):
        prose.append(text[at:m.start()])
        at = m.end()
        if m[0][0] != "`":
            prose.append(m[0])
        elif close := re.compile(rf"(?<!`){m[0]}(?!`)").search(text, at):
            flush(True)
            out.append(text[m.start():close.end()])
            at = close.end()
        else:
            prose.append("\\`" * len(m[0]))
    prose.append(text[at:])
    flush(False)
    return "".join(out)


def neutralize(text: str) -> str:
    """Model prose for the issue form: mentions and cross-references become inline code, so submitting it
    notifies nobody, and "<" is escaped. Code spans, fenced blocks and line breaks stay; a fence left open (a
    shortened text) is closed, so it can't swallow the report after it."""
    out, block, fence = [], [], ""

    def flush() -> None:
        if block:
            out.append(_neutral_block("\n".join(block)))
            block.clear()

    for line in text.split("\n"):
        if fence:
            out.append(line)
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = ""
        elif m := _FENCE.fullmatch(line):
            flush()
            fence = m[1] or m[2]
            out.append(line)
        elif _HEADING.match(line):
            flush()
            out.append(_neutral_block(line))
        else:
            if _BLOCK.match(line):
                flush()
            block.append(line)
    flush()
    return "\n".join([*out, fence] if fence else out)


@dataclass(frozen=True)
class Guard:
    """Cleans the model's public texts (docs/design.md, "Public text"): it replaces or shortens, never drops.
    repos: owner/name repositories that never go public. A bare name stays: it can be an ordinary word, such
    as "factory" in a path."""
    secrets: tuple[str, ...] = ()
    repos: tuple[str, ...] = ()

    def _private(self) -> re.Pattern | None:
        # Any case, and each name's parts joined by -, _, . or nothing (PrivateHub), but not by a space.
        def spelling(name: str) -> str:
            return r"[_.-]?".join(map(re.escape, re.findall(r"[A-Za-z0-9]+", name)))

        pairs = [(spelling(owner), spelling(name)) for owner, _, name in (r.partition("/") for r in self.repos)]
        alternatives = [rf"{owner}\s*/\s*{name}" for owner, name in pairs if owner and name]
        if not alternatives:
            return None
        # ASCII boundaries: GitHub names are ASCII, so a letter such as é or は right after one doesn't hide it.
        return re.compile(rf"(?<![A-Za-z0-9_.-])(?:{'|'.join(sorted(alternatives, key=len, reverse=True))})"
                          r"(?![A-Za-z0-9_-])", re.I)

    def clean(self, texts: list[str]) -> list[str]:
        """Each text visible, redacted and shortened. Each text is scanned alone, then each run of adjacent
        texts glued: a secret or name split across texts matches only there. The run ends at the texts the
        match spans, so an unrelated next text can't hide a name or join a token."""
        texts = [_visible(str(text)) for text in texts]
        private = [p] if (p := self._private()) else []
        known = [re.compile(re.escape(s)) for s in self.secrets if s]
        spans = [[] for _ in texts]

        for i, text in enumerate(texts):
            for pattern in [*known, *private]:
                spans[i] += (m.span() for m in pattern.finditer(text))
            spans[i] += (m.span() for m in _TOKEN.finditer(text) if _likely_secret(m[0]))
        for first in range(len(texts)):
            starts = [0]
            for last in range(first + 1, len(texts)):
                starts.append(starts[-1] + len(texts[last - 1]))
                glued = "".join(texts[first:last + 1])
                for pattern in [*known, *private, _TOKEN]:
                    for m in pattern.finditer(glued):
                        # Only matches from the first text into the last; shorter runs found the others.
                        if m.start() >= starts[1] or m.end() <= starts[-1]:
                            continue
                        pieces = [(max(m.start() - s, 0), min(m.end() - s, len(texts[first + k])))
                                  for k, s in enumerate(starts)]
                        if pattern is _TOKEN and not _split_secret([texts[first + k][a:b] for k, (a, b) in
                                                                    enumerate(pieces)]):
                            continue
                        for k, piece in enumerate(pieces):
                            spans[first + k].append(piece)
        return [shorten(_replace(text, found)) for text, found in zip(texts, spans)]


def public_guard(repo: str = "", hub: str = "", secrets: list[str] | None = None) -> Guard:
    """The Guard for a plugin repository and the private hub, each owner/name (anything else is ignored)."""
    repos = tuple(r for r in (repo, hub) if REPO.fullmatch(r))
    return Guard(tuple(transcripts.secret_values() if secrets is None else secrets), repos)


def _run_guard(state: dict, secrets: list[str]) -> Guard:
    """Keep the original plugin identity even if the worktree is gone or has been retargeted."""
    repo, wt = "", state.get("worktree") or ""
    if wt and Path(wt).is_dir():
        rc, out, _ = run(["git", "remote", "get-url", state.get("remote") or "origin"],
                         cwd=wt, timeout=30, env=untrusted_env())
        if not rc:
            repo = "/".join(re.split(r"[/:\\]", out.strip().rstrip("/").removesuffix(".git"))[-2:])
    hub = os.environ.get("GITHUB_REPOSITORY", "") if os.environ.get("GITHUB_ACTIONS") == "true" else ""
    guard = public_guard(repo, hub, secrets)
    saved = state.get("remote_identity") or ""
    if REPO.fullmatch(saved) and saved not in guard.repos:
        return Guard(guard.secrets, (*guard.repos, saved))
    return guard


def clean_findings(findings: list[PublicFinding], checks: Guard, *leads: str) -> tuple[list[str], list[PublicFinding]]:
    """leads (pr_eval's explanation) and the findings' public fields, cleaned as one report."""
    texts = checks.clean([*leads, *(getattr(f, key) for f in findings for key in PUBLIC_FIELDS)])
    rest = iter(texts[len(leads):])
    return texts[:len(leads)], [f.model_copy(update={key: next(rest) for key in PUBLIC_FIELDS}) for f in findings]


def report_link(data: dict, tree: Path, expected_sha: str, guard: Guard) -> tuple[str, dict]:
    """The prefilled form's URL and the fields it carries; the blank form when the stats aren't valid."""
    try:
        stats = ReportStats.model_validate(data)
        pointers, _ = _rules(tree.resolve())
        if stats.factory_sha != expected_sha or any(f.rule_pointer not in pointers for f in stats.findings):
            return REPORT_FORM, {}
    except (OSError, ValueError):
        return REPORT_FORM, {}
    _, findings = clean_findings(stats.findings, guard)
    stats = stats.model_copy(update={"findings": findings})
    fields = stats.model_dump(include={"factory_sha", "mode", "outcome", "attempts", "review_rounds"})
    if stats.target_build:
        fields["builds"] = f"target {stats.target_build}"
    priority = [stats.timeline[i] for i in _priority_indices(stats.timeline)]
    return fit_link(fields, stats.findings, "\n".join(_sentences(stats.timeline, stats.stop)),
                    priority="\n".join(_sentences(priority, "")))


_STAGE_TEXT = {"detect": "target detection", "prepare": "preparation", "bump": "the version bump",
               "verify": "verification", "fix": "fix attempts", "review": "review", "gate": "the gate",
               "publish": "publishing", "run": "the run"}
_KIND_TEXT = {"missing_context": "Missing context", "unclear_rule": "Unclear rule",
              "wrong_instruction": "Wrong instruction", "routing": "Routing problem", "budget": "Budget problem",
              "tooling": "Tooling problem"}
_OUTCOME_TEXT = {
    "already_handled": "Target already handled", "already_compatible": "Already compatible",
    "pr_opened": "PR opened", "held_as_draft": "PR held as a draft", "escalated": "Escalated to the maintainer",
    "rejected": "Stopped by the maintainer", "nothing_to_fix": "Nothing to fix", "goal_not_met": "Cleanup goal not met",
    "agent_unavailable": "Coder unavailable", "out_of_time": "Out of job time", "paused": "Paused",
    "still_paused": "Still paused", "handed_over": "Handed over to the maintainer",
    "publish_refused": "Publishing refused", "setup_error": "Setup error", "failed": "Run failed",
    "aborted": "Run aborted", "in_progress": "Run interrupted",
    # pr_eval's outcomes
    "pr_merged_unchanged": "PR merged unchanged", "pr_merged_with_changes": "PR merged with maintainer changes",
    "pr_merged_unknown": "PR merged, later changes unknown", "pr_closed_unmerged": "PR closed without merging",
}


def _rule(pointer: str) -> str:
    """A rule pointer's short name: design.md's heading slug or the prompt's file name."""
    if m := re.fullmatch(r"docs/design\.md#([a-z0-9_-]+)", pointer):
        return f"#{m[1][:40]}"
    if m := re.fullmatch(r"factory/prompts/([a-z0-9_-]+\.md)", pointer):
        return m[1]
    return "rule"


def _title(fields: dict, findings: list[PublicFinding]) -> str:
    """From fixed words and checked enums only, never model text: titles show in issue lists and searches."""
    mode = fields.get("mode") if fields.get("mode") in ("compat", "cleanup") else "run"
    prefix = f"[run report] {mode} · "
    if findings:
        f = findings[0]
        prefix += f"{_KIND_TEXT[f.kind]} in {_STAGE_TEXT[f.stage]} "
        rule, room = _rule(f.rule_pointer), MAX_TITLE - len(prefix) - 2
        # Cut the name, never the closing ")".
        if len(rule) > room:
            rule = rule[:room].rstrip("-")
        what = f"({rule})"
    else:
        what = _OUTCOME_TEXT.get(fields.get("outcome"), "Factory run")
    return f"{prefix}{what}"[:MAX_TITLE]


def fit_link(fields: dict, findings: list[PublicFinding], facts: str, lead: str = "", *,
             priority: str = "") -> tuple[str, dict]:
    """The form's URL for cleaned findings and code-written facts. lead: a cleaned text for Observed, for
    when there are no findings. Finding N is one unit across the three boxes and is cut whole; what is cut
    leaves a fixed marker in its place."""
    findings = [f.model_copy(update={key: neutralize(getattr(f, key)) for key in PUBLIC_FIELDS}) for f in findings]
    lead = neutralize(lead)
    query = {"title": _title(fields, findings), **fields}
    rows = [" | ".join((f.stage, f.kind, f.rule_pointer, f.confidence)) for f in findings]
    heads = [f"Finding {i} ({f.stage}, {f.kind.replace('_', ' ')}, {_rule(f.rule_pointer)}): " for i, f in
             enumerate(findings, 1)]
    n = len(findings)
    # What to leave out until it fits: findings' texts from the last down to the first's, then the facts,
    # then the first finding's texts (and lead), then rows from the last, with their markers.
    plans = ([(n, k, True) for k in range(max(n, 1), 0, -1)] + [(n, 1, False), (n, 0, False)]
             + [(r, 0, False) for r in range(n - 1, -1, -1)])
    for n_rows, n_units, with_facts in plans:
        boxes = {"observed": [facts if with_facts else facts and LEFT_OUT_LINK, "" if with_facts else priority,
                              lead if n_units else lead and LEFT_OUT_LINK], "cause": [], "proposal": []}
        # A finding without any text has only its row. The cut ones share one marker line per box, which
        # takes less of the link than a line each.
        texts = [i for i, f in enumerate(findings[:n_rows]) if any(getattr(f, key) for key in PUBLIC_FIELDS)]
        cut = [str(i + 1) for i in texts if i >= n_units]
        for i in texts:
            if i < n_units:
                for key in PUBLIC_FIELDS:
                    text = getattr(findings[i], key) or NO_TEXT
                    # A fence opens only at the start of a line.
                    head = f"{heads[i].rstrip()}\n" if _FENCE.fullmatch(text.split("\n", 1)[0]) else heads[i]
                    boxes[key].append(head + text)
        if cut:
            for key in PUBLIC_FIELDS:
                boxes[key].append(f"Finding{'s' * (len(cut) > 1)} {', '.join(cut)}: {LEFT_OUT_LINK}")
        attempt = dict(query)
        if n_rows:
            more = f"\n{LEFT_OUT_LINK[:-1]}: {_count(n - n_rows, 'more finding')}]" if n_rows < n else ""
            attempt["findings"] = "\n".join(rows[:n_rows]) + more
        attempt |= {key: text for key, texts in boxes.items() if (text := "\n\n".join(filter(None, texts)))}
        url = f"{REPORT_FORM}&{urlencode(attempt)}"
        if len(url) <= MAX_URL:
            return url, attempt
    query = {"title": query["title"]}
    url = f"{REPORT_FORM}&{urlencode(query)}"
    return (url, query) if len(url) <= MAX_URL else (REPORT_FORM, {})


def comment_url(root: Path, tree: Path, repo: str) -> str:
    """root: the run's output, untrusted. repo (the workflow's input) and the hub running the workflow are the
    publisher's own, so the run can't choose what is redacted."""
    try:
        # The artifact layout can have a wrapping directory. Use the stats adjacent to the intent.
        intents = list(islice(root.rglob("publish-intent.json"), 2))
        if len(intents) == 1:
            path = intents[0].with_name(STATS_FILE)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_STATS_BYTES or info.st_nlink != 1:
                return REPORT_FORM
            with path.open("rb") as file:
                data = json.loads(file.read(MAX_STATS_BYTES + 1))
                if file.tell() <= MAX_STATS_BYTES:
                    checks = public_guard(repo, os.environ.get("GITHUB_REPOSITORY", ""))
                    return report_link(data, tree, publish.factory_sha(tree), checks)[0]
    except (OSError, ValueError, RecursionError):
        pass
    return REPORT_FORM


_FRICTION_OUTCOMES = {
    "escalated", "goal_not_met", "agent_unavailable", "out_of_time", "paused", "still_paused", "handed_over",
    "publish_refused", "setup_error", "failed", "aborted", "rejected", "in_progress",
}
# The role is missing from a log written before the second reviewer.
_REVIEW_LINE = re.compile(r"Review of attempt [0-9]+(?: by [^:\s]+(?::[^:\s]+){0,2}(?: \((?:required|second)\))?)?: "
                          r"(?:approve|request_changes) \(([0-9]+) concerns\)")
_ROUND_LINE = re.compile(r"Review round at attempt [0-9]+: ")
_FRICTION_LINE = re.compile(
    r"^(?:Maintainer: (?:revise|retry_review)$|Out of job time |Reviewer fallback: |Publish refused: |"
    r"Review of attempt [0-9]+: not run,|Second reviewer \S+ skipped: it failed|[A-Za-z]+ quota before agent attempt [0-9]+: .*; coder .* instead of |"
    r"Agent attempt [0-9]+: (?:exit -?[1-9][0-9]*,|exit 0, (?:unfinished|no commit message)|not started))"
)


def _reviews_run(history: list[str]) -> list[re.Match]:
    return [match for line in history if (match := _REVIEW_LINE.fullmatch(line.split("\n", 1)[0]))]


def _review_rounds(history: list[str]) -> int:
    # Explicit round lines count as one round each (their immediately following per-reviewer lines belong to
    # them); legacy review lines from before the round format have no preceding round line and count as one.
    rounds, in_round = 0, False
    for line in history:
        first = line.split("\n", 1)[0]
        if _ROUND_LINE.match(first):
            rounds += 1
            in_round = True
        elif _REVIEW_LINE.fullmatch(first):
            if not in_round:
                rounds += 1
        else:
            in_round = False
    return rounds


def has_friction(state: dict, outcome: str, attempts: int) -> bool:
    # Only this run's evidence: a resume restores the paused run's review round, while history (a fresh
    # checkpoint per CI run) holds this run's reviews.
    history = state.get("history", [])
    return (attempts >= 2 or outcome in _FRICTION_OUTCOMES or outcome == "held_as_draft"
            or any(e.event == "coordinator" and e.action == "escalate" for e in _timeline(state))
            or "Coordinator escalation requested. Continuing on the Python route" in history
            or any(state.get(key) for key in ("out_of_time", "review_unavailable", "agent_unavailable"))
            or any(m[1] != "0" or "request_changes (" in m[0] for m in _reviews_run(history))
            or any(_FRICTION_LINE.match(line) for line in history))


def checkpoint(db: str, thread: str) -> dict:
    uri = Path(db).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
        saved = snapshots.read(conn, thread, bounded=True)
    if saved is None:
        raise ValueError("no usable checkpoint")
    return saved["state"]


def local_dir(db: str, thread: str) -> Path:
    return Path(f"{db}.retro") / sha256(thread.encode()).hexdigest()[:16]


def _excerpts(root: Path | None, secrets: list[str]) -> list[str]:
    if root is None or not root.is_dir() or root.is_symlink():
        return []
    groups = [path for path in islice(root.iterdir(), 128)
              if re.fullmatch(r"(attempt|review)-[0-9]{1,4}(?:-(?:required|second))?(?:-[0-9]{1,4})?", path.name)
              and not path.is_symlink() and path.is_dir()]
    excerpts = []
    for group in sorted(groups, key=lambda p: tuple(map(int, re.findall(r"[0-9]+", p.name))), reverse=True)[:8]:
        for path in sorted(islice(group.iterdir(), 32)):
            if path.name != transcripts.REVIEW_EVENTS and not re.fullmatch(r"[a-f0-9-]{36}\.jsonl", path.name):
                continue
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                continue
            with path.open("rb") as file:
                file.seek(max(0, info.st_size - 12_000))
                cut, data = file.tell(), file.read(12_000)
            # A tail that starts mid-line drops the partial line, unless that line is all there is.
            if cut and (newline := data.find(b"\n")) >= 0 and data[newline + 1:].strip():
                data = data[newline + 1:]
            excerpt = data.decode("utf-8", "replace")
            if not excerpt.strip():
                continue
            excerpts.append(f"{group.name}\n{transcripts.redact(excerpt, secrets)[-3200:]}")
            if len(excerpts) == 6:
                return excerpts
    return excerpts


def _evaluate(spec: str, prompt: str, timeout: int, result_type: type[Evaluation] = Evaluation) -> Evaluation:
    vendor, model, effort = spec.split(":")
    # Claude's structured outputs reject length and item-count keywords.
    schema = result_type.model_json_schema()
    env = untrusted_env(keep_ai_login=vendor)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        if vendor == "codex":
            schema_path, output = root / "schema.json", root / "result.json"
            schema_path.write_text(json.dumps(schema), encoding="utf-8")
            # Unlike the reviewer, it needs no shell: the evidence is in the prompt. Flags checked on 0.166.
            cmd = reviewer_command(model, schema_path, output, effort)
            cmd[-1:-1] = ["--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
                          *(arg for feature in _CODEX_OFF for arg in ("--disable", feature))]
        else:
            cmd = claude_reviewer_command(model, effort, schema=schema, tools="", max_turns=3)
            cmd += ["--no-session-persistence"]
        work = root / "work"
        work.mkdir()
        rc, out, err = run(cmd, cwd=work, timeout=timeout, input=prompt, env=env)
        if rc == TIMEOUT_RC:
            raise RetroError("evaluator timed out")
        if rc == LAUNCH_FAILED_RC:
            raise RetroError(f"evaluator could not start ({vendor})")
        response = {}
        if vendor == "claude" and len(out) <= 2 * MAX_OUTPUT_BYTES:
            try:
                value = json.loads(out)
                if isinstance(value, dict):
                    response = value
            except ValueError:
                pass
        if rc or response.get("is_error"):
            try:
                message = (_codex_failure(out[-8000:], rc, err[-8000:]) if vendor == "codex"
                           else str(response.get("result") or out[-8000:] or err[-8000:]))
            except SetupError:
                raise RetroError("evaluator login failed") from None
            if is_usage_limit(message):
                raise RetroError("evaluator hit a usage limit")
            try:
                raise_if_login_failed(message, "evaluator")
            except SetupError:
                raise RetroError("evaluator login failed") from None
            if re.search(r"\b401 Unauthorized\b|\bnot logged in\b", message, re.I):
                raise RetroError("evaluator login failed")
            raise RetroError("evaluator CLI failed")
        try:
            if vendor == "codex":
                with output.open("rb") as file:
                    result = file.read(MAX_OUTPUT_BYTES + 1)
                if len(result) <= MAX_OUTPUT_BYTES:
                    return result_type.model_validate_json(result)
            else:
                return result_type.model_validate(response.get("structured_output"))
        except (OSError, ValueError):
            pass
        raise RetroError("evaluator returned no valid result")


class RetroError(Exception):
    pass


def _markdown(note: str, outcome: str, result: Evaluation | None, url: str, fields: dict, secrets: list[str],
              counts: dict[str, int] | None = None) -> str:
    text = ["## Factory retrospective", "", note, ""]
    if outcome in ("paused", "still_paused", "in_progress", "aborted"):
        text += ["Partial run.", ""]
    if counts:
        text += ["Orchestration limits: " + ", ".join(f"{key}={n}" for key, n in counts.items()), ""]
    for finding in result.findings if result else ():
        text += [f"- **{finding.stage} / {finding.kind}** ({finding.confidence})",
                 f"  `{finding.rule_pointer}` · `{finding.evidence_pointer}`", "",
                 f"<pre>{html.escape(transcripts.redact(finding.counterfactual, secrets))}</pre>", ""]
    if fields:
        # <pre> with < and & escaped: GitHub renders neither markdown nor mentions inside.
        carried = "\n".join(f"{key}:{chr(10) if chr(10) in str(value) else ' '}{value}" for key, value in fields.items())
        text += ["### Public report", "", "Opening the link sends exactly this text to GitHub. Nothing is published until "
                 "you submit the form.", "", f"<pre>{html.escape(carried)}</pre>", ""]
    text += [f"[Open the public run report]({url})", ""]
    return "\n".join(text)


def evidence_text(text: str, secrets: list[str]) -> str:
    return transcripts.redact(text, secrets).strip()


def _attempts(state: dict, secrets: list[str]) -> dict:
    entries = {}
    remaining = MAX_CONCERNS
    for event in reversed(_raw_timeline(state)):
        if event.get("event") != "attempt" or not (origin := event.get("origin")):
            continue
        record = {"attempt": event["attempt"], "result": event["result"], "triggers": origin["triggers"]}
        if event["result"] == "committed":
            message = origin["message"].rpartition("\n\nFactory-Attempt:")[0]
            record.update(commit=origin["commit"], message=evidence_text(message, secrets)[:2000])
        if origin.get("note"):
            record["note"] = evidence_text(origin["note"], secrets)[:MAX_CONCERN]
        if concerns := origin.get("concerns"):
            record.update(reviewed_sha=origin["reviewed_sha"], review_trusted=origin["review_trusted"], review=[])
            limit = min(MAX_CONCERN, 6000 // len(concerns))
            for c in concerns:
                answer = origin.get("answers", {}).get(str(c["n"]))
                row = {"request": evidence_text(agents.concern_line(c), secrets)[:limit]}
                if answer:
                    row.update(status=answer["status"], answer=evidence_text(answer["text"], secrets)[:limit])
                record["review"].append(row)
        size = len(json.dumps(record, ensure_ascii=False))
        if size <= remaining:
            entries[f"attempt:{event['attempt']}"] = record
            remaining -= size
    return entries


def supported(pointer: str, entries: dict) -> bool:
    """A specific origin needs a committed change and corroboration, never just totals or a trailer."""
    if pointer in entries and not pointer.startswith(("attempt:", "factory:", "round:")):
        return True
    level, _, refs = pointer.partition(" ")
    keys = refs.split(",")
    if not 1 <= len(keys) <= 5 or len(set(keys)) != len(keys) or any(k not in entries for k in keys):
        return False
    if level == "unknown":
        return True
    changes = [entries[k] for k in keys if k.startswith(("attempt:", "factory:"))]
    if not any(c.get("result") == "committed" and c.get("message") for c in changes):
        return False
    if ("round:1" in keys) != any(c.get("after_review") for c in changes):
        return False
    if level == "inferred":
        return True
    if level != "demonstrated":
        return False
    if any(k.startswith("factory:") for k in keys):
        return any(k.startswith(("comment:", "commit:")) and isinstance(entries[k], dict)
                   and entries[k].get("author_type") == "User" and entries[k]["text"].strip() for k in keys)
    return any(k.startswith("transcript:") and re.match(rf"attempt-{c['attempt']}(?:-\d+)?\n.", entries[k], re.S)
               for c in changes if c["result"] == "committed" for k in keys)


def _reviews(state: dict, secrets: list[str], attempts: dict | None = None) -> list[dict]:
    """Every reviewer's concerns, with the answers they got. Many share the total evenly, so none is missing."""
    timeline = _raw_timeline(state)
    reviews = [e for e in timeline if e.get("event") == "review" and e.get("concerns")]
    if not reviews and (restored := (state.get("review") or {}).get("concerns")):
        reviews.append({"attempt": "unknown", "role": "restored",
                        "concerns": [agents.concern_line(c) for c in restored if isinstance(c, dict)]})
    # An omitted attempt can still have answered an earlier round. Keep its numbering local.
    groups = []
    answers = state.get("answers") or {}
    for event in timeline:
        origin = event.get("origin") or {}
        if event.get("event") != "attempt" or not origin.get("answers"):
            continue
        if origin["answers"] == answers and origin.get("reviewed_sha") == state.get("reviewed_sha"):
            answers = {}
        if f"attempt:{event['attempt']}" not in (attempts or {}):
            groups.append((event["attempt"], origin, origin["answers"]))
    if answers:
        groups.append(("unknown", {**(state.get("review") or {}), "reviewed_sha": state.get("reviewed_sha")}, answers))
    count = sum(len(e["concerns"]) for e in reviews) + sum(
        len(group) + len(source.get("concerns") or []) for _, source, group in groups)
    limit = min(MAX_CONCERN, MAX_CONCERNS // max(1, count))
    out = [{"attempt": e["attempt"], "reviewer": e.get("role", ""),
            "concerns": [evidence_text(c, secrets)[:limit] for c in e["concerns"]]} for e in reviews]
    for attempt, source, group in groups:
        out.append({"attempt": attempt, "reviewed_sha": source.get("reviewed_sha") or "unknown",
                    "requests": {str(c["n"]): evidence_text(agents.concern_line(c), secrets)[:limit]
                                 for c in source.get("concerns") or [] if isinstance(c, dict) and "n" in c},
                    "answers": {n: f"{a['status']}: {evidence_text(a['text'], secrets)[:limit]}"
                                for n, a in group.items()}})
    return out


def _assess(state: dict, outcome: str, attempts: int, timeline: list[str], value: str, evidence: Path | None,
            tree: Path, secrets: list[str]) -> tuple[str, Evaluation | None]:
    if value == "off":
        return "Self-evaluation is off.", None
    if not has_friction(state, outcome, attempts):
        return "No friction, not evaluated.", None
    if not budget.enough(quota.PROBE_TIMEOUT + MIN_EVAL + RESERVE):
        return "Skipped because the job is near its deadline.", None
    roles = state.get("agent_roles", {})
    spec = resolve(value)
    coder = roles.get("FACTORY_AGENT") or agent_spec()
    same_vendor = spec.partition(":")[0] == coder.partition(":")[0]
    vendor_note = " Same vendor as the coder." if same_vendor else ""
    reading = quota.read(spec, "evaluator")
    # The reviewers' reserve: where a reviewer drops to its fallback, the evaluator, which has none, stops.
    if reading.limited or quota.reviewer_tier(reading)[0] == "fallback":
        return "Skipped because the evaluator is near its quota." + vendor_note, None
    timeout = budget.cap(TIMEOUT, RESERVE)
    if timeout < MIN_EVAL:
        return "Skipped because the job is near its deadline." + vendor_note, None
    pointers, rules = _rules(tree)
    history = state.get("history", [])
    entries = [("timeline:1", timeline)] if timeline else []
    evidence_attempts = _attempts(state, secrets)
    entries += list(evidence_attempts.items())
    entries += [(f"review:{i}", review) for i, review in enumerate(_reviews(state, secrets, evidence_attempts), 1)]
    entries += [(f"history:{i}", transcripts.redact(line, secrets)[:500])
                for i, line in enumerate(history, 1) if i <= 5 or i > len(history) - 40]
    entries += [(f"transcript:{i}", snippet) for i, snippet in enumerate(_excerpts(evidence, secrets), 1)]
    prompt = _prompt("evaluator", "rules", "outcome", "attempts", "evidence", "max_findings",
                     "max_text").substitute(
        rules=rules[:24_000], outcome=outcome, attempts=attempts, evidence=json.dumps(dict(entries), ensure_ascii=False),
        max_findings=MAX_FINDINGS, max_text=PUBLIC_TEXT_TARGET,
    )
    try:
        result = _evaluate(spec, prompt, timeout)
        cites = dict(entries)
        findings = [f for f in result.findings if f.rule_pointer in pointers and supported(f.evidence_pointer, cites)]
        dropped = len(result.findings) - len(findings)
        if dropped:
            if not findings:
                raise RetroError("evaluator cited an unknown rule or evidence pointer")
            result = result.model_copy(update={"findings": findings})
    except RetroError as error:
        return f"Self-evaluation skipped: {error}." + vendor_note, None
    note = "No actionable finding." if result.no_actionable_finding else "Retrospective completed."
    if dropped:
        note += f" Omitted {_count(dropped, 'finding')} with an unknown rule or evidence pointer."
    return note + vendor_note, result


def deliver(load_state, out: Path, *, tree: Path, outcome: str = "", setting_override: str | None = None,
            publish_dir: Path | None = None, evidence: Path | None = None) -> int:
    """Contain every failure, including unreadable checkpoints and output directories."""
    try:
        _deliver(load_state, out, tree.resolve(), outcome, setting_override, publish_dir, evidence)
    except (Exception, KeyboardInterrupt):
        print("Self-evaluation skipped because its result could not be written.")
    return 0


def _deliver(load_state, out: Path, tree: Path, outcome: str, setting_override: str | None,
             publish_dir: Path | None, evidence: Path | None) -> None:
    stats_path = publish_dir / STATS_FILE if publish_dir is not None else None
    note, result, stats = "No run checkpoint was available.", None, None
    counts = None
    checks = Guard()
    secrets = None
    started = time.monotonic()
    try:
        if stats_path is not None:
            stats_path.unlink(missing_ok=True)
        try:
            state = load_state()
        except (OSError, sqlite3.Error, ValueError, KeyError):
            state = {}
        if state.get("verify_only"):
            return
        if "limits" in state:
            try:
                validated = limits.validate(state["limits"])
            except ValueError:
                pass
            else:
                counts = {key: validated[key] for key in limits.CAPS}
        if state or outcome == "failed":
            if not outcome or (outcome == "failed" and state.get("status") in _FRICTION_OUTCOMES - {"in_progress"}):
                outcome = state.get("status") or "in_progress"
                if outcome == publish.PENDING and publish_dir is not None:
                    outcome = publish.status(publish.load(publish_dir / "publish-intent.json"))
                elif outcome == "running":
                    outcome = "in_progress"
            attempts = max(0, state.get("attempts", 0) - state.get("initial_attempts", 0))
            build = state.get("target_build")
            stats = ReportStats(factory_sha=publish.factory_sha(tree),
                                mode="cleanup" if state.get("also_fix") else "compat", outcome=outcome,
                                attempts=attempts, review_rounds=_review_rounds(state.get("history", [])),
                                stop=_stop(state, outcome),
                                target_build=build if isinstance(build, str) and re.fullmatch(_BUILD, build) else "",
                                timeline=_timeline(state), findings=[])
        if state:
            roles = {} if state.get("custom_coder") else state.get("agent_roles", {})
            value = for_roles(setting_override if setting_override is not None else
                              state.get("self_eval", os.environ.get(SETTING) or "auto"), roles)
            # Standalone retro can have a different environment from the checkpoint's CLI flags.
            vendors = agents.role_vendors(roles) if roles else {"claude", "codex"}
            if coordinator := state.get("orchestrator"):
                vendors.add(coordinator.partition(":")[0])
            if value != "off":
                vendors.update(("claude", "codex") if value == "auto" else [value.partition(":")[0]])
            secrets = transcripts.secret_values(vendors=vendors)
            note, result = _assess(state, outcome, attempts, _sentences(stats.timeline, stats.stop), value, evidence, tree,
                                   secrets)
    except (Exception, KeyboardInterrupt):
        note = "Self-evaluation skipped because the run evidence or evaluator setting was invalid."
    if secrets is None:
        secrets = transcripts.secret_values(vendors={"claude", "codex"})
    if result and stats:
        stats.findings = [PublicFinding.model_validate(f.model_dump(exclude={"evidence_pointer", "counterfactual"}))
                          for f in result.findings]
        checks = _run_guard(state, secrets)
        _, stats.findings = clean_findings(stats.findings, checks)
    public = stats.model_dump() if stats else {}
    url, fields = report_link(public, tree, stats.factory_sha, checks) if stats else (REPORT_FORM, {})
    markdown = _markdown(note, outcome, result, url, fields, secrets, counts)
    out.mkdir(parents=True, exist_ok=True)
    evaluation = result.model_dump() if result else None
    if evaluation:
        for finding in evaluation["findings"]:
            for key in ("counterfactual", *PUBLIC_FIELDS):
                finding[key] = transcripts.redact(finding[key], secrets)
    data = {"outcome": stats.outcome if stats else "unknown", "note": note, "evaluation": evaluation,
            "elapsed_seconds": round(time.monotonic() - started)}
    if counts:
        data["limits"] = counts
    (out / "retro.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    (out / "retro.md").write_text(markdown, encoding="utf-8")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(markdown)
        print(note)
    else:
        print(markdown)
    if stats_path is not None and stats and stats_path.parent.is_dir():
        stats_path.write_text(_stats_json(public), encoding="utf-8")


def _stats_json(public: dict) -> str:
    """Replaces findings' texts with a marker, a whole finding at a time from the last, until it fits:
    comment_url rejects a bigger file whole."""
    def dump() -> str:
        return json.dumps(public, separators=(",", ":"), ensure_ascii=False)

    text = dump()
    for finding in reversed(public["findings"]):
        if len(text.encode("utf-8")) <= MAX_STATS_BYTES:
            break
        finding.update(dict.fromkeys(PUBLIC_FIELDS, LEFT_OUT_FILE))
        text = dump()
    return text
