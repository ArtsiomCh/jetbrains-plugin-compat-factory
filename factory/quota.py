"""Subscription quota readings for the coder and the reviewers, and the model switch they drive: the
coder uses FACTORY_AGENT_FALLBACK at FACTORY_QUOTA_THRESHOLD percent of any window; the required reviewer
its fallback near a limit (reviewer_tier); the second reviewer is skipped over SECOND_MAX (second_room).
At the limit no call is made at all (the caller treats the AI as unavailable). A reading that fails is unknown and changes nothing. Neither probe spends a coding turn's
worth of quota."""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass

from .repo_ops import run, untrusted_env

# The coder's switch (the reviewer has reviewer_tier). A CI run (2026-11-29): one Opus attempt took ~20
# points of Claude's 5-hour window (56 -> 75), so at 90 the switch came too late.
DEFAULT_THRESHOLD = 75
PROBE_TIMEOUT = 120


@dataclass
class _Window:
    used: float
    resets_at: float | None
    at_limit: bool


@dataclass
class Quota:
    used: float | None = None  # highest window's use in percent; None: unknown
    limited: bool = False      # a window is at its limit: a call would fail
    text: str = "unknown"      # for the run log, e.g. "5h 92%, 7d 40%"
    resets_at: float | None = None  # epoch seconds when every window at its limit has reset
    windows: tuple[tuple[str, _Window], ...] = ()


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def percentages(reading: Quota) -> dict[str, int]:
    # The comparison drops a NaN, which round() raises on.
    return {name: round(min(w.used, 999)) for name, w in reading.windows if w.used >= 0}


def threshold() -> float:
    return _env_float("FACTORY_QUOTA_THRESHOLD", DEFAULT_THRESHOLD)


def utc(epoch: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(epoch)) if epoch else "an unknown time"


def _epoch(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def _quota(windows: dict[str, _Window], limited: bool) -> Quota:
    if not windows and not limited:
        return Quota()
    # The latest reset among the windows at their limit: a call fails until all of them reset. With
    # none marked (an account-wide flag), the latest of all.
    blocking = [w for w in windows.values() if w.at_limit] or list(windows.values())
    resets = max((w.resets_at for w in blocking if w.resets_at), default=None) if limited else None
    text = ", ".join(f"{name} {w.used:.0f}%" for name, w in windows.items()) or "no windows reported"
    if limited:
        text += f", at the limit until {utc(resets)}"
    return Quota(max((w.used for w in windows.values()), default=None), limited, text, resets, tuple(windows.items()))


_CLAUDE_WINDOWS = {"five_hour": "5h", "seven_day": "7d"}


def parse_claude_probe(out: str) -> Quota:
    """The last rate_limit_event of `claude -p --output-format stream-json --verbose` (2.1.332):
    rate_limit_info.unifiedWindows.<five_hour|seven_day>.utilization (0..1) and status
    (allowed | allowed_warning | rejected)."""
    info = None
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info")
    if not isinstance(info, dict):
        return Quota()
    windows, limited = {}, info.get("status") == "rejected"
    unified = info.get("unifiedWindows")
    for key, name in _CLAUDE_WINDOWS.items():
        w = unified.get(key) if isinstance(unified, dict) else None
        if isinstance(w, dict) and isinstance(w.get("utilization"), (int, float)):
            at_limit = w.get("status") == "rejected"
            windows[name] = _Window(w["utilization"] * 100, _epoch(w.get("resetsAt")), at_limit)
            limited |= at_limit
    return _quota(windows, limited)


def claude_quota() -> Quota:
    """A one-turn Haiku call (about $0.004, 2026-11-29) only for its rate_limit_event: claude has no
    command that reads the quota. Run outside the worktree, with no tools or customizations."""
    cmd = ["claude", "-p", "--model", "haiku", "--max-turns", "1", "--safe-mode", "--tools", "",
           "--no-session-persistence", "--output-format", "stream-json", "--verbose"]
    # ignore_cleanup_errors: on Windows a claude still exiting can hold the directory.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        _, out, _ = run(cmd, cwd=cwd, timeout=PROBE_TIMEOUT, input="Reply with OK.",
                        env=untrusted_env(keep_ai_login="claude"))
    return parse_claude_probe(out)


_CODEX_WINDOWS = {"primary": "5h", "secondary": "7d"}


def parse_codex_limits(result: dict) -> Quota:
    """app-server's account/rateLimits/read result (codex-cli 0.166): rateLimits.primary/secondary
    .usedPercent (0..100); rateLimitReachedType or ordinaryUsageAllowed false at the limit."""
    # The Codex bucket when the server lists several: the general one may allow what Codex's doesn't.
    by_id = result.get("rateLimitsByLimitId") if isinstance(result, dict) else None
    limits = ((by_id.get("codex") if isinstance(by_id, dict) else None)
              or (result.get("rateLimits") if isinstance(result, dict) else None))
    if not isinstance(limits, dict):
        return Quota()
    windows = {}
    for key, fallback in _CODEX_WINDOWS.items():
        w = limits.get(key)
        if isinstance(w, dict) and isinstance(w.get("usedPercent"), (int, float)):
            mins = w.get("windowDurationMins")
            name = fallback if not isinstance(mins, int) else "5h" if mins == 300 else "7d" if mins == 10080 \
                else f"{mins}min"
            windows[name] = _Window(float(w["usedPercent"]), _epoch(w.get("resetsAt")), w["usedPercent"] >= 100)
    limited = (bool(limits.get("rateLimitReachedType")) or result.get("ordinaryUsageAllowed") is False
               or any(w.at_limit for w in windows.values()))
    return _quota(windows, limited)


