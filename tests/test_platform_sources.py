import http.client
import io
import os
import struct
import time
import urllib.error
import zipfile
from pathlib import Path

import pytest

from factory import agents, nodes, platform_sources as ps


def jar(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in entries.items():
            z.writestr(name, text)
    return buf.getvalue()


def repeated_record() -> bytearray:
    data = jar({"A.java": "source"})
    central = data.index(b"PK\x01\x02")
    end = data.index(b"PK\x05\x06")
    record = data[central:end]
    trailer = bytearray(data[end:])
    # Both entry counts and the central directory size change, the local header stays put.
    struct.pack_into("<HHI", trailer, 8, 2, 2, 2 * len(record))
    return bytearray(data[:end] + record + trailer)


def test_repeated_central_record_uses_first_reference(tmp_path):
    ps._unpack(io.BytesIO(repeated_record()), tmp_path)
    assert (tmp_path / "A.java").read_bytes() == b"source"
    assert ps.is_complete(tmp_path)


@pytest.mark.parametrize("field", [8, 16, 20, 24, 38, 46],
                         ids=["flags", "crc", "compressed-size", "size", "attributes", "name"])
def test_conflicting_references_to_one_header_are_rejected(tmp_path, field):
    data = repeated_record()
    data[data.rindex(b"PK\x01\x02") + field] ^= 1
    with pytest.raises(zipfile.BadZipFile, match="Conflicting entries"):
        ps._unpack(io.BytesIO(data), tmp_path)
    assert not ps.is_complete(tmp_path)


def test_real_overlap_still_fails(tmp_path):
    data = bytearray(jar({"A.java": "a", "B.java": "b"}))
    # Extend A's compressed data one byte into B's local header.
    struct.pack_into("<I", data, data.index(b"PK\x01\x02") + 20, 2)
    with pytest.raises(zipfile.BadZipFile, match="Overlapped"):
        ps._unpack(io.BytesIO(data), tmp_path)
    assert not ps.is_complete(tmp_path)


def test_repeated_record_still_checks_crc(tmp_path):
    data = repeated_record()
    data[data.index(b"source")] ^= 1
    with pytest.raises(zipfile.BadZipFile, match="CRC"):
        ps._unpack(io.BytesIO(data), tmp_path)
    assert not ps.is_complete(tmp_path)


def test_distinct_headers_with_same_name_keep_last_write(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("A.java", "first")
        with pytest.warns(UserWarning, match="Duplicate name"):
            z.writestr("A.java", "last")
    ps._unpack(buf, tmp_path)
    assert (tmp_path / "A.java").read_bytes() == b"last"


@pytest.fixture
def served(monkeypatch):
    """urlopen serving `files` (url suffix -> bytes, or a callable returning a response or raising)
    and 404 for the rest; records every request."""
    files, requested = {}, []

    def urlopen(url, timeout=0):
        requested.append(url)
        for suffix, data in files.items():
            if url.endswith(suffix):
                return data() if callable(data) else io.BytesIO(data)
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    return files, requested


def test_unpacks_only_sources_inside_the_target_read_only_and_caches(tmp_path, served):
    files, requested = served
    files["/idea/263.1/idea-263.1-sources.jar"] = jar({
        "com/intellij/A.java": "class A {}", "com/intellij/b.kt": "fun b() {}",
        "META-INF/MANIFEST.MF": "x", "../evil.java": "x", "/abs.java": "x"})
    dest, used = ps.ensure_sources(["263.1"], tmp_path)
    assert (dest, used) == (tmp_path / "263.1", "263.1")
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == \
        [ps.DONE, "com/intellij/A.java", "com/intellij/b.kt"]
    assert not (tmp_path / "evil.java").exists() and not list(tmp_path.glob(".tmp-*"))
    # The coder's acceptEdits covers --add-dir directories: its edits must not reach the reviewer.
    assert not os.access(dest / "com" / "intellij" / "A.java", os.W_OK)
    n = len(requested)
    assert ps.ensure_sources(["263.1"], tmp_path) == (dest, "263.1") and len(requested) == n  # cached
    ps._rmtree(dest)  # a read-only tree can still be replaced
    assert not dest.exists()


def test_a_cached_fallback_doesnt_hide_the_exact_build(tmp_path, served):
    files, _ = served
    (tmp_path / "2026.3").mkdir()
    (tmp_path / "2026.3" / ps.DONE).write_text("")
    files["/idea/263.1/idea-263.1-sources.jar"] = jar({"A.java": ""})
    assert ps.ensure_sources(["263.1", "2026.3"], tmp_path)[1] == "263.1"


def test_falls_back_to_older_artifacts_then_the_version(tmp_path, served):
    files, requested = served
    files["/ideaIC/2026.3/ideaIC-2026.3-sources.jar"] = jar({"A.java": ""})
    assert ps.ensure_sources(["263.1", "2026.3", "", "../x", "build 263"], tmp_path)[1] == "2026.3"
    assert [u.rsplit("/", 1)[1] for u in requested] == [
        "idea-263.1-sources.jar", "ideaIU-263.1-sources.jar", "ideaIC-263.1-sources.jar",
        "idea-2026.3-sources.jar", "ideaIU-2026.3-sources.jar", "ideaIC-2026.3-sources.jar"]


def test_unpublished_build_is_unavailable_not_an_error(tmp_path, served):
    with pytest.raises(ps.SourcesUnavailable, match="no sources jar for 999.1"):
        ps.ensure_sources(["999.1"], tmp_path)
    assert not list(tmp_path.iterdir())


def test_transport_and_archive_errors_become_unavailable(tmp_path, served):
    files, _ = served

    def truncated():
        raise http.client.IncompleteRead(b"")

    files["/idea/263.1/idea-263.1-sources.jar"] = truncated
    files["/ideaIU/263.1/ideaIU-263.1-sources.jar"] = b"not a zip"
    with pytest.raises(ps.SourcesUnavailable) as e:
        ps.ensure_sources(["263.1"], tmp_path)
    assert "IncompleteRead" in str(e.value) and "BadZipFile" in str(e.value)
    assert not list(tmp_path.glob(".tmp-*"))


def test_gives_up_at_the_deadline(tmp_path, served):
    files, requested = served
    files["/idea/263.1/idea-263.1-sources.jar"] = jar({"A.java": ""})
    with pytest.raises(ps.SourcesUnavailable, match="gave up"):
        ps.ensure_sources(["263.1"], tmp_path, deadline=-1)
    assert not requested


def test_a_copy_published_meanwhile_is_kept(tmp_path, served):
    files, _ = served

    def other_run_finishes_first():
        (tmp_path / "263.1").mkdir()
        (tmp_path / "263.1" / "Theirs.java").write_text("in use")
        (tmp_path / "263.1" / ps.DONE).write_text("")
        return io.BytesIO(jar({"Mine.java": ""}))

    files["/idea/263.1/idea-263.1-sources.jar"] = other_run_finishes_first
    dest, _ = ps.ensure_sources(["263.1"], tmp_path)
    assert (dest / "Theirs.java").exists() and not (dest / "Mine.java").exists()
    assert not list(tmp_path.glob(".tmp-*"))


def test_stale_unpacks_are_swept(tmp_path, served):
    old, fresh = tmp_path / ".tmp-263.1-old", tmp_path / ".tmp-263.1-new"
    old.mkdir(), fresh.mkdir()
    os.utime(old, (time.time() - 2 * ps.STALE_TMP,) * 2)
    with pytest.raises(ps.SourcesUnavailable):
        ps.ensure_sources(["999.1"], tmp_path)
    assert not old.exists() and fresh.exists()


def test_coordinates_and_branches():
    assert [ps.branch_of_coord(c) for c in ("2025.3.1", "2026.3", "253.28294.334", "253-EAP-SNAPSHOT", "x")] == \
        [253, 263, 253, 253, None]
    assert ps.version_of_branch(253) == "2025.3"


def test_sources_root(monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_PLATFORM_SOURCES", "none")
    assert ps.sources_root() is None
    monkeypatch.setenv("FACTORY_PLATFORM_SOURCES", str(tmp_path))
    assert ps.sources_root() == tmp_path


# ---------------------------------------------------------------- which builds

def worktree(tmp_path: Path, props: str = "", *ides: str) -> dict:
    wt = tmp_path / "wt"
    wt.mkdir(exist_ok=True)
    (wt / "gradle.properties").write_text(props)
    for ide in ides:
        (wt / "build" / "reports" / "pluginVerifier" / ide).mkdir(parents=True, exist_ok=True)
    return {"worktree": str(wt), "target_build": "263.7307.200", "target_version": "2026.3"}


@pytest.mark.parametrize("props, ides, oldest", [
    # the oldest verified IDEA build, then the compile platform and since-build versions
    ("platformVersion = 2025.3.1\npluginSinceBuild = 253\n", ("IU-263.8311.30", "IU-253.28294.334"),
     ["253.28294.334", "2025.3.1", "2025.3"]),
    # the build failed before the verifier ran: no reports
    ("platformVersion = 2025.3.1\npluginSinceBuild = 253\n", (), ["2025.3.1", "2025.3"]),
    # --platform-version raised the compile platform; since-build still says 253
    ("platformVersion = 2026.3\npluginSinceBuild = 253\n", (), ["2025.3"]),
    # CLion: no IDEA build numbers, so the version of the oldest branch
    ("pluginSinceBuild = 252\n", ("CL-252.23892.1", "CL-263.1"), ["2025.2"]),
    # the verifier checks only the target's branch, but the plugin supports 253
    ("pluginSinceBuild = 253\n", ("IU-263.8311.30",), ["2025.3"]),
    # a plugin that supports only the target's branch
    ("pluginSinceBuild = 263\n", ("IU-263.1",), None),
])
def test_source_roles(tmp_path, props, ides, oldest):
    roles = nodes.source_roles(worktree(tmp_path, props, *ides))
    assert roles["target"] == ["263.7307.200", "2026.3"] and roles.get("oldest") == oldest


@pytest.fixture
def fetch(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_PLATFORM_SOURCES", str(tmp_path / "cache"))
    asked = []

    def ensure(coords, root):
        asked.append(coords)
        if coords[0].startswith("999"):
            raise RuntimeError("anything")  # every error is optional, not only SourcesUnavailable
        (root / coords[0]).mkdir(parents=True, exist_ok=True)
        (root / coords[0] / ps.DONE).write_text("")
        return root / coords[0], coords[0]

    monkeypatch.setattr(nodes, "ensure_sources", ensure)
    return asked


def test_resolved_once_per_branch_and_refetched_when_deleted(tmp_path, fetch):
    state = worktree(tmp_path, "pluginSinceBuild = 253\n", "IU-253.28294.334", "IU-263.8311.30")
    update = nodes.platform_sources(state)
    assert list(update["platform_sources"]) == ["263.7307.200, target", "253.28294.334, oldest supported"]
    assert update["history"] == ["Platform sources: 263.7307.200, 253.28294.334"]
    state.update(update)
    assert nodes.platform_sources(state) == {} and len(fetch) == 2
    ps._rmtree(tmp_path / "cache" / "253.28294.334")  # a resumed run after the cache was cleared
    state.update(nodes.platform_sources(state))
    assert fetch[-1] == ["253.28294.334", "2025.3"] and len(fetch) == 3
    ps._rmtree(Path(tmp_path / "wt" / "build"))  # a failed build: other coordinates, same branch
    assert nodes.platform_sources(state) == {} and len(fetch) == 3


def test_unavailable_sources_are_noted_and_not_retried(tmp_path, fetch):
    state = {**worktree(tmp_path), "target_build": "999.1", "target_version": ""}
    update = nodes.platform_sources(state)
    assert update["platform_sources"] == {}
    assert update["history"] == ["Platform sources: none", "Platform sources for the target build (999.1) "
                                                           "unavailable (RuntimeError)\nanything"]
    assert nodes.platform_sources({**state, **update}) == {} and len(fetch) == 1


def test_off(monkeypatch):
    monkeypatch.setenv("FACTORY_PLATFORM_SOURCES", "none")
    assert nodes.platform_sources({"worktree": "."})["platform_sources"] == {}
    assert nodes.platform_sources({"platform_sources": {}}) == {}


def test_no_download_for_a_guard_only_review(monkeypatch):
    monkeypatch.setenv("FACTORY_REVIEWER", "none")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: pytest.fail("must not fetch sources"))
    monkeypatch.setattr(nodes, "sh", lambda cmd, cwd=None: (0, ""))
    # No real git: the worktree isn't a checkout with origin/<base> (an export copy has none).
    monkeypatch.setattr(nodes, "sh_stdout", lambda *a, **kw: "")
    monkeypatch.setattr(nodes, "head_sha", lambda wt: "h")
    monkeypatch.setattr(nodes, "branch_guards", lambda wt, base: [])
    assert "FACTORY_REVIEWER=none" in nodes.review({"worktree": "."})["review"]["guards_only"]


# ---------------------------------------------------------------- what the agents get

SOURCES = {"263.1, target": "/cache/263.1", "253.1, oldest supported": "/cache/253.1"}


def test_fix_hands_the_sources_to_the_agent(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {
        "platform_sources": SOURCES, "sources_resolved": {"target": {}}, "history": ["Platform sources: 263.1, 253.1"]})
    monkeypatch.setattr(nodes, "run_coding_agent", lambda wt, prompt, read_dirs=(), target_ide=None, wrap_up="", wrap_up_writes=(), spec=None, timeout=None, attempt=1: seen.update(
        prompt=prompt, read_dirs=read_dirs, target_ide=target_ide) or agents.AgentRun(0, ""))
    monkeypatch.setattr(nodes, "stage_all", lambda wt: False)
    monkeypatch.setattr(nodes, "commit_all", lambda wt, msg: False)
    monkeypatch.setattr(nodes, "head_sha", lambda wt: "h")
    update = nodes.fix({"worktree": str(tmp_path), "target_build": "263.1", "target_version": "2026.3"})
    assert seen["read_dirs"] == ["/cache/263.1", "/cache/253.1"] and "- 253.1, oldest supported: /cache/253.1" in seen["prompt"]
    assert seen["target_ide"] == "2026.3"  # the agent's own Gradle runs verify the same IDE
    assert update["platform_sources"] == SOURCES and "Platform sources: 263.1, 253.1" in update["history"]


def test_claude_agents_get_the_sources_as_added_dirs(monkeypatch):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setenv("FACTORY_AGENT", "claude")
    cmd, _ = agents.agent_command("fix it", ["/cache/263.1", "/cache/253.1"])
    assert cmd[cmd.index("--add-dir") + 1] == "/cache/263.1" and cmd.count("--add-dir") == 2
    review = agents.claude_reviewer_command("opus", "high", ["/cache/263.1"])
    assert review[review.index("--add-dir") + 1] == "/cache/263.1"
    assert "--add-dir" not in agents.claude_reviewer_command("opus", "high")


def test_fix_prompt_asks_for_the_platform_intent():
    prompt = agents.build_fix_prompt({"target_version": "2026.3", "target_build": "263.1",
                                      "platform_sources": SOURCES})
    assert agents.METHOD in prompt and "every caller" in prompt
    assert "ReadAction.compute" not in prompt  # the old commit_rule example, deprecated on 263
    assert f"At most {agents.MAX_BODY_LINES} body lines" in prompt
    assert "Say in the commit message" in agents.build_fix_prompt({})


def test_review_prompt_lists_target_notices_first_once_with_the_build_failure():
    start = [{"kind": "deprecated", "text": f"old {i}", "source": "IU-253.1/plugins/p/1/d.txt"} for i in range(70)]
    start += [{"kind": "deprecated", "text": "runReadAction", "source": f"IU-{b}/plugins/p/1/d.txt"} for b in ("253.1", "263.1")]
    start += [{"kind": "build", "text": "\n".join(f"gradle {i}" for i in range(100)), "source": "gradle"}]
    start += [{"kind": "experimental", "text": "untouched X", "source": "IU-263.1/plugins/p/1/e.txt"}]
    notices = agents._notices({"start_problems": start, "also_fix": ["deprecated"]})
    assert "untouched X" not in notices  # a kind the run doesn't fix
    lines = notices.split("\n- ")
    assert lines[0].startswith("- [build] gradle 70") and "gradle 99" in lines[0] and "gradle 69" not in notices
    assert lines[1] == "[deprecated] runReadAction" and notices.count("runReadAction") == 1
    assert lines[-1] == "... 12 more"  # 72 distinct, 60 shown


def test_review_prompt_has_the_coders_claims_and_reasons():
    state = {"target_version": "2026.3", "target_build": "263.1", "also_fix": ["deprecated"],
             "problems": [{"kind": "deprecated", "text": "use B", "source": "s"}],
             "leftover_reasons": {"use A": "removed later", "use B": "No EDT replacement on 253."}}
    commits = "commit abc\nNewest\n\n" + "x" * agents.MAX_COMMITS_CHARS
    prompt = agents._review_prompt("diff --git a/A.kt", state, commits)
    assert "commit abc\nNewest" in prompt and "... older commits cut" in prompt
    assert "- `use B`: No EDT replacement on 253." in prompt and "use A" not in prompt
    assert "Treat the commit messages' claims about platform behaviour as unverified" in prompt
    assert "under another\n  name" in prompt and "find\nthe callers yourself" in prompt
    assert "(none)" in agents._review_prompt("d", {})
