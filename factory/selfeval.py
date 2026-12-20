"""Best-effort run retrospective. Only ReportStats crosses into publishing."""
from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import islice
from pathlib import Path
from threading import Timer
from typing import Annotated, Literal
from urllib.parse import urlencode

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from . import budget, publish, quota, routes, transcripts
from .agents import (_codex_failure, _prompt, agent_spec, claude_reviewer_command, is_usage_limit,
                     raise_if_login_failed, reviewer_command)
from .hub import REPORT_FORM
from .repo_ops import LAUNCH_FAILED_RC, TIMEOUT_RC, TRANSCRIPTS_ENV, SetupError, run, untrusted_env

SETTING = "FACTORY_SELF_EVAL"
STATS_FILE, MAX_STATS_BYTES = publish.STATS_FILE, publish.MAX_STATS_BYTES
MAX_URL = 6000
MAX_FINDINGS = 5
MAX_TITLE = 100
PUBLIC_TEXT_TARGET = 450  # what the prompts ask for in pr_eval's explanation
# Guard's ceiling, well above the target: models overshoot, and a rejected text is lost whole (run 50491003360).
MAX_PUBLIC_TEXT = 800
# A finding's public fields, each checked and dropped on its own: the same headroom for each.
PUBLIC_FIELDS = ("observed", "cause", "proposal")
PUBLIC_FIELD_TARGET, MAX_PUBLIC_FIELD = 300, 500
MAX_EVENTS = 40
# The concerns given to the evaluator: each one, and all together.
MAX_CONCERN, MAX_CONCERNS = 1000, 24_000
MAX_NAMES_DIFF = 50_000_000
MAX_NAMES = 10_000
MAX_OUTPUT_BYTES = 24_000
TIMEOUT = 300
# What compute still does after this step: upload the out artifact and the transcripts. Pushes and the PR are
# the publish job's, so budget.PUBLISH would skip exactly the budget-stopped runs.
RESERVE = 90
MIN_EVAL = 60
_CODEX = "codex:gpt-6.2-sol:high"
_CLAUDE = "claude:opus:high"
_CODEX_OFF = ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "browser_use", "computer_use", "in_app_browser")
_EFFORTS = {"claude": {"low", "medium", "high", "xhigh", "max"},
            "codex": {"minimal", "low", "medium", "high", "xhigh"}}


