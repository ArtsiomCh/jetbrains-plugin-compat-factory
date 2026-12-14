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
from contextlib import closing
from hashlib import sha256
from itertools import islice
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import budget, publish, quota, transcripts
from .agents import (_codex_failure, _prompt, agent_spec, claude_reviewer_command, is_usage_limit,
                     raise_if_login_failed, reviewer_command)
from .hub import REPORT_FORM
from .repo_ops import LAUNCH_FAILED_RC, TIMEOUT_RC, TRANSCRIPTS_ENV, SetupError, run, untrusted_env

SETTING = "FACTORY_SELF_EVAL"
STATS_FILE = "retro-stats.json"
MAX_URL = 1500
MAX_FINDINGS = 5
MAX_STATS_BYTES = 4096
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

    @field_validator("rule_pointer")
    @classmethod
    def rule_shape(cls, value: str) -> str:
        if len(value) > 150 or not re.fullmatch(r"docs/design\.md#[a-z0-9_-]+|factory/prompts/[a-z0-9_]+\.md", value):
            raise ValueError("expected a factory rule pointer")
        return value


class Finding(PublicFinding):
    evidence_pointer: str
    counterfactual: str

    @field_validator("evidence_pointer")
    @classmethod
    def evidence_shape(cls, value: str) -> str:
        if not re.fullmatch(r"(history|transcript):[1-9][0-9]{0,9}", value):
            raise ValueError("expected a run evidence pointer")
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


Outcome = Literal["already_handled", "already_compatible", "pr_opened", "escalated", "rejected",
                  "nothing_to_fix", "goal_not_met", "agent_unavailable", "out_of_time", "paused", "still_paused",
                  "handed_over", "publish_refused", "setup_error", "failed", "aborted", "in_progress"]
Count = Annotated[int, Field(ge=0, le=9999)]


class ReportStats(_Model):
    factory_sha: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    mode: Literal["compat", "cleanup"]
    outcome: Outcome
    attempts: Count
    review_rounds: Count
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


def report_url(data: dict, tree: Path, expected_sha: str) -> str:
    try:
        stats = ReportStats.model_validate(data)
        pointers, _ = _rules(tree.resolve())
        if stats.factory_sha != expected_sha or any(f.rule_pointer not in pointers for f in stats.findings):
            return REPORT_FORM
    except (OSError, ValueError):
        return REPORT_FORM
    fields = stats.model_dump(exclude={"findings"})
    for n in range(len(stats.findings), -1, -1):
        rows = [" | ".join((f.stage, f.kind, f.rule_pointer, f.confidence)) for f in stats.findings[:n]]
        query = {**fields, **({"findings": "\n".join(rows)} if rows else {})}
        url = f"{REPORT_FORM}&{urlencode(query)}"
        if len(url) <= MAX_URL:
            return url
    return REPORT_FORM


def comment_url(root: Path, tree: Path) -> str:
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
                    return report_url(data, tree, publish.factory_sha(tree))
    except (OSError, ValueError, RecursionError):
        pass
    return REPORT_FORM


_FRICTION_OUTCOMES = {
    "escalated", "goal_not_met", "agent_unavailable", "out_of_time", "paused", "still_paused", "handed_over",
    "publish_refused", "setup_error", "failed", "aborted", "rejected", "in_progress",
}
_REVIEW_LINE = re.compile(r"Review of attempt [0-9]+(?: by [^:\s]+(?::[^:\s]+){0,2})?: "
                          r"(?:approve|request_changes) \(([0-9]+) concerns\)")
_FRICTION_LINE = re.compile(
    r"^(?:Maintainer: (?:revise|retry_review)$|Out of job time |Reviewer fallback: |Publish refused: |"
    r"Review of attempt [0-9]+: not run,|[A-Za-z]+ quota before agent attempt [0-9]+: .*; coder .* instead of |"
    r"Agent attempt [0-9]+: (?:exit -?[1-9][0-9]*,|exit 0, (?:unfinished|no commit message)|not started))"
)


def _review_rounds(history: list[str]) -> list[re.Match]:
    return [match for line in history if (match := _REVIEW_LINE.fullmatch(line.split("\n", 1)[0]))]


