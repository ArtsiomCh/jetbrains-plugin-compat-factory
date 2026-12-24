"""Structured turns only. The caller owns compact state and all action decisions."""
from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Generic, Iterator, TypeVar
from uuid import UUID

from pydantic import BaseModel

from .. import agents
from ..repo_ops import LAUNCH_FAILED_RC, TIMEOUT_RC, run, untrusted_env

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class Turn(Generic[T]):
    answer: T | None
    error: str
    usage: dict[str, int]
    seconds: float
    recovered: bool
    malformed: bool = False


def _environment(vendor: str) -> dict[str, str]:
    # Only the CLI login and process essentials. In particular, skip arbitrary CI secrets,
    # API keys, runtime injection flags, proxy credentials and alternate Git config.
    keep = {"PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP",
            "TMPDIR", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "GH_CONFIG_DIR",
            "GIT_TERMINAL_PROMPT"}
    keep.update({"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR"} if vendor == "claude" else {"CODEX_HOME"})
    return {k: v for k, v in untrusted_env(keep_ai_login=vendor).items() if k.upper() in keep} | {
        "GIT_CONFIG_PARAMETERS": "'credential.helper'=''"}


def _usage(raw) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    keys = (*agents._CODEX_USAGE, "cache_read_input_tokens", "cache_creation_input_tokens")
    return {k: raw[k] for k in keys if type(raw.get(k)) is int and raw[k] >= 0}


def _failure(message: str, session: str, *, codex_stderr: bool = False) -> str:
    if agents.is_usage_limit(message):
        return agents.USAGE_LIMIT
    if agents._LOGIN_FAILED.search(message) or agents._CODEX_AUTH.search(message):
        return "login failed"
    # Codex 0.166.0 can fail resume before emitting any JSON events.
    if codex_stderr and session and re.fullmatch(
            r"(?:WARNING: [^\r\n]+\r?\n)?Error: thread/resume: thread/resume failed: "
            rf"no rollout found for thread id {session} \(code -32600\)\r?\n?", message):
        return "missing session"
    if session and re.fullmatch(
            rf"(?:error:\s*)?(?:no conversation found with session id:?\s*{session}|"
            rf"no (?:rollout|session|thread) found for (?:thread )?(?:id )?{session}|"
            rf"(?:thread|session) {session} not found)\.?", message.strip(), re.I):
        return "missing session"
    return "provider failed"


def _claude(model, effort, schema, session, cwd, prompt, timeout):
    cmd = agents.claude_reviewer_command(model, effort, schema=schema, tools="")
    if session:
        cmd.extend(["--resume", session])
    rc, out, err = run(cmd, cwd=cwd, input=prompt, timeout=timeout, env=_environment("claude"))
    if rc in (TIMEOUT_RC, LAUNCH_FAILED_RC):
        return "", None, {}, "timeout" if rc == TIMEOUT_RC else "launch failed"
    try:
        result = json.loads(out)
    except ValueError:
        if rc:
            return "", None, {}, _failure(err or out, session)
        raise
    if not isinstance(result, dict) or result.get("type") != "result":
        raise ValueError
    usage = _usage(result.get("usage"))
    if rc or result.get("is_error") or result.get("subtype") != "success":
        return "", None, usage, _failure(agents._claude_error(result) or err, session)
    return result.get("session_id"), result.get("structured_output"), usage, ""


