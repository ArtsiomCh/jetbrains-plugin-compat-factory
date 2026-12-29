from types import SimpleNamespace

import pytest

from factory import exception_sources, exceptions, publish


@pytest.mark.parametrize("path, data, expected", [
    ("gradle.properties", "# pluginVersion=5\npluginVersion = 1.2\nplatformVersion=263", {"1.2"}),
    ("gradle.properties", "version:1.0\npluginVersion = 1.1", {"1.0", "1.1"}),
    ("gradle.properties", "version:  \npluginVersion = ", set()),
    ("plugin.xml", "<idea-plugin><version/><version>  </version></idea-plugin>", set()),
    ("build.gradle.kts", 'version = "1"\n  version = "2"', {"1", "2"}),
    ("build.gradle.kts", 'version = "1"; version = "2" // conflicting', {"1", "2"}),
    ("gradle.properties", "text=continued\\\nversion=1.0\n!version=1.1", set()),
    ("plugin.xml", "<idea-plugin><!-- <version>1</version> --><version> 2 </version>"
                   "<other><version>3</version></other></idea-plugin>", {"2"}),
    ("plugin.xml", "<idea-plugin><version>1</version><version>2</version></idea-plugin>", {"1", "2"}),
    ("plugin.xml", "<!DOCTYPE idea-plugin><idea-plugin><version>1</version></idea-plugin>", set()),
    ("plugin.xml", "<idea-plugin><version>1</version>", set()),
])
def test_metadata_versions(path, data, expected):
    assert exceptions._metadata_versions(path, data) == expected


@pytest.mark.parametrize("script", ['version = "2" // release', '  version = "2"', 'version = "2";',
                                    'version /* plugin */ = /* release */ "2"'])
@pytest.mark.parametrize("property_version", ["", "3"])
def test_formatted_root_version(monkeypatch, script, property_version):
    current = exceptions._metadata_versions("build.gradle.kts", script)
    current.update(exceptions._metadata_versions("gradle.properties", "pluginVersion=" + property_version))
    monkeypatch.setattr(exceptions.subprocess, "check_output", lambda *a, **kw: b"b\0a\0update\0")
    monkeypatch.setattr(exceptions, "_history_versions", lambda *a: {"a": {"1"}, "b": current})
    ambiguous = set()
    result = exceptions._infer(".", "HEAD", set(), ambiguous)
    assert result == ({} if property_version else {"2": ("b", True)})
    assert ambiguous == ({"2", "3"} if property_version else set())


@pytest.mark.parametrize("script", [
    'version =\n "3.0"', 'version /* a\nb */ = /* c\nd */ "3.0"',
    'version\n = ("3.0")', 'version = ( /* outer /* nested */ */ (\n"3.0"))',
    'version = "3.0" + suffix', 'version = "3.0"\n.trim()',
])
def test_continued_version_conflicts_block_property_inference(monkeypatch, script):
    current = exceptions._metadata_versions("build.gradle.kts", script)
    current.update(exceptions._metadata_versions("gradle.properties", "pluginVersion=2.0"))
    monkeypatch.setattr(exceptions.subprocess, "check_output", lambda *a, **kw: b"b\0a\0update\0")
    monkeypatch.setattr(exceptions, "_history_versions", lambda *a: {"a": {"1.0"}, "b": current})
    ambiguous = set()
    assert not exceptions._infer(".", "HEAD", set(), ambiguous)
    assert ambiguous == {"2.0", "3.0"}


@pytest.mark.parametrize("rhs", ["pluginVersion", 'providers.gradleProperty("pluginVersion").get()'])
def test_version_property_reference_adds_no_literal(rhs):
    assert not exceptions._metadata_versions("build.gradle.kts", "version = " + rhs)