def setting(value: str) -> str:
    if value in ("auto", "off"):
        return value
    parts = value.split(":")
    if (len(parts) != 3 or parts[0] not in _EFFORTS or parts[2] not in _EFFORTS[parts[0]]
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", parts[1])):
        raise ValueError("expected auto, off or vendor:model:effort (claude or codex)")
    return value


def codex_available() -> bool:
    if (flag := os.environ.get("FACTORY_CODEX_AVAILABLE")) in ("true", "false"):
        return flag == "true"
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return False
    rc, _, _ = run(["codex", "login", "status"], timeout=5, env=untrusted_env(keep_ai_login=True))
    return rc == 0


def resolve(value: str) -> str:
    value = setting(value)
    if value == "auto":
        return _CODEX if codex_available() else _CLAUDE
    if value.startswith("codex:") and not codex_available():
        raise ValueError("a Codex evaluator requires a Codex login")
    return value


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PublicFinding(_Model):
    stage: Literal["detect", "prepare", "bump", "verify", "fix", "review", "gate", "publish", "run"]
    kind: Literal["missing_context", "unclear_rule", "wrong_instruction", "routing", "budget", "tooling"]
    rule_pointer: str
    confidence: Literal["low", "medium", "high"]
    # Checked by Guard (check_finding), not here: a bad text must cost only itself, not the finding.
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
    if len(model) <= 64 and effort in _EFFORTS[cli] and _PUBLIC_MODELS[cli].fullmatch(model):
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


Event = Annotated[AttemptEvent | VerifyEvent | ReviewEvent | AnswerEvent, Field(discriminator="event")]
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


def _timeline(state: dict) -> list:
    """The run's events without their texts or malformed entries."""
    events = []
    for raw in state.get("timeline") or []:
        try:
            event = {**raw, "concerns": len(raw["concerns"])} if raw["event"] == "review" else dict(raw)
            events.append(_EVENT.validate_python(event))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    return events[-MAX_EVENTS:]


def _count(n: int, what: str) -> str:
    return f"{n or 'no'} {what}{'' if n == 1 else 's'}"


_STOPPED_TEXT = {"": "didn't finish", "usage_limit": "hit a usage limit", "timeout": "ran out of its time",
                 "turn_limit": "hit the turn limit", "no_message": "left no usable commit message",
                 "job_time": "was cut off at the job's deadline", "error": "failed"}
_STOP_TEXT = {
    "finished": "The run finished and its pull request is ready for the maintainer.",
    "held_concerns": "The run finished, and its pull request waits as a draft because a correctness or "
                     "compatibility concern was declined or left unanswered.",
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

    for e in events:
        if e.event == "verify":
            when = f"after attempt {e.attempt}" if e.attempt in attempted else "before any new attempt"
            out.append(f"The check {when} found {_count(e.blocking, 'blocking problem')}.")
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
    return out + ([_STOP_TEXT[stop]] if stop in _STOP_TEXT else [])


# File, directory and type names that are ordinary words but don't occur in the factory's own docs.
_COMMON = frozenset("""annotation changelog client color colour config controller converter data dialog editor element
    event example folding font formatter handler helper highlight highlighter html icon image images index info
    inspection item json key language license list listener main manager message messages module node object org
    panel parser popup provider reader reference renderer scanner schema scheme search server src state style syntax
    table task template text theme tool tools tree type types user util utils value version viewer writer xml
    action annotator api assets build common completion component core fixture github gradle groovy icons impl inf
    integration intention java kotlin lib meta notification platform plugin production public resource settings
    shared support test ui unit""".split())
_HUMP = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "sses", "xes", "zzes")):
        return word[:-2]
    if len(word) > 2 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _name_parts(text: str) -> list[str]:
    return [_singular(w.lower()) for w in re.findall(r"[A-Za-z0-9]+", _HUMP.sub(" ", text))]


@dataclass
class Guard:
    """What a public text is checked against. names None: the plugin's names are unknown, so no text passes."""
    names: frozenset[str] | None = None
    terms: frozenset[str] = frozenset()
    secrets: list[str] = field(default_factory=list)
    exact_names: frozenset[str] = frozenset()
    # names is None because the change has too many: unlike a git failure, a retry can't help (pr_eval).
    overflow: bool = False

    def problem(self, text: str, limit: int | None = MAX_PUBLIC_TEXT) -> str:
        """Why the text can't be public, "" when it can. The caller drops it: an edited text could still
        tell what was cut. limit None: texts already checked one by one, now together."""
        if self.names is None:
            return "the plugin's names couldn't be listed"
        if limit is not None and len(text) > limit:
            return f"it is over {limit} characters"
        # ASCII and typographic punctuation: a look-alike letter or an invisible character would hide a name.
        if not re.fullmatch(r"[ -~\u2013\u2014\u2018\u2019\u201c\u201d\u2026]+", text) or not text.strip():
            return "it isn't plain text"
        if transcripts.redact(text, self.secrets) != text:
            return "it may hold a secret"
        if text.count("`") % 2 or any(t not in self.terms for t in _TERM.findall(text)):
            return "it holds code or markup"
        prose = _TERM.sub(" ", text)
        if _SECRET.search(prose):
            return "it may hold a secret"
        if "@" in prose:
            return "it holds an email address or a mention"
        if re.search(r"://|\bwww\.", prose, re.I):
            return "it holds a link"
        if _CODE.search(re.sub(r"(?<=[0-9]) +-> +(?=[+-]?[0-9])", " ", prose)):
            return "it holds code or markup"
        if _DOTTED.search(_DOTTED_PROSE.sub(" ", prose)) or "\\" in prose or any(
                not _SLASH_OK.fullmatch(w.strip(".,;:()\"'")) for w in prose.split() if "/" in w):
            return "it holds a path, a file name or a domain"
        if (any(_singular(word) in self.exact_names for word in re.findall(r"[A-Za-z0-9]+", text))
                or any(name in text for name in self.exact_names if not name.isalnum())):
            return "it names the plugin or something in it"
        parts = _name_parts(text)
        longest = max(map(len, self.names), default=0) + 2
        for start in range(len(parts)):
            name = ""
            for part in islice(parts, start, None):
                name += part
                if len(name) > longest:
                    break
                if name in self.names or _singular(name) in self.names:
                    return "it names the plugin or something in it"
        return ""


