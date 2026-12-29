import io
import subprocess
import tarfile
from xml.etree import ElementTree

import pytest

from factory import exception_sources, marketplace, regression


TEST = "src/test/kotlin/demo/CrashTest.kt"
EVIDENCE = dict(cause="java.lang.NoClassDefFoundError", frames=["demo.Plugin.run"], missing="lib.Gone")
FAIL = """<testsuite tests="1" failures="1"><testcase classname="demo.CrashTest" name="reproduce">
<failure type="java.lang.NoClassDefFoundError">java.lang.NoClassDefFoundError: lib/Gone
    at demo.Plugin.run(Plugin.kt:17)</failure></testcase></testsuite>"""
PASS = '<testsuite tests="1"><testcase classname="demo.CrashTest" name="reproduce"/></testsuite>'


def matches(trace):
    failure = ElementTree.Element("failure", type=trace.split(":", 1)[0])
    failure.text = trace
    return regression._matches(failure, **EVIDENCE)


def test_shared_tail_is_counted_before_plugin_filtering_and_across_causes():
    trace = """java.lang.RuntimeException: wrapper
    at demo.Other.unrelated(Other.java:1)
    at platform.Base.run(Base.java:3)
    at demo.Plugin.run(Plugin.java:2)
    at demo.Action.start(Action.java:1)
    Suppressed: java.lang.IllegalStateException
        at demo.Suppressed.run(Other.java:1)
    Caused by: java.lang.AssertionError
        at demo.Suppressed.start(Other.java:1)
Caused by: java.lang.IllegalArgumentException
    at demo.Other.ignored(Other.java:1)
    ... 3 more
Caused by: java.lang.NoClassDefFoundError: lib/Gone
    at java.base/java.lang.Class.forName(Class.java:1)
    ... 2 more"""
    assert matches(trace)
    assert marketplace._diagnosis(trace, ("demo.",))["frames"] == ["demo.Plugin.run", "demo.Action.start"]
    assert not matches(trace.replace("... 2 more", "... 1 more"))
    assert not matches(trace.replace("... 2 more", "... 8 more"))
    assert not matches(trace.replace("lib/Gone", "other/Gone"))


@pytest.mark.parametrize("tail", [
    "Caused by: java.lang.IllegalArgumentException\n    at demo.Plugin.run(A.java:1)\n    at demo.Action.go(A.java:2)",
    "    Suppressed: java.lang.IllegalStateException\n        at demo.Plugin.run(A.java:1)\n        at demo.Action.go(A.java:2)",
    "    Suppressed: java.lang.IllegalStateException\n    Caused by: java.lang.NoClassDefFoundError: lib/Gone\n"
    "        at demo.Plugin.run(A.java:1)\n        at demo.Action.go(A.java:2)",
    "Caused by: java.lang.NoClassDefFoundError: lib/Gone\n    at platform.Base.run(A.java:1)",
])
def test_unrelated_causes_cannot_supply_frames(tail):
    trace = "java.lang.NoClassDefFoundError: lib/Gone\n    at platform.Base.go(A.java:2)\n" + tail
    assert not matches(trace)
    sample = marketplace._diagnosis(trace, ("demo.",))
    assert sample["cause"] != EVIDENCE["cause"] or not sample["frames"]


def test_wrapper_plugin_frames_do_not_match_unrelated_deepest_cause():
    trace = """java.lang.RuntimeException: wrapper
    at demo.Plugin.run(A.java:1)
    at demo.Action.go(A.java:2)
Caused by: java.lang.NoClassDefFoundError: lib/Gone
    at platform.Base.go(A.java:1)"""
    assert not matches(trace)
    assert marketplace._diagnosis(trace, ("demo.",))["frames"] == []
    with pytest.raises(ValueError):
        marketplace.root_trace(trace + "\nCaused by: java.lang.RuntimeException\n    ... 1 more" * 70)


@pytest.fixture
def runner(monkeypatch, tmp_path):
    monkeypatch.setattr(regression, "test_root", lambda repo, base: "src/test")
    runs = []
    reports = {"base": (1, FAIL), "head": (0, PASS)}
    monkeypatch.setenv("GH_TOKEN", "private")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: (TEST + "\0").encode())

    def run(cmd, cwd, stdout, stderr, **kwargs):
        assert stderr == subprocess.DEVNULL
        if cmd[:2] == ["git", "archive"]:
            with tarfile.open(fileobj=stdout, mode="w") as tree:
                for path in ["gradlew", TEST] if cmd[-1] == "head" else ["gradlew"]:
                    item = tarfile.TarInfo(path)
                    item.size = 4
                    tree.addfile(item, io.BytesIO(b"test"))
            return
        assert stdout == subprocess.DEVNULL and "GH_TOKEN" not in kwargs["env"]
        assert cmd[-3:] == ["test", "--tests", "demo.CrashTest"]
        assert (cwd / TEST).read_bytes() == b"test"
        runs.append(cwd.name)
        code, xml = reports[cwd.name]
        if code is None:
            raise subprocess.TimeoutExpired(cmd, 1)
        if xml:
            folder = cwd / "build/test-results/test"
            folder.mkdir(parents=True)
            (folder / "TEST-demo.CrashTest.xml").write_text(xml)
        return subprocess.CompletedProcess(cmd, code)

    monkeypatch.setattr(subprocess, "run", run)
    return runs, reports


def test_red_green(tmp_path, runner):
    assert regression.check(tmp_path, "base", "head", EVIDENCE)
    assert runner[0] == ["base", "head"]


@pytest.mark.parametrize("main", ["", 'java.srcDir("src")', 'java.setSrcDirs(listOf("src", "more"))',
                                  'java.setSrcDirs(listOf("src",))'])