@pytest.mark.parametrize("prefix", ["if (publish)\n", "else\n", "project.\n", "if (publish) "])
def test_unsafe_root_assignment_cannot_prove_a_release(monkeypatch, prefix):
    current = exceptions._metadata_versions("build.gradle.kts", prefix + '  version = "2";')
    monkeypatch.setattr(exceptions.subprocess, "check_output", lambda *a, **kw: b"b\0a\0update\0")
    monkeypatch.setattr(exceptions, "_history_versions", lambda *a: {"a": {"1"}, "b": current})
    ambiguous = set()
    assert not exceptions._infer(".", "HEAD", set(), ambiguous)
    assert ambiguous == {"2"}


def test_batch_reads_each_metadata_blob_once(monkeypatch):
    blobs = {b"a": b"pluginVersion=1.0", b"b": b"pluginVersion=1.1",
             b"c": b"<idea-plugin><id>org.plugin</id></idea-plugin>"}

    def git(cmd, input, **kwargs):
        requests = input.splitlines()
        if "--batch-check" in cmd:
            ids = {b"a:gradle.properties": b"a", b"b:gradle.properties": b"b",
                   b"a:resources/META-INF/plugin.xml": b"c", b"b:resources/META-INF/plugin.xml": b"c"}
            return b"".join(ids[key] + b" blob 42\n" if key in ids else key + b" missing\n" for key in requests)
        assert sorted(requests) == sorted(blobs)
        return b"".join(oid + b" blob %d\n%s\n" % (len(blobs[oid]), blobs[oid]) for oid in requests)

    monkeypatch.setattr(exceptions.subprocess, "check_output", git)
    assert exceptions._history_versions(".", ["a", "b"]) == {"a": {"1.0"}, "b": {"1.1"}}


def test_duplicate_transition_stays_ambiguous_even_with_one_release_subject(monkeypatch):
    log = b"d\0c\0Release 2: update\0c\0b\0revert\0b\0a\0update\0"
    monkeypatch.setattr(exceptions.subprocess, "check_output", lambda *a, **kw: log)
    states = {"a": {"1"}, "b": {"2"}, "c": {"1"}, "d": {"2"}}
    monkeypatch.setattr(exceptions, "_history_versions", lambda *a: states)
    ambiguous = set()
    assert not exceptions._infer(".", "HEAD", {"1"}, ambiguous)
    assert ambiguous == {"2"}


def test_root_version_revert_and_conflicting_property_fallback(monkeypatch):
    log = b"d\0c\0update\0c\0b\0revert\0b\0a\0update\0a\0\0initial\0"
    monkeypatch.setattr(exceptions.subprocess, "check_output", lambda *a, **kw: log)
    conflict = exceptions._metadata_versions("build.gradle.kts", 'version = "3"\nversion = "4"')
    states = {"a": {"1"}, "b": {"2"}, "c": {"1"}, "d": conflict | {"5"}}
    monkeypatch.setattr(exceptions, "_history_versions", lambda *a: states)
    ambiguous = set()
    assert exceptions._infer(".", "HEAD", {"3"}, ambiguous) == {"2": ("b", True)}
    assert ambiguous == {"1", "4", "5"}


@pytest.mark.parametrize("subject", ["Release 1.2: update", "1.2: update", "1.2 release",
                                     "1.2 - update", "Update plugin"])
def test_history_requires_a_unique_transition(monkeypatch, subject):
    states = [{"1.0"}, {"1.2"}, {"1.2"}, {"1.3"}, {"1.4", "1.5"}, {"1.6"}, {"1.7"}, {"1.6"}]
    subjects = [subject, "Release 1.8: no change", "Release 1.30: conflict", "1.4", "", "", ""]
    log = "".join(f"{i}\0{i - 1}\0{msg}\0" for i, msg in enumerate(subjects, 1))
    monkeypatch.setattr(exceptions.subprocess, "check_output", lambda *a, **kw: log.encode())
    monkeypatch.setattr(exceptions, "_history_versions", lambda repo, ids: {i: states[int(i)] for i in ids})
    ambiguous = set()
    assert exceptions._infer(".", "HEAD", {"1.7"}, ambiguous) == {"1.2": ("1", True)}
    assert ambiguous == {"1.3", "1.4", "1.5", "1.6"}


