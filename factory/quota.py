"""Subscription quota readings for the coder's claude and the reviewer's codex, and the model switch
they drive: at FACTORY_QUOTA_THRESHOLD percent of any window, a call uses its *_FALLBACK spec; at the
limit it isn't made at all (the caller treats the AI as unavailable). A reading that fails is unknown
and changes nothing. Neither probe spends a coding turn's worth of quota."""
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

DEFAULT_THRESHOLD = 90
PROBE_TIMEOUT = 120


@dataclass
class Quota:
    used: float | None = None  # highest window's use in percent; None: unknown
    limited: bool = False      # a window is at its limit: a call would fail
    text: str = "unknown"      # for the run log, e.g. "5h 92%, 7d 40%"


def threshold() -> float:
    try:
        return float(os.environ.get("FACTORY_QUOTA_THRESHOLD") or DEFAULT_THRESHOLD)
    except ValueError:
        return DEFAULT_THRESHOLD


def _quota(windows: dict[str, float], limited: bool) -> Quota:
    if not windows and not limited:
        return Quota()
    text = ", ".join(f"{name} {pct:.0f}%" for name, pct in windows.items()) or "no windows reported"
    return Quota(max(windows.values(), default=None), limited, text + (", at the limit" if limited else ""))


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
            windows[name] = w["utilization"] * 100
            limited |= w.get("status") == "rejected"
    return _quota(windows, limited)


def claude_quota() -> Quota:
    """A one-turn Haiku call (about $0.004, 2026-11-29) only for its rate_limit_event: claude has no
    command that reads the quota. Run outside the worktree, with no tools or customizations."""
    cmd = ["claude", "-p", "--model", "haiku", "--max-turns", "1", "--safe-mode", "--tools", "",
           "--no-session-persistence", "--output-format", "stream-json", "--verbose"]
    # ignore_cleanup_errors: on Windows a claude still exiting can hold the directory.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        _, out, _ = run(cmd, cwd=cwd, timeout=PROBE_TIMEOUT, input="Reply with OK.",
                        env=untrusted_env(keep_ai_login=True))
    return parse_claude_probe(out)


_CODEX_WINDOWS = {"primary": "5h", "secondary": "7d"}


def parse_codex_limits(result: dict) -> Quota:
    """app-server's account/rateLimits/read result (codex-cli 0.166): rateLimits.primary/secondary
    .usedPercent (0..100); rateLimitReachedType or ordinaryUsageAllowed false at the limit."""
    limits = result.get("rateLimits") if isinstance(result, dict) else None
    if not isinstance(limits, dict):
        return Quota()
    windows = {}
    for key, fallback in _CODEX_WINDOWS.items():
        w = limits.get(key)
        if isinstance(w, dict) and isinstance(w.get("usedPercent"), (int, float)):
            mins = w.get("windowDurationMins")
            name = fallback if not isinstance(mins, int) else "5h" if mins == 300 else "7d" if mins == 10080 \
                else f"{mins}min"
            windows[name] = float(w["usedPercent"])
    limited = bool(limits.get("rateLimitReachedType")) or result.get("ordinaryUsageAllowed") is False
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
                                env=untrusted_env(keep_ai_login=True))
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


def read(spec: str) -> Quota:
    """The quota of the CLI a spec names (parse_spec's first part). Never raises: a reading is
    telemetry, and a newer CLI's changed output must not fail a run with commits on the runner."""
    try:
        return claude_quota() if spec.split(":")[0] == "claude" else codex_quota()
    except Exception:  # noqa: BLE001
        return Quota()


def choose(spec: str, fallback: str | None, reading: Quota) -> tuple[str, str]:
    """The spec to call and a note for the log. The fallback only below the limit: at the limit
    the caller makes no call."""
    if fallback and reading.used is not None and reading.used >= threshold() and not reading.limited:
        return fallback, f"{fallback} instead of {spec} (at {threshold():.0f}% of a window)"
    return spec, spec
