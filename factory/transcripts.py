"""Claude sessions and Codex events for both roles, copied for the artifact and summarised in the run log.
The factory starts each Claude coder session with its own
--session-id, so it finds the files even after a timeout. Best effort throughout: a missing or odd transcript never fails an attempt."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path

# TRANSCRIPTS_ENV: set by the workflow (an artifact directory); unset, nothing is copied (local sessions
# stay in ~/.claude).
from .repo_ops import AI_SECRETS, GITHUB_SECRETS, TRANSCRIPTS_ENV

REDACTED = "[REDACTED]"
# The factory generates the ids (uuid4); anything else could be a glob pattern or another session.
_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Shorter values are ids or flags, not credentials, and would redact ordinary words.
MIN_SECRET_LEN = 16


def _claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def session_files(session: str) -> list[Path]:
    """<config>/projects/<cwd, encoded>/<session>.jsonl first, then everything under <session>/:
    subagents' transcripts (subagents/*.jsonl) and large tool outputs (tool-results/*.txt), 2.1.332.
    Globbed: the cwd encoding is claude's own."""
    for main in sorted((_claude_dir() / "projects").glob(f"*/{session}.jsonl")):
        return [main, *sorted(p for p in (main.parent / session).rglob("*") if p.is_file())]
    return []


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    return [s for v in value for s in _strings(v)] if isinstance(value, list) else []


# Beyond the known names: any variable named as a credential (a whole word), such as an adopter's
# signing key for Gradle, but not one that only points at one (ACTIONS_ID_TOKEN_REQUEST_URL).
_SECRET_NAME = re.compile(r"(^|_)(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?|(API|PRIVATE|ACCESS)_KEY)(_|$)", re.I)
_POINTER_NAME = re.compile(r"_(URL|URI|FILE|PATH|DIR|HOME|ID|NAME|HOST|TYPE)$", re.I)