def test_inventory_excludes_and_flags_unresolved_tags(monkeypatch):
    def git(cmd, **kwargs):
        if "for-each-ref" in cmd:
            return b"refs/tags/1.0\nrefs/tags/v1.0\nrefs/tags/v2.0\n"
        if "--batch-check" in cmd:
            return b"a commit 1\nb commit 1\nc commit 1\n"
        assert "--is-shallow-repository" in cmd
        return b"true"

    outputs, summary = {}, []
    monkeypatch.setenv("PLUGIN_REPO", "org/plugin")
    monkeypatch.setattr(exceptions.subprocess, "check_output", git)
    monkeypatch.setattr(exceptions, "source_packages", lambda repo: [])
    monkeypatch.setattr(exceptions, "github", lambda *args, **kwargs: [])
    monkeypatch.setattr(exceptions, "output", outputs.__setitem__)
    monkeypatch.setattr(exceptions, "summary", summary.append)
    exceptions.inventory()
    assert outputs["versions"] == ["2.0"] and outputs["ambiguous"] == ["1.0"]
    assert "1.0" in summary[0] and "2.0" not in summary[0]


def test_flat_package_inventory_excerpts_and_publish_guard(monkeypatch):
    monkeypatch.setattr(exception_sources, "_script_at", lambda *args: "")
    path = "src/org/example/Editor.java"
    paths = [path, "src/org/other/Editor.java", "src/test/java/org/example/Editor.java",
             "testData/Editor.java", "buildSrc/src/main/java/org/example/Editor.java",
             "src/test/resources/replay/src/main/java/org/example/Editor.java",
             "src/main/resources/demo/src/main/java/org/example/Editor.java",
             "module/src/main/resources/demo/src/main/kotlin/org/example/Editor.kt"]
    grep = "".join(f"HEAD:{p}\0package org.example;\n" for p in paths)
    monkeypatch.setattr(exception_sources.subprocess, "run",
                        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=grep.encode()))
    assert list(exception_sources.source_packages(".")) == [(path, "org.example")]
    frame = "org.example.Editor.load"

    def show(cmd, **kwargs):
        if "ls-tree" in cmd:
            return "\0".join(paths).encode()
        assert cmd[-1] == "HEAD:" + path
        return b"package org.example;\nclass Editor { public void load() {} }"

    monkeypatch.setattr(exceptions.subprocess, "check_output", show)
    assert frame in exceptions.excerpts(".", "HEAD", [frame], require_declaration=True)
    for changed in paths:
        raw = f":100644 100644 abc def M\0{changed}\0"
        monkeypatch.setattr(publish, "sh_stdout", lambda *a, **kw: raw)
        assert publish.exception_sources(".", "HEAD", "new") == (changed == path)


@pytest.mark.parametrize("name", ["gradle", "build", "tests", "out", "testData"])
def test_exclusions_stop_at_source_root(name):
    assert exception_sources.source_kind(f"{name}/src/main/java/org/example/A.java") is None
    assert exception_sources.source_kind(f"src/main/java/org/{name}/A.java") == "main"
    assert exception_sources.production_source(f"src/org/{name}/A.java", f"org.{name}")


def test_real_modules_and_packages_can_be_named_resources_or_demo():
    assert exception_sources.source_kind("resources/demo/src/main/java/org/resources/demo/A.java") == "main"


FLAT_BUILD = """
sourceSets {
    main {
        java.setSrcDirs(listOf("src"))
        resources.setSrcDirs(listOf("resources"))
    }
    test { java.setSrcDirs(listOf("tests")) }
}
"""


