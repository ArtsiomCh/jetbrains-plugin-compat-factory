from pathlib import Path

from factory import routes
from factory.repo_ops import (branch_of, bump_gradle_properties, commits_ahead, get_prop,
                              guard_checks, has_blocking, parse_verifier_reports, sh)

PROPS = """pluginGroup = com.example.plugin
pluginSinceBuild = 241
pluginUntilBuild = 252.*
platformVersion = 2024.1.7
"""


def test_branch_of():
    assert branch_of("253.28294.334") == 253
    assert branch_of("252.*") == 252


def test_bump_widens_until_build_only():
    text, notes = bump_gradle_properties(PROPS, 253)
    assert get_prop(text, "pluginUntilBuild") == "253.*"
    assert get_prop(text, "pluginSinceBuild") == "241"
    assert get_prop(text, "platformVersion") == "2024.1.7"
    assert notes == ["pluginUntilBuild 252.* -> 253.*"]


def test_bump_is_noop_when_already_covered_or_open_ended():
    assert bump_gradle_properties(PROPS, 252) == (PROPS, [])
    open_ended = PROPS.replace("pluginUntilBuild = 252.*", "pluginUntilBuild =")
    assert bump_gradle_properties(open_ended, 253) == (open_ended, [])


def test_bump_platform_version_optional():
    text, notes = bump_gradle_properties(PROPS, 253, platform_version="2025.3")
    assert get_prop(text, "platformVersion") == "2025.3"
    assert len(notes) == 2


def test_parse_verifier_reports(tmp_path: Path):
    d = tmp_path / "IU-253.28294.334" / "plugins" / "com.example" / "1.0"
    d.mkdir(parents=True)
    (d / "compatibility-problems.txt").write_text("Invocation of unresolved method Foo.bar()\n")
    (d / "deprecated-usages.txt").write_text("\n".join(f"Deprecated #{i}" for i in range(50)))
    (d / "verification-verdict.txt").write_text("1 compatibility problem")
    problems = parse_verifier_reports(tmp_path, max_lines=40)
    kinds = [p["kind"] for p in problems]
    assert kinds.count("compatibility") == 1
    assert kinds.count("deprecated") == 41          # 40 lines + "... 10 more"
    assert "verdict" not in " ".join(kinds)


def test_parse_verifier_reports_all_ides_and_blocking_kinds(tmp_path: Path):
    for ide in ("IU-253.28294.334", "IU-263.7307.200"):
        d = tmp_path / ide / "plugins" / "com.example" / "1.0"
        d.mkdir(parents=True)
        (d / "dependencies.txt").write_text("com.example:1.0\n+--- com.intellij:263 ◆\n", encoding="utf-8")
        (d / "telemetry.txt").write_text("Plugin ID: com.example\n")
    d = tmp_path / "IU-263.7307.200" / "plugins" / "com.example" / "1.0"
    (d / "invalid-plugin.txt").write_text("Invalid descriptor: <idea-version> ‘since-build’\n",
                                          encoding="utf-8")
    (d / "internal-api-kt-usages.txt").write_text("Internal Kotlin declaration Foo is used\n")
    problems = parse_verifier_reports(tmp_path)
    assert [(p["kind"], Path(p["source"]).parts[0]) for p in problems] == [
        ("internal", "IU-263.7307.200"), ("invalid-plugin", "IU-263.7307.200")]
    assert "‘since-build’" in problems[1]["text"]
    assert has_blocking(problems)


def test_commits_ahead(tmp_path: Path):
    def git(*args):
        sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True)
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    git("branch", "base")
    assert commits_ahead(tmp_path, "base") == 0
    git("commit", "-q", "--allow-empty", "-m", "bump")
    assert commits_ahead(tmp_path, "base") == 1


def test_guard_checks():
    diff = """diff --git a/gradle.properties b/gradle.properties
-pluginSinceBuild = 241
+pluginSinceBuild = 253
diff --git a/.github/workflows/build.yml b/.github/workflows/build.yml
+  foo: bar
diff --git a/src/test/kotlin/FooTest.kt b/src/test/kotlin/FooTest.kt
deleted file mode 100644
diff --git a/src/test/kotlin/BarTest.kt b/src/test/kotlin/BarTest.kt
+    @Disabled
"""
    issues = guard_checks(diff)
    assert any("since-build" in i for i in issues)
    assert any("CI config" in i for i in issues)
    assert any("deleted" in i for i in issues)
    assert any("disabled" in i for i in issues)
    assert guard_checks("diff --git a/src/main/A.kt b/src/main/A.kt\n+val x = 1\n") == []


def test_since_build_guard_allows_standalone_kotlin_comments_only():
    diff = """diff --git a/build.gradle.kts b/build.gradle.kts
+    // Keep compatibility with sinceBuild 233
diff --git a/src/A.kt b/src/A.kt
-// since-build 233
"""
    assert guard_checks(diff) == []
    for change in ('+sinceBuild = "241" // new minimum', '-sinceBuild.set("233")',
                   '+val x = 1 // sinceBuild', '+/* sinceBuild */'):
        assert any("since-build" in issue for issue in guard_checks(diff + change)), change
    assert guard_checks(diff + "+// sinceBuild and failureLevel") == [
        "Plugin Verifier failureLevel changed in src/A.kt"]