def _codex(model, effort, schema, session, cwd, prompt, timeout):
    # Keep cwd stable for resume, but never read the preceding turn's output.
    with TemporaryDirectory(dir=cwd) as tmp:
        spec, output = Path(tmp) / "schema.json", Path(tmp) / "answer.json"
        spec.write_text(json.dumps(schema), encoding="utf-8")
        cmd = ["codex", "exec", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
               "--sandbox", "read-only", "--json", "--output-schema", str(spec), "-o", str(output),
               "-c", 'web_search="disabled"', *agents._codex_model_flags(model, effort)]
        for feature in ("shell_tool", "unified_exec", "multi_agent", "plugins", "apps", "computer_use", "hooks"):
            cmd.extend(["--disable", feature])
        if session:
            cmd.extend(["resume", session])
        rc, out, err = run([*cmd, "-"], cwd=cwd, input=prompt, timeout=timeout, env=_environment("codex"))
        if rc in (TIMEOUT_RC, LAUNCH_FAILED_RC):
            return "", None, {}, "timeout" if rc == TIMEOUT_RC else "launch failed"
        events = []
        damaged = False
        failures = []
        for line in out.splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                if not rc:
                    raise
                damaged = True
                continue
            events.append(event)
            if event.get("type") in ("turn.failed", "error"):
                message = event.get("message") or event.get("error")
                if isinstance(message, dict):
                    message = message.get("message")
                if message and not isinstance(message, str):
                    if not rc:
                        raise ValueError
                    damaged = True
                    message = ""
                failures.append(message or "")
            if event.get("type") in ("item.started", "item.completed"):
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") not in ("agent_message", "reasoning"):
                    raise ValueError
        if rc and not out:
            return "", None, {}, _failure(err, session, codex_stderr=rc == 1)
        if rc or failures:
            message = "\n".join(failures).strip()
            # Only a lone failure proves the resumed turn never ran. Keep diagnostics on mixed streams.
            if rc == 1 and not damaged and len(events) == len(failures) == 1 and message:
                failure = _failure(message, session)
                if failure == "missing session" and err.strip():
                    return "", None, {}, _failure(err, "")
                return "", None, {}, failure
            return "", None, {}, _failure(message or err, "")
        [thread] = [e.get("thread_id") for e in events if e.get("type") == "thread.started"]
        [done] = [e for e in events if e.get("type") == "turn.completed"]
        if events[-1] is not done:
            raise ValueError
        if output.is_symlink() or not output.is_file():
            raise ValueError
        try:
            answer = json.loads(output.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            # Let Session validate the thread before classifying a malformed answer.
            answer = None
        return thread, answer, _usage(done.get("usage")), ""


class Session(Generic[T]):
    def __init__(self, spec: str, response: type[T], cwd: Path):
        self._vendor, self._model, self._effort = agents.parse_spec(spec)
        self._response = response
        self._cwd = cwd
        self._id = ""
        self.before_recovery = None

    def turn(self, prompt: str, *, compact_state: str, timeout: int) -> Turn[T]:
        """Fresh starts always include the caller's current state. Retry only confirmed loss."""
        start = time.monotonic()
        invoke = _claude if self._vendor == "claude" else _codex
        usage = {}
        recovered = False
        answer = None
        malformed = False
        for attempt in range(2):
            if attempt and self.before_recovery:
                self.before_recovery()
            remaining = timeout - (time.monotonic() - start)
            if remaining <= 0:
                error = "timeout"
                break
            text = prompt if self._id else f"{compact_state}\n\n{prompt}"
            try:
                sid, raw, counts, error = invoke(self._model, self._effort, self._response.model_json_schema(),
                                                 self._id, self._cwd, text, remaining)
                for key, count in counts.items():
                    usage[key] = usage.get(key, 0) + count
                if error == "missing session" and not attempt:
                    self._id = ""
                    recovered = True
                    continue
                if error:
                    break
                if sid is not None and (not isinstance(sid, str) or str(UUID(sid)) != sid):
                    raise ValueError
                if self._id and sid != self._id:
                    error = "session changed"
                    break
                malformed = True
                if not isinstance(raw, dict):
                    raise ValueError
                answer = self._response.model_validate(raw, strict=True)
                malformed = False
                self._id = sid or ""
            except (ValueError, OSError, RecursionError):
                error = "invalid response"
            break
        if error:
            self._id = ""
        return Turn(answer, error, usage, time.monotonic() - start, recovered, malformed)


@contextmanager
def session(spec: str, response: type[T]) -> Iterator[Session[T]]:
    """One isolated working directory and private, in-memory resume ID per conversation."""
    with TemporaryDirectory(prefix="factory-orchestrator-") as cwd:
        yield Session(spec, response, Path(cwd))