@pytest.mark.parametrize("build, root, allowed", [
    (FLAT_BUILD, "resources", False),
    (FLAT_BUILD, "resources2", True),
    (FLAT_BUILD, "module/resources", True),
    (FLAT_BUILD.replace('"resources"', '"assets", "./resources/"'), "resources", False),
    ("", "resources", True),
    ("/* " + FLAT_BUILD + " */", "resources", True),
    (FLAT_BUILD.replace("main {", "test {"), "resources", True),
])
def test_pinned_resource_boundaries(monkeypatch, build, root, allowed):
    path = root + "/demo/src/main/java/org/x/A.java"
    frame = "org.x.A.load"

    def script(repo, ref):
        assert ref == "base"
        return build

    def show(cmd, **kwargs):
        if "ls-tree" in cmd:
            return ("build.gradle.kts\0" + path).encode()
        assert allowed and cmd[-1] == "base:" + path
        return b"package org.x;\nclass A { public void load() {} }"

    monkeypatch.setattr(exception_sources, "_script_at", script)
    monkeypatch.setattr(exception_sources.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=0, stdout=f"base:{path}\0package org.x;\n".encode()))
    monkeypatch.setattr(exceptions.subprocess, "check_output", show)
    raw = f":100644 100644 abc def M\0{path}\0"
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **kw: raw)
    assert bool(list(exception_sources.source_packages(".", "base"))) is allowed
    assert bool(exceptions.excerpts(".", "base", [frame], require_declaration=True)) is allowed
    assert publish.exception_sources(".", "base", "head") is allowed


@pytest.mark.parametrize("build, path, allowed", [
    (FLAT_BUILD, "tests/CrashTest.java", True),
    (FLAT_BUILD, "tests/org/example/CrashTest.java", True),
    (FLAT_BUILD, "tests/org/example/CrashTest.kt", False),
    (FLAT_BUILD, "src/test/java/CrashTest.java", False),
    (FLAT_BUILD, "tests/../CrashTest.java", False),
    (FLAT_BUILD.replace('"tests"', '"elsewhere"'), "tests/CrashTest.java", False),
    (FLAT_BUILD.replace('"tests"', '"elsewhere"'), "src/test/java/CrashTest.java", False),
    ("/*" + FLAT_BUILD + "*/", "tests/CrashTest.java", False),
    ("", "src/test/java/CrashTest.java", True),
])
def test_pinned_test_layout(monkeypatch, build, path, allowed):
    def script(repo, base):
        assert base == "base"
        return build

    monkeypatch.setattr(exception_sources, "_script_at", script)
    source = "src/org/example/A.java" if build == FLAT_BUILD else "src/main/java/org/example/A.java"
    monkeypatch.setattr(publish, "source_packages", lambda *args: [(source, "org.example")])
    monkeypatch.setattr(exception_sources, "source_packages", publish.source_packages)
    production = f":100644 100644 abc def M\0{source}\0"
    test = f":000000 100644 000 def A\0{path}\0"
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **kw: production + test)
    assert publish.exception_sources(".", "base", "head") is allowed
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **kw: test)
    assert not publish.exception_sources(".", "base", "head")
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **kw: production + test.replace("100644", "120000"))
    assert not publish.exception_sources(".", "base", "head")


@pytest.mark.parametrize("build", [
    "", FLAT_BUILD.replace("setSrcDirs", "srcDirs"),
    FLAT_BUILD.replace('"src"', '"src", "generated"'),
    FLAT_BUILD.replace('"src"', '"src",'),
    FLAT_BUILD.replace('"tests"', '"tests", "other"'),
    FLAT_BUILD.replace('"tests"', '"tests",'),
    FLAT_BUILD.replace("test {", "if (enabled) test {"),
    "if (enabled) " + FLAT_BUILD,
    FLAT_BUILD + '\nsourceSets.test.java.srcDir("other")',
])
@pytest.mark.parametrize("path", ["src/test/java/CrashTest.java", "tests/CrashTest.java"])
def test_flat_base_refuses_unproven_test_roots(monkeypatch, build, path):
    source = "src/org/example/A.java"
    monkeypatch.setattr(exception_sources, "_script_at", lambda repo, base: build)
    monkeypatch.setattr(exception_sources, "source_packages", lambda *args: [(source, "org.example")])
    monkeypatch.setattr(publish, "source_packages", exception_sources.source_packages)
    raw = f":100644 100644 abc def M\0{source}\0:000000 100644 000 def A\0{path}\0"
    monkeypatch.setattr(publish, "sh_stdout", lambda *a, **kw: raw)
    assert not publish.exception_sources(".", "base", "head")
