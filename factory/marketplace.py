"""Read private Marketplace reports, returning only bounded diagnostic fields."""

import hashlib
import json
import re
from collections.abc import Callable
from http.client import HTTPSConnection
from urllib.parse import parse_qs, urlsplit


_HOST = "plugins.jetbrains.com"
_LIMIT = 4 * 1024 * 1024
_MAX_ROWS = 1000
_S3 = re.compile(r"(?:[a-z0-9-]+\.)*s3(?:[.-][a-z]{2}-[a-z]+-\d)?\.amazonaws\.com")
_IDENT = r"[A-Za-z_$][A-Za-z0-9_$]*"
_CLASS = rf"(?:{_IDENT}\.)+[A-Z][A-Za-z0-9_$]*"
_HEADER = re.compile(rf"(Caused by: )?({_CLASS})(?::(.*))?")
_FRAME = re.compile(rf"at\s+(?:[^()\s]+/)?({_CLASS})\.({_IDENT}|<init>|<clinit>)\([^()]*\)")
_LINKAGE = ("java.lang.NoClassDefFoundError", "java.lang.ClassNotFoundException")


class _InvalidBody(ValueError):
    pass


def _get(path: str, token: str, *, allow_redirect: bool = False) -> str:
    host = _HOST
    headers = {"Authorization": f"Bearer {token}"}
    for hop in range(2):
        connection = HTTPSConnection(host, timeout=20)
        try:
            connection.request("GET", path, headers=headers)
            with connection.getresponse() as response:
                if response.status == 200:
                    data = response.read(_LIMIT + 1)
                    if len(data) > _LIMIT:
                        raise _InvalidBody
                    try:
                        return data.decode("utf-8")
                    except UnicodeDecodeError:
                        raise _InvalidBody from None
                if not allow_redirect or hop or response.status not in (301, 302, 303, 307, 308):
                    raise ValueError
                location = response.getheader("Location")
        finally:
            connection.close()

        if not location or len(location) > 8192 or not re.fullmatch(r"[!-~]+", location):
            raise ValueError
        target = urlsplit(location)
        if (target.scheme != "https" or not _S3.fullmatch(target.netloc)
                or not target.path.startswith("/") or target.fragment
                or "X-Amz-Signature" not in parse_qs(target.query, max_num_fields=32)):
            raise ValueError
        host = target.netloc
        path = f"{target.path}?{target.query}"
        headers = {}
    raise ValueError


def _unresolved(groups, resolved) -> tuple[list, int]:
    if (not isinstance(groups, list) or len(groups) > _MAX_ROWS
            or not isinstance(resolved, list) or len(resolved) > _MAX_ROWS
            or not all(isinstance(title, str) and title.strip() for title in resolved)):
        raise ValueError
    titles = set(resolved)
    rows = []
    missing = 0
    total = 0
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError
        title, count, reports = group.get("title"), group.get("reportCount"), group.get("reports")
        if (not isinstance(title, str) or not title.strip() or type(count) is not int
                or not isinstance(reports, list) or count < len(reports) or bool(count) != bool(reports)):
            raise ValueError
        total += len(reports)
        if total > _MAX_ROWS:
            raise ValueError
        if title not in titles:
            missing += count - len(reports)
            rows.extend(reports)
    return rows, missing


def _valid_report(row) -> bool:
    if not isinstance(row, dict):
        return False
    report, build, version = row.get("id"), row.get("appBuild"), row.get("pluginVersion")
    return (isinstance(report, str) and re.fullmatch(r"[1-9][0-9]{0,18}", report) is not None
            and int(report) < 2**63 and type(row.get("timestamp")) is int
            and isinstance(build, str)
            and re.fullmatch(r"[A-Z]{2,8}-[0-9]{3}(?:\.[0-9]{1,9}){0,4}", build) is not None
            and isinstance(version, str) and re.fullmatch(r"[0-9][A-Za-z0-9._+-]{0,63}", version) is not None)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def fingerprint(cause, missing, frames):
    normalized = [re.sub(r"\$\d+", "$", frame) for frame in frames]
    return _digest("\n".join([cause, missing, *normalized]))


def valid_evidence(cause, missing, frames):
    linkage = cause in _LINKAGE
    return (type(frames) is list and (1 if linkage else 2) <= len(frames) <= 5
            and all(isinstance(frame, str) and len(frame) <= 256
                    and re.fullmatch(rf"{_CLASS}\.({_IDENT}|<init>|<clinit>)", frame) for frame in frames)
            and isinstance(cause, str) and len(cause) <= 256 and bool(re.fullmatch(_CLASS, cause))
            and isinstance(missing, str) and bool(missing) == linkage
            and (not missing or len(missing) <= 256 and bool(re.fullmatch(_CLASS, missing))))


def valid_sample(sample):
    frames, cause, missing = sample["frames"], sample["cause"], sample["missing"]
    return (valid_evidence(cause, missing, frames)
            and sample["fingerprint"] == fingerprint(cause, missing, frames))