def test_flat_base_without_proven_roots_never_runs_gradle(tmp_path, runner, monkeypatch, main):
    monkeypatch.setattr(regression, "test_root", exception_sources.test_root)
    monkeypatch.setattr(exception_sources, "source_packages", lambda *a: [("src/org/demo/A.java", "org.demo")])
    script = 'sourceSets { main { ' + main + ' } test { java.setSrcDirs(listOf("tests")) } }' if main else ""
    monkeypatch.setattr(exception_sources, "_script_at", lambda *a: script)
    for path in [TEST, "tests/demo/CrashTest.java"]:
        monkeypatch.setitem(globals(), "TEST", path)
        assert not regression.check(tmp_path, "base", "head", EVIDENCE)
    assert not runner[0]


def test_flat_java_red_green(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(regression, "test_root", exception_sources.test_root)
    script = 'sourceSets { main { java.setSrcDirs(listOf("src")) } test { java.setSrcDirs(listOf("tests")) } }'
    monkeypatch.setattr(exception_sources, "_script_at", lambda *a: script)
    assert not regression.check(tmp_path, "base", "head", EVIDENCE)
    assert not runner[0]
    monkeypatch.setitem(globals(), "TEST", "tests/demo/CrashTest.java")

    def added(cmd, **kwargs):
        assert cmd[-3:] == ["--", "src/test", "tests"]
        return (TEST + "\0").encode()

    monkeypatch.setattr(subprocess, "check_output", added)
    assert regression.check(tmp_path, "base", "head", EVIDENCE)
    assert runner[0] == ["base", "head"]


def test_mixed_roots_cannot_prove_flat_regression(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(regression, "test_root", lambda *a: "tests")
    paths = b"tests/demo/CrashTest.java\0src/test/java/Other.java\0"
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: paths)
    assert not regression.check(tmp_path, "base", "head", EVIDENCE)
    assert not runner[0]


def test_loader_message_is_private_and_conflicting_linkage_fails(tmp_path, runner):
    trace = """java.lang.NoClassDefFoundError: lib/Gone
    at demo.Plugin.run(Plugin.kt:17)
Caused by: java.lang.ClassNotFoundException: lib.Gone PluginClassLoader(id=secret, path=/private)
    at platform.Loader.load(Loader.java:12)
    ... 1 more"""
    sample = marketplace._diagnosis(trace, ("demo.",))
    assert marketplace.valid_sample(sample)
    assert sample["frames"] == EVIDENCE["frames"] and sample["missing"] == "lib.Gone"
    assert "secret" not in str(sample) and "private" not in str(sample)
    xml = FAIL.replace("java.lang.NoClassDefFoundError: lib/Gone\n    at demo.Plugin.run(Plugin.kt:17)", trace)
    runner[1]["base"] = 1, xml
    assert regression.check(tmp_path, "base", "head", sample)
    runner[1]["base"] = 1, xml.replace("lib/Gone", "other/Gone")
    assert not regression.check(tmp_path, "base", "head", sample)
    with pytest.raises(ValueError):
        marketplace.root_trace(trace.replace("lib/Gone", "other/Gone"))


@pytest.mark.parametrize("message", ["lib.Gone extra", "lib.Gone PluginClassLoader(x) extra",
                                     "lib/Gone PluginClassLoader(x)", "lib.Gone PluginClassLoader("])
def test_loader_requires_exact_shape(message):
    trace = f"java.lang.ClassNotFoundException: {message}\n    at demo.Plugin.run(Plugin.kt:17)"
    sample = marketplace._diagnosis(trace, ("demo.",))
    assert not sample["frames"] and not sample["missing"]


@pytest.mark.parametrize("cause,missing", [("java.lang.IllegalStateException", ""),
                                            ("java.lang.IllegalStateException", "lib.Gone"),
                                            ("java.lang.NoClassDefFoundError", "")])
def test_invalid_single_frame_never_runs_gradle(tmp_path, runner, cause, missing):
    assert not regression.check(tmp_path, "base", "head", dict(EVIDENCE, cause=cause, missing=missing))
    assert not runner[0]


@pytest.mark.parametrize("side,code,xml", [
    ("base", 0, FAIL), ("base", 1, PASS), ("base", 1, FAIL.replace("lib/Gone", "lib/GoneMore")),
    ("base", 1, FAIL.replace("lib/Gone", "other").replace("Plugin.kt", "lib.Gone")),
    ("base", 1, FAIL.replace("Plugin.run", "Plugin.runner")),
    ("base", 1, FAIL.replace('type="java', 'type="other')),
    ("head", 1, PASS), ("head", 0, FAIL), ("head", 0, None), ("head", None, None),
    ("head", 0, "<broken"), ("head", 0, PASS.replace("reproduce", "other")),
    ("head", 0, PASS.replace("/>", "><skipped/></testcase>")),
    ("head", 0, PASS.replace('tests="1"', 'tests="0"')),
])
def test_reject(tmp_path, runner, side, code, xml):
    runner[1][side] = code, xml
    assert not regression.check(tmp_path, "base", "head", EVIDENCE)


def test_stale(tmp_path, runner, monkeypatch):
    snapshot = regression._snapshot

    def stale(repo, sha, root):
        snapshot(repo, sha, root)
        (root / "build/test-results/test").mkdir(parents=True)

    monkeypatch.setattr(regression, "_snapshot", stale)
    assert not regression.check(tmp_path, "base", "head", EVIDENCE)
    assert not runner[0]


@pytest.mark.parametrize("paths", [b"", (TEST + "\0src/test/java/Other.java\0").encode()])
def test_requires_one_added_test(tmp_path, runner, monkeypatch, paths):
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: paths)
    assert not regression.check(tmp_path, "base", "head", EVIDENCE)
    assert not runner[0]