# Besides the known values: compute's secrets aren't known to the publisher. A long run of letters and digits.
_SECRET = re.compile(r"(?<![A-Za-z0-9_+=-])(?=[A-Za-z_+=-]*[0-9])[A-Za-z0-9_+=-]{20,}|[A-Za-z0-9]{32,}")
_TERM = re.compile(r"`([^`]*)`")
_CODE = re.compile(r"~~~|[{}<>|]|\w\((?!e?s\))|\]\(|->|=>|==|\*\*|\*\S[^*]*\*|(?<!\w)_\S.*?_(?!\w)|#\w|!\[|&\w+;")
_DOTTED = re.compile(r"[\w.]\.[A-Za-z]|(?<!\w)\.[A-Za-z]")
_DOTTED_PROSE = re.compile(r"(?<![\w.-])(?:e\.g\.|i\.e\.|[0-9]+\.x)(?![\w/-]|\.[\w.-])", re.I)
_SLASH_OK = re.compile(r"CI/CD|I/O|and/or|Claude/Codex|5h/7d|main/master|[+-]?[0-9]+%?/[+-]?[0-9]+%?", re.I)


def _vocabulary(tree: Path) -> tuple[set[str], frozenset[str]]:
    """The factory's words (its docs and prompts are ordinary English about this work) and backticked terms.
    Not history.md or open-items.md, which name plugins."""
    design = (tree / "docs" / "design.md").read_text(encoding="utf-8")
    paths = [tree / "docs" / "architecture.md", tree / "docs" / "operations.md",
             *sorted((tree / "factory" / "prompts").glob("*.md"))]
    text = "\n".join([design, *(p.read_text(encoding="utf-8") for p in paths)])
    words = {w.lower() for w in re.findall(r"(?<!\w)(?:[A-Z]?[a-z]+)(?!\w)", text)}
    return {_singular(w) for w in words | _COMMON}, frozenset(re.findall(r"`([^`\n]+)`", design))


_IDENTIFIER = r"(?:`[^`\r\n]+`|[\w$]+)"
_DECLARATION = re.compile(
    r'//[^\r\n]*|/\*[\s\S]*?(?:\*/|\Z)|"""[\s\S]*?(?:"""|\Z)|'
    r'"(?:[^"\\\r\n]|\\[^\r\n])*(?:"|\\?(?=[\r\n]|\Z))|'
    r"'(?:[^'\\\r\n]|\\[^\r\n])*(?:'|\\?(?=[\r\n]|\Z))|`[^`\r\n]*(?:`|(?=[\r\n]|\Z))|"
    rf"(?:^|(?<=[{{;}}]))[ \t]*(?:package[ \t]+(?P<package>{_IDENTIFIER}(?:\.{_IDENTIFIER})*)|"
    rf"(?:(?:@[\w.]+(?:\([^()\r\n]*\))?|abstract|actual|annotation|companion|data|expect|final|fun|inline|inner|internal|"
    rf"non-sealed|open|private|protected|public|sealed|static|strictfp|value)[ \t]+)*"
    rf"(?:enum[ \t]+(?:class|struct)[ \t]+|(?:class|interface|enum|record|object|typealias|trait|struct)[ \t]+)"
    rf"(?P<type>{_IDENTIFIER}))", re.M,
)


class _TooManyNames(ValueError):
    pass


