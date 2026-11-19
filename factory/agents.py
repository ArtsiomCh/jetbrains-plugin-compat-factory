"""The two AI parts: a coding agent that edits the worktree, and an independent reviewer.

Both are off-the-shelf CLI agents (wrapped, not reimplemented), so they run on the CLI's own
login (a subscription) rather than an API key. The reviewer is Codex, a different vendor from the
default coder, plus deterministic guard checks that the coder cannot influence.
"""
from __future__ import annotations

import json
import os
import shlex
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .repo_ops import BLOCKING_KINDS, guard_checks, sh, tail

# ---------------------------------------------------------------- coding agent

AGENT_COMMANDS = {
    "claude": lambda p: ["claude", "-p", p, "--permission-mode", "acceptEdits",
                         "--allowedTools", "Read,Edit,Write,Glob,Grep,Bash(./gradlew:*)",
                         "--max-turns", "40"],
    "codex": lambda p: ["codex", "exec", "--full-auto", p],
}


def agent_command(prompt: str) -> list[str]:
    """FACTORY_AGENT=claude|codex, or FACTORY_AGENT_CMD='my-agent --task {prompt}'."""
    custom = os.environ.get("FACTORY_AGENT_CMD")
    if custom:
        return [prompt if tok == "{prompt}" else tok for tok in shlex.split(custom)]
    return AGENT_COMMANDS[os.environ.get("FACTORY_AGENT", "claude")](prompt)


def run_coding_agent(worktree: str, prompt: str) -> tuple[int, str]:
    return sh(agent_command(prompt), cwd=worktree, timeout=2 * 3600)


def build_fix_prompt(state) -> str:
    problems = state.get("problems", [])
    blocking = [p for p in problems if p["kind"] in BLOCKING_KINDS]
    other = [p for p in problems if p not in blocking]
    review = state.get("review") or {}
    note = (state.get("decision") or {}).get("note")

    parts = [
        f"This IntelliJ Platform plugin must also work on {state.get('target_version')} "
        f"(build {state.get('target_build')}), without dropping support for the builds it "
        "supports today. Make the Gradle build, tests and `verifyPlugin` pass.",
        "Rules:\n"
        "- Do not change pluginSinceBuild, CI files under .github/, or delete/disable tests.\n"
        "- If an API you need only exists in newer builds, keep the old path working "
        "(version check or a small compat shim).\n"
        "- Prefer the replacement the deprecation notice names.\n"
        "- Run ./gradlew buildPlugin test verifyPlugin before finishing.",
    ]
    if blocking:
        parts.append("Blocking problems:\n" + "\n".join(f"- [{p['kind']}] {p['text']}" for p in blocking))
    if other:
        parts.append("Non-blocking (fix if the change is small and safe):\n"
                     + "\n".join(f"- [{p['kind']}] {p['text']}" for p in other[:60]))
    if review.get("concerns"):
        parts.append("Reviewer concerns to address:\n" + "\n".join(f"- {c}" for c in review["concerns"]))
    if note:
        parts.append(f"Note from the maintainer: {note}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------- reviewer

class Review(BaseModel):
    verdict: Literal["approve", "request_changes"]
    concerns: list[str] = Field(default_factory=list)
    summary: str


REVIEW_SYSTEM = """You review a compatibility change to a JetBrains IDE plugin, made by a coding agent.
Request changes if any of these hold:
- the change narrows supported builds, or uses APIs missing in older supported builds without a guard;
- behaviour changes beyond what compatibility needs (unrelated refactors, removed features);
- tests were weakened, or errors are swallowed to make the build pass.
Be concrete: name files and lines in each concern.
The working directory is the plugin checkout with the change applied; read files there when the
diff alone is not enough context."""

MAX_DIFF_CHARS = 60_000

# OpenAI structured outputs reject a schema unless every property is required and extras are
# forbidden, so this is written out instead of taken from Review.model_json_schema().
REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "request_changes"]},
        "concerns": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": ["verdict", "concerns", "summary"],
    "additionalProperties": False,
}


def reviewer_command(model: str, schema: Path, out: Path) -> list[str]:
    # Prompt goes on stdin ("-"): a 60k-char diff exceeds the Windows command-line limit.
    cmd = ["codex", "exec", "--sandbox", "read-only", "--ephemeral",
           "--output-schema", str(schema), "--output-last-message", str(out)]
    return cmd + (["--model", model] if model else []) + ["-"]


def _codex_review(diff: str, state, model: str) -> Review:
    prompt = (f"{REVIEW_SYSTEM}\n\nTarget: {state.get('target_version')} "
              f"({state.get('target_build')})\n\nDiff:\n{diff[:MAX_DIFF_CHARS]}")
    with tempfile.TemporaryDirectory() as tmp:
        schema, out = Path(tmp, "review.schema.json"), Path(tmp, "review.json")
        schema.write_text(json.dumps(REVIEW_SCHEMA), encoding="utf-8")
        sh(reviewer_command(model, schema, out), cwd=state["worktree"], timeout=1800,
           check=True, input=prompt)
        return Review.model_validate_json(out.read_text(encoding="utf-8"))


def review_diff(diff: str, state) -> dict:
    """Guard checks always run. FACTORY_REVIEWER: codex (default) | codex:<model> | none."""
    violations = guard_checks(diff)
    reviewer = os.environ.get("FACTORY_REVIEWER", "codex")

    if reviewer == "none":
        review = Review(verdict="approve", summary="LLM review disabled; guard checks only.")
    else:
        name, _, model = reviewer.partition(":")
        if name != "codex":
            raise ValueError(f"FACTORY_REVIEWER must be codex, codex:<model> or none, not {reviewer!r}")
        review = _codex_review(diff, state, model)

    result = review.model_dump()
    if violations:
        result["verdict"] = "request_changes"
        result["concerns"] = violations + result["concerns"]
    return result


def summarize_agent_output(out: str) -> str:
    return tail(out, 15)