def secret_values(*, vendors: set[str] | None = None) -> list[str]:
    """Credentials the coder's tools could have printed: it keeps the AI login, Gradle runs build code it
    edited, and CI's Codex login sits on the same runner. Longest first, so a secret containing
    another is replaced whole."""
    values = [os.environ.get(k, "") for k in (*GITHUB_SECRETS, *AI_SECRETS)]
    values += [v for k, v in os.environ.items() if _SECRET_NAME.search(k) and not _POINTER_NAME.search(k)]
    if ("codex" in vendors if vendors is not None else not _claude_only()):
        codex_auth = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
        try:
            values += _strings(json.loads(codex_auth.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    # Stripped: a value pasted with a line break appears JSON-escaped (\n) in the transcript. A value
    # with a quote, backslash or line break inside (a private key) appears escaped too.
    found = {v.strip() for v in values if len(v.strip()) >= MIN_SECRET_LEN}
    found |= {json.dumps(v)[1:-1] for v in found}
    # Each line of a multi-line one (a private key) too: a log or PR line can hold just one of them.
    found |= {ln.strip() for v in found for ln in v.splitlines() if len(ln.strip()) >= MIN_SECRET_LEN}
    return sorted(found, key=len, reverse=True)


def _claude_only() -> bool:
    # Even the redactor must leave an unused local login alone. Before role selection,
    # or with custom commands, keep collecting all known credentials.
    return (not os.environ.get("FACTORY_AGENT_CMD")
            and os.environ.get("FACTORY_AGENT", "").partition(":")[0] == "claude"
            and os.environ.get("FACTORY_ORCHESTRATOR", "").partition(":")[0] in ("", "claude")
            and os.environ.get("FACTORY_REVIEWER", "").partition(":")[0] in ("claude", "none")
            and os.environ.get("FACTORY_REVIEWER_SECOND", "").partition(":")[0] in ("", "claude", "none")
            and not os.environ.get("FACTORY_SELF_EVAL", "").startswith("codex:"))


def redact(text: str, secrets: list[str] | None = None) -> str:
    """Text that leaves the run (the log, a PR) with every known credential replaced. Before any cut
    or encoding: half a secret, or one with its < escaped, no longer matches."""
    for s in secret_values() if secrets is None else secrets:
        text = text.replace(s, REDACTED)
    return text


def redact_data(value, secrets: list[str] | None = None):
    """redact() over every string in a JSON-like value, keys included."""
    secrets = secret_values() if secrets is None else secrets
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        return {redact_data(k, secrets): redact_data(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_data(v, secrets) for v in value]
    return value


def _copy_redacted(src: Path, dest: Path, secrets: list[str]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with src.open(encoding="utf-8", errors="replace") as fin, dest.open("w", encoding="utf-8") as fout:
        for line in fin:
            if src.suffix == ".jsonl":
                try:
                    json.loads(line)
                except ValueError:  # a record cut mid-write could end in part of a secret, which no match finds
                    continue
            for s in secrets:
                line = line.replace(s, REDACTED)
            fout.write(line)


def tool_summary(path: Path) -> str:
    """Tool calls per tool, most used first. Bash only as gradlew or other: a raw command line could
    carry anything into the run log."""
    counts, seen = Counter(), set()
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                record = json.loads(line)
            except ValueError:  # a session killed mid-write ends in a partial line
                continue
            message = record.get("message") if isinstance(record, dict) and record.get("type") == "assistant" else None
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                # One record per content block, so a message's tool calls can span records; ids dedupe.
                if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("id") in seen:
                    continue
                seen.add(block.get("id"))
                name = str(block.get("name") or "?")
                if name == "Bash":
                    command = str((block.get("input") or {}).get("command") or "")
                    # ./gradlew or sh ./gradlew: the only Bash the coder is allowed (agent_command).
                    gradle = any(tok.endswith("gradlew") for tok in command.split()[:2])
                    name = "Bash(gradlew)" if gradle else "Bash(other)"
                counts[name] += 1
    return ", ".join(f"{name} {n}" for name, n in counts.most_common())


# Beyond this a patch is mostly generated or vendored files; a cut one wouldn't apply anyway.
MAX_PATCH_BYTES = 2_000_000
PATCH_NAME = "edits.patch"


def keep_patch(attempt: int, patch: str) -> bool:
    """A discarded attempt's edits (`git diff --cached`) as $FACTORY_TRANSCRIPTS/attempt-<N>/edits.patch,
    secrets redacted, so a stopped coder's work survives the runner. False when not saved (no
    directory, too large, an I/O error). A redacted line no longer applies, but shows what changed."""
    out = os.environ.get(TRANSCRIPTS_ENV)
    if not out or not patch.strip() or len(patch.encode("utf-8", "replace")) > MAX_PATCH_BYTES:
        return False
    for s in secret_values():
        patch = patch.replace(s, REDACTED)
    try:
        dest = Path(out) / f"attempt-{attempt}" / PATCH_NAME
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(patch, encoding="utf-8", newline="")  # CRLF on Windows would break `git apply`
        return True
    except OSError:
        return False


MAX_EVENTS_BYTES = 20_000_000
REVIEW_EVENTS = "codex-events.jsonl"


def _command_summary(events: str) -> str:
    """'<n> commands, <chars> chars of output' from `codex exec --json` (0.166: item.completed events
    whose item is a command_execution with its aggregated_output)."""
    n = chars = 0
    for line in events.split("\n"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item") if isinstance(event, dict) and event.get("type") == "item.completed" else None
        if isinstance(item, dict) and item.get("type") == "command_execution":
            n += 1
            chars += len(str(item.get("aggregated_output") or ""))
    return f"{n} command{'s' if n != 1 else ''}, {chars:,} chars of output" if n else ""


def _event_dir(out: str, attempt: int, role: str) -> Path:
    """Keep separate evidence for both reviewers, retried reviews and repeated attempts."""
    name = f"review-{attempt}-{role}" if role else f"attempt-{attempt}"
    n = 1
    while (dest := Path(out) / (name + (f"-{n}" if n > 1 else ""))).exists():
        n += 1
    return dest


def keep_review(attempt: int, events: str, role: str) -> str:
    return keep_events(attempt, events, role)


def keep_events(attempt: int, events: str, role: str = "") -> str:
    """Empty role identifies the coder. Retain repeated attempts after a pause separately."""
    try:
        summary = _command_summary(events)
        out = os.environ.get(TRANSCRIPTS_ENV)
        if not out or not events.strip():
            return summary
        # Whole records only, as _copy_redacted: a timed-out run's last line can end inside a secret.
        secrets = secret_values()
        remaining = MAX_EVENTS_BYTES
        omitted = 0
        lines = []
        for line in events.split("\n"):
            if not line.strip():
                continue
            try:
                json.loads(line)
                record = redact(line, secrets) + "\n"
                json.loads(record)
            except ValueError:
                omitted += 1
                continue
            size = len(record.encode("utf-8"))
            if size > remaining:
                omitted += 1
                continue
            remaining -= size
            lines.append(record)
        if omitted:
            print(f"Omitted {omitted} invalid or over-limit Codex events from the transcript.", flush=True)
        dest = _event_dir(out, attempt, role) / REVIEW_EVENTS
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("".join(lines), encoding="utf-8", newline="")
        return summary
    except (OSError, ValueError, TypeError, AttributeError):
        return ""


def keep(session: str, attempt: int) -> str:
    """Copies the coder session's transcripts, secrets redacted, to $FACTORY_TRANSCRIPTS/attempt-<N>/, and
    returns the main transcript's tool summary ("" when there is none)."""
    return _keep_session(session, lambda out: Path(out) / f"attempt-{attempt}")


def keep_review_session(attempt: int, session: str, role: str) -> str:
    """A Claude reviewer's session, as keep does the coder's, to review-<attempt>-<role>[-<n>]/."""
    return _keep_session(session, lambda out: _event_dir(out, attempt, role))


def _keep_session(session: str, dest) -> str:
    if not _SESSION_ID.fullmatch(session):
        return ""
    try:
        files = session_files(session)
        if not files:
            return ""
        if out := os.environ.get(TRANSCRIPTS_ENV):
            secrets, root = secret_values(), dest(out)
            for f in files:
                _copy_redacted(f, root / f.relative_to(files[0].parent), secrets)
        return tool_summary(files[0])
    except (OSError, ValueError, TypeError, AttributeError):
        return ""