def _git_output(checkout: Path,args: list[str], limit: int, timeout: float, env: dict[str, str]) -> bytes:
    if timeout <= 0:
        raise ValueError("the changed files can't be read in time")
    with subprocess.Popen(["git", *args], cwd=checkout, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        timer = Timer(timeout, process.kill)
        timer.start()
        try:
            output = process.stdout.read(limit + 1)
            if len(output) > limit:
                process.kill()
                raise ValueError("too much Git output to list the names")
            if process.wait():
                raise ValueError("the changed files can't be read")
            return output
        finally:
            if process.poll() is None:
                process.kill()
            timer.cancel()


def _changed_names(checkout: Path, base: str, head: str) -> set[str]:
    """File base names, directories, package segments and declared types of the files changed since the merge
    base, before and after the change."""
    remaining = MAX_NAMES_DIFF
    deadline = time.monotonic() + 120
    env = {**untrusted_env(), "GIT_NO_LAZY_FETCH": "1"}
    names = set()

    def git(*args: str, errors: str = "strict") -> str:
        nonlocal remaining
        output = _git_output(checkout, list(args), remaining, deadline - time.monotonic(), env)
        remaining -= len(output)
        return output.decode("utf-8", errors=errors)

    def add(name: str) -> None:
        names.add(name)
        if len(names) > MAX_NAMES or len(name) > 4096:
            raise _TooManyNames("too many or too long names to list")

    merge_base = git("merge-base", "--", base, head).strip()
    paths = git("diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--name-status", "-z", merge_base, head, "--")
    end = 0
    for match in re.finditer(r"([AMDT])\0([^\0]+)\0", paths):
        if match.start() != end:
            raise ValueError("unexpected changed path record")
        end = match.end()
        status, path = match.groups()
        *dirs, file = path.split("/")
        parts = file.split(".")
        for name in (*dirs, *(parts[:-1] if len(parts) > 1 else parts)):
            add(name)
        # Diff hunks omit unchanged regions and can be absent altogether for a mode change.
        versions = {"A": (head,), "D": (merge_base,)}.get(status, (merge_base, head))
        for revision in versions:
            blob = git("cat-file", "blob", f"{revision}:{path}", errors="surrogateescape")
            for match in _DECLARATION.finditer(blob):
                if package := match["package"]:
                    for segment in re.finditer(_IDENTIFIER, package):
                        add(segment[0].strip("`"))
                elif name := match["type"]:
                    add(name.strip("`"))
    if end != len(paths):
        raise ValueError("unexpected changed path record")
    return names


def _guard(tree: Path, repo: str, checkout: Path | None, base: str, head: str, secrets: list[str]) -> Guard:
    try:
        words, terms = _vocabulary(tree)
        if checkout is None or len(own := [part for part in repo.split("/") if part]) != 2:
            return Guard()
        names = {"".join(_name_parts(n)) for n in own}
        exact = set()
        for name in _changed_names(checkout, base, head):
            parts = _name_parts(name)
            unusual = set(parts) - words
            if unusual:
                names.add("".join(parts))
                names.update(unusual)
            elif _HUMP.search(name):
                exact.update(_singular(word) for word in re.findall(r"[A-Za-z0-9]+", name) if _HUMP.search(word))
            elif name and not parts and len(name) <= MAX_PUBLIC_TEXT:
                exact.add(name)
            if len(names) + len(exact) > MAX_NAMES:
                return Guard(overflow=True)
    except _TooManyNames:
        return Guard(overflow=True)
    except (OSError, ValueError):
        return Guard()
    return Guard(frozenset(names), terms, secrets, frozenset(exact))


def _run_guard(state: dict, tree: Path, secrets: list[str]) -> Guard:
    wt = Path(state.get("worktree") or "")
    if not state.get("worktree") or not wt.is_dir():
        return Guard()
    url = _git_output(wt, ["remote", "get-url", "origin"], 4096, 30, untrusted_env()).decode("utf-8")
    repo = "/".join(re.split(r"[/:\\]", url.strip().rstrip("/").removesuffix(".git"))[-2:])
    return _guard(tree, repo, wt, f"origin/{state.get('base_branch', 'main')}", "HEAD", secrets)


def check_finding(finding: PublicFinding, guard: Guard) -> tuple[PublicFinding, dict[str, str]]:
    """The finding without the public fields the guard rejects, and why, by field. Each field costs only
    itself; those that pass are then checked together, since a name or secret split across fields passes
    each alone, and all of them go when that fails."""
    reasons = {key: guard.problem(text, MAX_PUBLIC_FIELD) for key in PUBLIC_FIELDS if (text := getattr(finding, key))}
    kept = [key for key, why in reasons.items() if not why]
    if len(kept) > 1:
        texts = [getattr(finding, key) for key in kept]
        why, glued = guard.problem(" ".join(texts), None), "".join(texts)
        # A secret split inside a word. Secrets only: glued sentences ("done.Next") read as domains to Guard.
        if not why and (transcripts.redact(glued, guard.secrets) != glued or _SECRET.search(glued)):
            why = "it may hold a secret"
        if why:
            reasons |= {key: f"together with the other fields, {why}" for key in kept}
    reasons = {key: why for key, why in reasons.items() if why}
    return finding.model_copy(update=dict.fromkeys(reasons, "")), reasons


def _checked(stats: ReportStats, guard: Guard) -> tuple[ReportStats, list[dict[str, str]]]:
    """Without the texts the guard rejects, and why, by finding and field."""
    checked = [check_finding(f, guard) for f in stats.findings]
    return stats.model_copy(update={"findings": [f for f, _ in checked]}), [why for _, why in checked]


def report_link(data: dict, tree: Path, expected_sha: str, guard: Guard) -> tuple[str, dict]:
    """The prefilled form's URL and the fields it carries; the blank form when the stats aren't valid."""
    try:
        stats = ReportStats.model_validate(data)
        pointers, _ = _rules(tree.resolve())
        if stats.factory_sha != expected_sha or any(f.rule_pointer not in pointers for f in stats.findings):
            return REPORT_FORM, {}
    except (OSError, ValueError):
        return REPORT_FORM, {}
    stats, _ = _checked(stats, guard)
    fields = stats.model_dump(include={"factory_sha", "mode", "outcome", "attempts", "review_rounds"})
    if stats.target_build:
        fields["builds"] = f"target {stats.target_build}"
    return fit_link(fields, stats.findings, "\n".join(_sentences(stats.timeline, stats.stop)))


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


def fit_link(fields: dict, findings: list[PublicFinding], facts: str, lead: str = "") -> tuple[str, dict]:
    """The form's URL for checked findings and code-written facts. lead: a checked text for Observed, for
    when there are no findings. Finding N is one unit across the three boxes and is cut whole."""
    query = {"title": _title(fields, findings), **fields}
    rows = [" | ".join((f.stage, f.kind, f.rule_pointer, f.confidence)) for f in findings]
    units = [{key: f"Finding {i} ({f.stage}, {f.kind.replace('_', ' ')}, {_rule(f.rule_pointer)}): {text}"
              for key in PUBLIC_FIELDS if (text := getattr(f, key))} for i, f in enumerate(findings, 1)]
    n = len(findings)
    # What to leave out until it fits: findings' texts from the last down to the first's, then the facts,
    # then the first finding's texts (and lead), then rows from the last.
    plans = ([(n, k, True) for k in range(max(n, 1), 0, -1)] + [(n, 1, False), (n, 0, False)]
             + [(r, 0, False) for r in range(n - 1, -1, -1)])
    for n_rows, n_units, with_facts in plans:
        boxes = {"observed": [facts if with_facts else "", lead if n_units else ""], "cause": [], "proposal": []}
        for unit in units[:n_units]:
            for key, text in unit.items():
                boxes[key].append(text)
        attempt = dict(query)
        if n_rows:
            attempt["findings"] = "\n".join(rows[:n_rows])
        attempt |= {key: text for key, texts in boxes.items() if (text := "\n\n".join(filter(None, texts)))}
        url = f"{REPORT_FORM}&{urlencode(attempt)}"
        if len(url) <= MAX_URL:
            return url, attempt
    query = {"title": query["title"]}
    url = f"{REPORT_FORM}&{urlencode(query)}"
    return (url, query) if len(url) <= MAX_URL else (REPORT_FORM, {})


def comment_url(root: Path, tree: Path, repo: str, checkout: Path | None) -> str:
    """root: the run's output, untrusted. repo and checkout (publish.checked's, with the pushed commit) are
    the publisher's own, so the texts are checked against names the run can't choose."""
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
                    guard = _guard(tree, repo, checkout, publish.BASE_REF, publish.RESULT_REF,
                                   transcripts.secret_values())
                    return report_link(data, tree, publish.factory_sha(tree), guard)[0]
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
            or any(state.get(key) for key in ("out_of_time", "review_unavailable", "agent_unavailable"))
            or any(m[1] != "0" or "request_changes (" in m[0] for m in _reviews_run(history))
            or any(_FRICTION_LINE.match(line) for line in history))