def has_friction(state: dict, outcome: str, attempts: int) -> bool:
    # Only this run's evidence: a resume restores the paused run's review and concern_counts, while history
    # (a fresh checkpoint per CI run) holds this run's review rounds.
    history = state.get("history", [])
    return (attempts >= 2 or outcome in _FRICTION_OUTCOMES
            or any(state.get(key) for key in ("out_of_time", "review_unavailable", "agent_unavailable"))
            or any(m[1] != "0" or "request_changes (" in m[0] for m in _review_rounds(history))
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
              if re.fullmatch(r"(attempt|review)-[0-9]{1,4}(?:-[0-9]{1,4})?", path.name)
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


def _evaluate(spec: str, prompt: str, timeout: int) -> Evaluation:
    vendor, model, effort = spec.split(":")
    # Claude's structured outputs reject length and item-count keywords.
    schema = Evaluation.model_json_schema()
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
                    return Evaluation.model_validate_json(result)
            else:
                return Evaluation.model_validate(response.get("structured_output"))
        except (OSError, ValueError):
            pass
        raise RetroError("evaluator returned no valid result")


class RetroError(Exception):
    pass


def _markdown(note: str, outcome: str, result: Evaluation | None, url: str, secrets: list[str]) -> str:
    text = ["## Factory retrospective", "", note, ""]
    if outcome in ("paused", "still_paused", "in_progress", "aborted"):
        text += ["Partial run.", ""]
    for finding in result.findings if result else ():
        text += [f"- **{finding.stage} / {finding.kind}** ({finding.confidence})",
                 f"  `{finding.rule_pointer}` · `{finding.evidence_pointer}`", "",
                 f"<pre>{html.escape(transcripts.redact(finding.counterfactual, secrets))}</pre>", ""]
    text += [f"[Open the public run report]({url})", ""]
    return "\n".join(text)


def _assess(state: dict, outcome: str, attempts: int, value: str, evidence: Path | None,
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
    entries = [(f"history:{i}", transcripts.redact(line, secrets)[:500])
               for i, line in enumerate(history, 1) if i <= 5 or i > len(history) - 40]
    entries += [(f"transcript:{i}", snippet) for i, snippet in enumerate(_excerpts(evidence, secrets), 1)]
    prompt = _prompt("evaluator", "rules", "outcome", "attempts", "evidence", "max_findings").substitute(
        rules=rules[:24_000], outcome=outcome, attempts=attempts, evidence=json.dumps(dict(entries), ensure_ascii=False),
        max_findings=MAX_FINDINGS,
    )
    try:
        result = _evaluate(spec, prompt, timeout)
        cites = dict(entries)
        if any(f.rule_pointer not in pointers or f.evidence_pointer not in cites for f in result.findings):
            raise RetroError("evaluator cited an unknown rule or evidence pointer")
    except RetroError as error:
        return f"Self-evaluation skipped: {error}." + vendor_note, None
    note = "No actionable finding." if result.no_actionable_finding else "Retrospective completed."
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
            stats = ReportStats(factory_sha=publish.factory_sha(tree),
                                mode="cleanup" if state.get("also_fix") else "compat", outcome=outcome,
                                attempts=attempts, review_rounds=len(_review_rounds(state.get("history", []))),
                                findings=[])
        if state:
            value = setting(setting_override if setting_override is not None else
                            state.get("self_eval", os.environ.get(SETTING) or "auto"))
            note, result = _assess(state, outcome, attempts, value, evidence, tree, secrets)
    except (Exception, KeyboardInterrupt):
        note = "Self-evaluation skipped because the run evidence or evaluator setting was invalid."
    if result and stats:
        stats.findings = [PublicFinding.model_validate(f.model_dump(exclude={"evidence_pointer", "counterfactual"}))
                          for f in result.findings]
    public = stats.model_dump() if stats else {}
    url = report_url(public, tree, stats.factory_sha) if stats else REPORT_FORM
    markdown = _markdown(note, outcome, result, url, secrets)
    out.mkdir(parents=True, exist_ok=True)
    evaluation = result.model_dump() if result else None
    if evaluation:
        for finding in evaluation["findings"]:
            finding["counterfactual"] = transcripts.redact(finding["counterfactual"], secrets)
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
        stats_path.write_text(json.dumps(public, separators=(",", ":")), encoding="utf-8")