def codex_quota(cmd: tuple[str, ...] = ("codex", "app-server")) -> Quota:
    """JSON-RPC over stdio, no model turn. `codex exec --json` reports no limits (0.166), and the
    reviewer's --ephemeral leaves no session file to read them from."""
    requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"clientInfo": {"name": "compat-factory", "version": "0"}}},
                {"jsonrpc": "2.0", "method": "initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"}]
    try:
        # which: Windows CreateProcess finds only .exe on PATH, and codex is an npm .cmd shim.
        proc = subprocess.Popen([shutil.which(cmd[0]) or cmd[0], *cmd[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                env=untrusted_env(keep_ai_login="codex"))
    except OSError:
        return Quota()
    lines: queue.Queue[str | None] = queue.Queue()

    def read():
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    try:
        # stdin stays open: at EOF the server may exit before it answers.
        proc.stdin.write("".join(json.dumps(r) + "\n" for r in requests))
        proc.stdin.flush()
        deadline = time.monotonic() + PROBE_TIMEOUT
        while (left := deadline - time.monotonic()) > 0:
            line = lines.get(timeout=left)
            if line is None:
                break
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == 2:
                return parse_codex_limits(message.get("result") or {})
        return Quota()
    except (OSError, ValueError, queue.Empty):
        return Quota()
    finally:
        _stop(proc)


def _stop(proc: subprocess.Popen) -> None:
    """The server exits at stdin EOF. A kill alone reaches only the npm wrapper (a .cmd shim's
    cmd.exe on Windows, node elsewhere), leaving the native codex running with the pipes."""
    try:
        proc.stdin.close()
        proc.wait(timeout=10)
        return
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.terminate()  # forwarded to the child by the npm wrapper, unlike SIGKILL
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            proc.kill()
    proc.wait()


FAKE_LIMIT_ENV = "FACTORY_FAKE_LIMIT"
_readings: dict[str, int] = {}


def _faked(role: str) -> bool:
    """FACTORY_FAKE_LIMIT=<role>[:<n>]: that role's n-th reading (default 1) in this process. A coder
    pause needs work on the branch, so attempt 1 can't show one: coder:2."""
    name, _, n = (os.environ.get(FAKE_LIMIT_ENV) or "").partition(":")
    if not role or name != role:
        return False
    _readings[role] = _readings.get(role, 0) + 1
    return _readings[role] == (int(n) if n.isdigit() else 1)


def read(spec: str, role: str = "") -> Quota:
    """The quota of the CLI a spec names (parse_spec's first part). Never raises: a reading is
    telemetry, and a newer CLI's changed output must not fail a run with commits on the runner.
    role (coder | reviewer): FACTORY_FAKE_LIMIT reports one of that role's readings at the limit,
    resetting now, to test a pause on CI without a real outage (docs/operations.md)."""
    if _faked(role):
        return Quota(100.0, True, f"faked by {FAKE_LIMIT_ENV}", time.time())
    try:
        return claude_quota() if spec.split(":")[0] == "claude" else codex_quota()
    except Exception:  # noqa: BLE001
        return Quota()


def choose(spec: str, fallback: str | None, reading: Quota) -> tuple[str, str]:
    """The coder's spec to call and a note for the log. The fallback only below the limit: at the limit
    the caller makes no call. No pace rule: a weaker coder can take more attempts and spend what the
    switch saved."""
    if not fallback or fallback == spec or reading.used is None or reading.limited:
        return spec, spec
    if reading.used >= threshold():
        return fallback, f"{fallback} instead of {spec} (at {threshold():.0f}% of a window)"
    return spec, spec


# Reserve capacity on the required reviewer's subscription for later runs and interactive use.
FALLBACK_AT = 95


def reviewer_tier(reading: Quota) -> tuple[str, str]:
    """The required reviewer's ("main" | "fallback", why). The caller makes no call at all when
    reading.limited."""
    if reading.used is None:
        return "main", "limits unknown"
    for name, w in reading.windows:
        if w.used >= FALLBACK_AT:
            return "fallback", f"{name} at {w.used:.0f}%"
    return "main", reading.text


# The second reviewer shares the coder's subscription on CI (claude): over this, the coder needs the rest.
SECOND_MAX = 50


def second_room(reading: Quota) -> str:
    """Why the second reviewer is skipped ("" when it runs): a window over SECOND_MAX percent, or at its limit.
    An unknown reading doesn't skip it."""
    if reading.limited:
        return f"at its usage limit ({reading.text})"
    over = [f"{name} {w.used:.0f}%" for name, w in reading.windows if w.used > SECOND_MAX]
    return f"{', '.join(over)} used, over {SECOND_MAX}%" if over else ""