def checkpoint(db: str, thread: str) -> dict:
    uri = Path(db).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
        row = conn.execute(
            "SELECT type, CASE WHEN length(checkpoint) <= 8388608 THEN checkpoint END "
            "FROM checkpoints WHERE thread_id = ? AND checkpoint_ns = '' ORDER BY checkpoint_id DESC LIMIT 1",
            (thread,),
        ).fetchone()
    if row is None or row[1] is None or row[0] not in ("msgpack", "json"):
        raise ValueError("no usable checkpoint")
    serializer = JsonPlusSerializer(allowed_msgpack_modules=None)
    return serializer.loads_typed(row)["channel_values"]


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
    env = untrusted_env(keep_ai_login=True)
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
            raise RetroError("evaluator could not start")
        response = {}
        if vendor == "claude" and len(out) <= 2 * MAX_OUTPUT_BYTES:
            try:
                value = json.loads(out)
                if isinstance(value, dict):
                    response = value
            except ValueError:
                pass
        if rc or response.get("is_error"):
            message = (_codex_failure(out[-8000:], err[-8000:]) if vendor == "codex"
                       else str(response.get("result") or out[-8000:] or err[-8000:]))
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


def _markdown(note: str, outcome: str, result: Evaluation | None, reasons: list[dict[str, str]], url: str,
              fields: dict, secrets: list[str]) -> str:
    text = ["## Factory retrospective", "", note, ""]
    if outcome in ("paused", "still_paused", "in_progress", "aborted"):
        text += ["Partial run.", ""]
    for i, finding in enumerate(result.findings if result else ()):
        text += [f"- **{finding.stage} / {finding.kind}** ({finding.confidence})",
                 f"  `{finding.rule_pointer}` · `{finding.evidence_pointer}`", "",
                 f"<pre>{html.escape(transcripts.redact(finding.counterfactual, secrets))}</pre>", ""]
        for key, why in (reasons[i] if reasons[i:] else {}).items():
            text += [f"Its public {key} text was left out: {why}.", ""]
    if fields:
        # <pre> with < and & escaped: GitHub renders neither markdown nor mentions inside.
        carried = "\n".join(f"{key}:{chr(10) if chr(10) in str(value) else ' '}{value}" for key, value in fields.items())
        text += ["### Public report", "", "Opening the link sends exactly this text to GitHub. Nothing is published until "
                 "you submit the form.", "", f"<pre>{html.escape(carried)}</pre>", ""]
    text += [f"[Open the public run report]({url})", ""]
    return "\n".join(text)


