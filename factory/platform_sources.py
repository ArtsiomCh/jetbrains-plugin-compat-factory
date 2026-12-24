"""IntelliJ Platform sources for both agents, so a fix follows what the platform intends (why an API
is deprecated, what its replacement expects of the caller) and not just what Plugin Verifier flags.
Without them, on a real cleanup (2026-11-22) the coder swapped a deprecated read action for the
same blocking read under another name and the reviewer approved it.

Downloaded only when an agent is about to run, then reused from FACTORY_PLATFORM_SOURCES. Optional:
every failure ends in SourcesUnavailable, never in a failed run."""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

REPO = "https://www.jetbrains.com/intellij-repository/releases/com/jetbrains/intellij/idea"
# `idea` is the unified IntelliJ IDEA artifact from 2025.3 (253) on; ideaIU/ideaIC before it.
# Its sources jar is ~190 MB, ~340 MB unpacked as .java/.kt (2026.3).
ARTIFACTS = ("idea", "ideaIU", "ideaIC")
KEEP = (".java", ".kt")
DONE = ".complete"
DEADLINE = 600         # seconds for one ensure_sources call: a slow trickle mustn't hold the run
STALE_TMP = 24 * 3600  # an unpack left by a killed run
_COORD = re.compile(r"^[0-9][0-9A-Za-z.-]*$")  # 263.7307.200, 2025.3.1; also a path component


class SourcesUnavailable(Exception):
    pass


def sources_root() -> Path | None:
    """None when FACTORY_PLATFORM_SOURCES=none (tests, offline runs)."""
    value = os.environ.get("FACTORY_PLATFORM_SOURCES", "")
    if value.lower() == "none":
        return None
    return Path(value).expanduser() if value else Path.home() / ".cache" / "compat-factory" / "platform-sources"


def branch_of_coord(coord: str) -> int | None:
    """'2025.3.1' -> 253, '253.28294.334' -> 253, '253-EAP-SNAPSHOT' -> 253."""
    if m := re.match(r"^20(\d\d)\.(\d)(?:\.|$)", coord):
        return int(m[1]) * 10 + int(m[2])
    if m := re.match(r"^(\d{3})(?:[.-]|$)", coord):
        return int(m[1])
    return None


def version_of_branch(branch: int) -> str:
    """253 -> '2025.3', a coordinate JetBrains publishes sources under (checked 2026-11-22)."""
    return f"20{branch // 10}.{branch % 10}"


def is_complete(path: str | Path) -> bool:
    return (Path(path) / DONE).exists()


def ensure_sources(coords: list[str], root: Path, deadline: float = DEADLINE) -> tuple[Path, str]:
    """(unpacked sources, the coordinate used) for the first of `coords` (a build, then a version as
    the fallback for builds IDEA doesn't share) that is cached or JetBrains publishes."""
    coords = [c for c in coords if c and _COORD.match(c)]
    _sweep(root)
    end, errors = time.monotonic() + deadline, []
    for coord in coords:  # in order: a cached fallback mustn't hide the exact build
        if is_complete(root / coord):
            return root / coord, coord
        for artifact in ARTIFACTS:
            if time.monotonic() > end:
                raise SourcesUnavailable(f"gave up after {deadline:.0f}s; " + "; ".join(errors))
            url = f"{REPO}/{artifact}/{coord}/{artifact}-{coord}-sources.jar"
            try:
                return _download(url, root / coord, end), coord
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    errors.append(f"{url}: HTTP {e.code}")
            except Exception as e:  # IncompleteRead, zlib.error, timeouts: all optional
                errors.append(f"{url}: {type(e).__name__}: {e}")
    raise SourcesUnavailable("; ".join(errors) or f"no sources jar for {', '.join(coords) or 'no build'}")


def _download(url: str, dest: Path, end: float) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".tmp-{dest.name}-{uuid.uuid4().hex[:8]}"
    try:
        with tempfile.TemporaryFile() as jar:
            with urllib.request.urlopen(url, timeout=max(1.0, min(60.0, end - time.monotonic()))) as response:
                while chunk := response.read(1 << 20):
                    if time.monotonic() > end:
                        raise TimeoutError("download deadline passed")
                    jar.write(chunk)
            _unpack(jar, tmp)
        if is_complete(dest):  # another run published it meanwhile; it may be reading it
            return dest
        _rmtree(dest)  # a partial unpack from an interrupted run
        try:
            os.replace(tmp, dest)
        except OSError:
            if is_complete(dest):
                return dest
            raise
        _make_read_only(dest)
        return dest
    finally:
        _rmtree(tmp)


def _entry_metadata(info: zipfile.ZipInfo) -> tuple:
    return (info.orig_filename, info.filename, info.date_time, info.compress_type,
            info.comment, info.extra, info.create_system, info.create_version,
            info.extract_version, info.reserved, info.flag_bits, info.volume,
            info.internal_attr, info.external_attr, info.CRC, info.compress_size, info.file_size)


def _unpack(jar, tmp: Path) -> None:
    with zipfile.ZipFile(jar) as z:
        # ideaIC 202.6397.94 repeats central records. Only the first reference has
        # the correct overlap boundary in zipfile. Distinct offsets can share a name.
        entries: dict[int, zipfile.ZipInfo] = {}
        for info in z.infolist():
            first = entries.setdefault(info.header_offset, info)
            if first is not info and _entry_metadata(first) != _entry_metadata(info):
                raise zipfile.BadZipFile(f"Conflicting entries at offset {info.header_offset}")
        for info in entries.values():
            name = info.filename
            # Zip-slip: an entry must stay inside tmp.
            if (not name.endswith(KEEP) or name.startswith(("/", "\\"))
                    or ".." in Path(name).parts or ":" in name):
                continue
            target = tmp / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / DONE).write_text("complete\n", encoding="utf-8")


def _make_read_only(root: Path) -> None:
    """The claude coder edits with acceptEdits, which covers --add-dir directories too: without
    this, an edit there would change what the reviewer (and later runs) read as the platform."""
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            os.chmod(os.path.join(dirpath, name), stat.S_IREAD)
        os.chmod(dirpath, stat.S_IREAD | stat.S_IEXEC)


def _rmtree(path: Path) -> None:
    def writable_then_retry(func, p, _exc):
        try:
            os.chmod(os.path.dirname(p), stat.S_IRWXU)
            os.chmod(p, stat.S_IRWXU)
            func(p)
        except OSError:
            pass
    if path.exists():
        shutil.rmtree(path, onexc=writable_then_retry)


def _sweep(root: Path) -> None:
    if not root.is_dir():
        return
    for tmp in root.glob(".tmp-*"):
        try:
            if time.time() - tmp.stat().st_mtime > STALE_TMP:
                _rmtree(tmp)
        except OSError:
            pass