def test_since_build_guard_keeps_ambiguous_kotlin_comment_lines():
    for body in ('// */ sinceBuild = "241"', '// """; sinceBuild.set("241")',
                 '// ${sinceBuild.set("241")}', '// $sinceBuild'):
        for sign in "+-":
            diff = f"diff --git a/build.gradle.kts b/build.gradle.kts\n{sign}{body}"
            assert any("since-build" in issue for issue in guard_checks(diff)), diff


def test_since_build_guard_keeps_non_kotlin_and_mixed_rename_checks():
    for old, new in (("gradle.properties", "gradle.properties"), ("A.java", "A.kt"), ("A.kt", "A.java")):
        for sign in "+-":
            diff = f"diff --git a/{old} b/{new}\n{sign}// sinceBuild 233"
            assert any("since-build" in issue for issue in guard_checks(diff)), diff


def test_guard_checks_reject_added_build_output():
    issues = guard_checks("", [".kotlin/sessions/kotlin-compiler-1.salive", "src/A.kt", "sub/build/x.class"])
    assert issues == ["Build output or tool files added: .kotlin/sessions/kotlin-compiler-1.salive, sub/build/x.class"]
    many = guard_checks("", [f"build/{i}" for i in range(7)])[0]
    assert many.endswith("build/4 and 2 more") and "build/5" not in many
    # Only those directories: the wrapper, build scripts and a source package named like one stay allowed.
    assert guard_checks("", ["gradle/wrapper/gradle-wrapper.jar", "build.gradle.kts", "src/kotlin/A.kt",
                             "src/main/building/A.kt"]) == []


def test_protected_paths_in_any_case():
    from factory.repo_ops import protected_paths
    for path in (".Claude/settings.json", ".MCP.json", "claude.md", "CLAUDE.local.md", "sub/Agents.md",
                 ".Codex/config.toml", ".GitHub/workflows/x.yml",
                 ".claude", "sub/.Agents", ".github"):  # a symlink's path has no trailing slash
        assert protected_paths([path]), path
    assert protected_paths(["src/main/Claude.kt", "docs/claude-notes.md", "github/x.yml",
                            "src/testData/claude.md.expected", ".claude-notes/x", ".githubx"]) == []


def test_routes():
    ok = {"build_ok": True, "problems": [{"kind": "deprecated", "text": "", "source": ""}]}
    assert routes.after_verify(ok) == "review"
    assert routes.after_verify({**ok, "has_changes": True}) == "review"
    assert routes.after_verify({**ok, "has_changes": False}) == "no_changes"
    assert routes.after_verify({"build_ok": False, "problems": [], "has_changes": False}) == "fix"
    broken = {"build_ok": False, "problems": [], "attempts": 1}
    assert routes.after_verify(broken) == "fix"
    assert routes.after_verify({**broken, "attempts": 4}) == "fix"  # 5 by default
    assert routes.after_verify({**broken, "attempts": 5}) == "escalate"
    unverified = {"build_ok": True, "problems": [{"kind": "unverified", "text": "", "source": ""}]}
    assert routes.after_verify(unverified) == "escalate"  # attempts left, but none spent on it

    concern = {"n": 1, "reviewer": "codex:x", "kind": "correctness", "text": "c"}
    raised = {"review": {"reviews": [], "concerns": [concern]}, "attempts": 1, "answers": None}
    assert routes.after_review(raised) == "fix"                         # one attempt answers the round
    assert routes.after_review({**raised, "attempts": 5}) == "human_gate"  # none left: shown unanswered
    assert routes.after_review({**raised, "attempts": 5, "auto_gate": True}) == "open_pr"  # held as a draft
    approved = {"review": {"reviews": [], "concerns": []}, "auto_gate": True}
    assert routes.after_review(approved) == "open_pr"
    answered = {**raised, "answers": {"1": {"status": "declined", "text": "why"}}, "attempts": 2,
                "build_ok": True, "problems": []}
    assert routes.after_verify(answered) == "human_gate"                # no second round
    assert routes.after_verify({**answered, "build_ok": False}) == "fix"  # the answer broke the build
    assert routes.after_verify({**answered, "build_ok": False, "attempts": 5}) == "escalate"
    assert routes.open_concerns(answered) == [concern]
    assert routes.open_concerns({**answered, "answers": {"1": {"status": "fixed", "text": ""}}}) == []
    assert routes.open_concerns({**raised, "review": {"concerns": [{**concern, "kind": "tests"}]}}) == []
    # Charged attempts decide the budget; a state without them charges every launched one.
    assert routes.attempts_left({"attempts": 5, "charged_attempts": 4})
    assert not routes.attempts_left({"attempts": 5})

    assert routes.after_gate({"decision": {"action": "approve"}}) == "open_pr"
    assert routes.after_gate({"decision": {"action": "revise", "note": "x"}}) == "fix"
    assert routes.after_gate({"decision": {}}) == "done"
    assert routes.after_detect({"status": "already_handled"}) == "done"