def root_trace(trace: str):
    """Resolve Java's shared tails before filtering frames by owner."""
    if len(trace) > _LIMIT or trace.count("\n") > 20_000:
        raise ValueError
    outer = cause = missing = ""
    linkage_name = ""
    parent, frames = [], []
    suppressed = elided = False
    depth = level = 0
    for number, raw in enumerate(trace.splitlines()):
        if number >= 20_000 or len(raw) > 16_384:
            raise ValueError
        line = raw.strip()
        indent = len(raw) - len(raw.lstrip())
        if line.startswith("Suppressed:"):
            suppressed = True
            continue
        if suppressed and not (outer and indent == level and line.startswith("Caused by:")):
            continue
        header = _HEADER.fullmatch(line)
        if line.startswith("Caused by:") and not header:
            raise ValueError
        if header and (not cause or header[1]):
            if not outer:
                outer, level = header[2], indent
            depth += 1
            if depth > 64:
                raise ValueError
            suppressed = elided = False
            parent, frames = frames, []
            cause = header[2]
            if len(cause) > 256:
                raise ValueError
            missing = ""
            if cause in _LINKAGE:
                message = (header[3] or "").strip()
                loader = re.fullmatch(rf"({_CLASS}) PluginClassLoader\(.*\)", message)
                name = (loader[1] if loader and cause == "java.lang.ClassNotFoundException"
                        else message.replace("/", "."))
                if len(name) <= 256 and re.fullmatch(_CLASS, name):
                    if linkage_name and linkage_name != name:
                        raise ValueError
                    linkage_name = missing = name
        elif cause and line.startswith("..."):
            tail = re.fullmatch(r"\.\.\. ([1-9][0-9]{0,4}) more", line)
            if elided or not tail or int(tail[1]) > len(parent):
                raise ValueError
            frames.extend(parent[-int(tail[1]):])
            elided = True
        elif cause and re.match(r"at\s", line):
            if elided:
                raise ValueError
            frame = _FRAME.fullmatch(line)
            # Unknown frames still occupy a slot in a child's inherited suffix.
            frames.append(f"{frame[1]}.{frame[2]}" if frame and len(frame[1]) + len(frame[2]) <= 255 else "")
        elif header and frames:
            raise ValueError
    if not any(frames) and not parent:
        raise ValueError
    return outer, cause, missing, frames


def _diagnosis(trace: str, prefixes: tuple[str, ...]) -> dict:
    _, cause, missing, stack = root_trace(trace)
    packages = {p.rstrip(".") for p in prefixes}
    frames = []
    for method in stack:
        owner = method.rpartition(".")[0]
        if any(owner[:i] in packages for i, char in enumerate(owner) if char == "."):
            frames.append(method)
            if len(frames) == 5:
                break
    if len(frames) < 2 and not missing:
        frames = []
    return {"cause": cause, "missing": missing, "frames": frames,
            "fingerprint": fingerprint(cause, missing, frames)}


def collect(plugin_id: int, token: str, prefixes: tuple[str, ...], *,
            on_skipped: Callable[[int], None] | None = None) -> list[dict]:
    """Keep valid reports on partial polls, without leaking private error details."""
    try:
        if type(plugin_id) is not int or plugin_id <= 0 or not re.fullmatch(r"[!-~]+", token):
            raise ValueError
        packages = tuple(p.removesuffix(".") + "." for p in prefixes)
        if any(not re.fullmatch(rf"(?:{_IDENT}\.)+", p) for p in packages):
            raise ValueError
        base = f"/api/plugins/{plugin_id}/exceptions"
        groups = json.loads(_get(base, token, allow_redirect=True))
        if groups == []:
            return []
        resolved = json.loads(_get(base + "/resolved", token))
        rows, missing = _unresolved(groups, resolved)
        seen = set()
        skipped = 0
        result = []
        for row in rows:
            if not _valid_report(row):
                skipped += 1
                continue
            report = row["id"]
            if report in seen:
                continue
            seen.add(report)
            try:
                trace = _get(f"{base}/{report}/stacktrace", token, allow_redirect=True)
            except _InvalidBody:
                skipped += 1
                continue
            try:
                diagnosis = _diagnosis(trace, packages)
            except ValueError:
                skipped += 1
                continue
            result.append({"report": _digest(report), "build": row["appBuild"],
                           "version": row["pluginVersion"], **diagnosis})
        if skipped:
            if not result:
                raise ValueError
            print(f"::warning::Skipped {skipped} malformed Marketplace exception reports")
        if missing:
            print(f"::warning::Marketplace exception index omitted {missing} reports")
        if (skipped or missing) and on_skipped is not None:
            on_skipped(skipped + missing)
        return result
    except Exception:
        # Even transport errors can include the signed URL or a private response body.
        pass
    raise RuntimeError("Marketplace exception collection failed")