def _reviews(state: dict, secrets: list[str]) -> list[dict]:
    """Every reviewer's concerns, with the answers they got. Many share the total evenly, so none is missing."""
    reviews = [e for e in state.get("timeline") or [] if e.get("event") == "review" and e.get("concerns")]
    answers = state.get("answers") or {}
    limit = min(MAX_CONCERN, MAX_CONCERNS // max(1, sum(len(e["concerns"]) for e in reviews) + len(answers)))
    out = [{"attempt": e["attempt"], "reviewer": e.get("role", ""),
            "concerns": [transcripts.redact(c, secrets)[:limit] for c in e["concerns"]]} for e in reviews]
    if answers:
        out.append({"answers": {n: f"{a['status']}: {transcripts.redact(a['text'], secrets)[:limit]}"
                                for n, a in answers.items()}})
    return out


def _assess(state: dict, outcome: str, attempts: int, timeline: list[str], value: str, evidence: Path | None,
            tree: Path, secrets: list[str]) -> tuple[str, Evaluation | None]:
    if value == "off":
        return "Self-evaluation is off.", None
    if not has_friction(state, outcome, attempts):
        return "No friction, not evaluated.", None
    if not budget.enough(quota.PROBE_TIMEOUT + MIN_EVAL + RESERVE):
        return "Skipped because the job is near its deadline.", None
    spec = resolve(value)
    same_vendor = spec.partition(":")[0] == agent_spec().partition(":")[0]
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
    entries += [(f"review:{i}", review) for i, review in enumerate(_reviews(state, secrets), 1)]
    entries += [(f"history:{i}", transcripts.redact(line, secrets)[:500])
                for i, line in enumerate(history, 1) if i <= 5 or i > len(history) - 40]
    entries += [(f"transcript:{i}", snippet) for i, snippet in enumerate(_excerpts(evidence, secrets), 1)]
    prompt = _prompt("evaluator", "rules", "outcome", "attempts", "evidence", "max_findings",
                     "max_field").substitute(
        rules=rules[:24_000], outcome=outcome, attempts=attempts, evidence=json.dumps(dict(entries), ensure_ascii=False),
        max_findings=MAX_FINDINGS, max_field=PUBLIC_FIELD_TARGET,
    )
    try:
        result = _evaluate(spec, prompt, timeout)
        cites = dict(entries)
        findings = [f for f in result.findings if f.rule_pointer in pointers and f.evidence_pointer in cites]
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
    reasons, guard = [], Guard()
    secrets = transcripts.secret_values()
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
            value = setting(setting_override if setting_override is not None else
                            state.get("self_eval", os.environ.get(SETTING) or "auto"))
            note, result = _assess(state, outcome, attempts, _sentences(stats.timeline, stats.stop), value, evidence, tree,
                                   secrets)
    except (Exception, KeyboardInterrupt):
        note = "Self-evaluation skipped because the run evidence or evaluator setting was invalid."
    if result and stats:
        stats.findings = [PublicFinding.model_validate(f.model_dump(exclude={"evidence_pointer", "counterfactual"}))
                          for f in result.findings]
        try:
            guard = _run_guard(state, tree, secrets)
        except Exception:  # noqa: BLE001
            pass  # the empty guard passes no text
        stats, reasons = _checked(stats, guard)
    public = stats.model_dump() if stats else {}
    url, fields = report_link(public, tree, stats.factory_sha, guard) if stats else (REPORT_FORM, {})
    markdown = _markdown(note, outcome, result, reasons, url, fields, secrets)
    out.mkdir(parents=True, exist_ok=True)
    evaluation = result.model_dump() if result else None
    if evaluation:
        for finding in evaluation["findings"]:
            for key in ("counterfactual", *PUBLIC_FIELDS):
                finding[key] = transcripts.redact(finding[key], secrets)
    data = {"outcome": stats.outcome if stats else "unknown", "note": note, "evaluation": evaluation,
            "elapsed_seconds": round(time.monotonic() - started)}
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
    """Blanks findings' texts, a whole finding at a time from the last, until it fits: comment_url rejects a
    bigger file whole."""
    def dump() -> str:
        return json.dumps(public, separators=(",", ":"), ensure_ascii=False)

    text = dump()
    for finding in reversed(public["findings"]):
        if len(text.encode("utf-8")) <= MAX_STATS_BYTES:
            break
        finding.update(dict.fromkeys(PUBLIC_FIELDS, ""))
        text = dump()
    return text
