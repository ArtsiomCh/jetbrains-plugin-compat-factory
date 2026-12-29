from dataclasses import replace
import json
from pathlib import Path

import pytest
import yaml

from factory import agents, exceptions, hub, limits, marketplace, nodes, publish, repo_ops, routes
from factory.graph import Runner


FP = "a" * 64
BASE, HEAD = "b" * 40, "c" * 40
REPORT = dict(fingerprint=FP, build="IU-263.1", version="1.0", cause="java.lang.IllegalStateException",
              frames=["org.plugin.Editor.load", "org.plugin.Action.start"], missing="")
LIST = "plugins:\n  - repo: org/a\n    exceptions:\n      marketplace_id: 123\n  - repo: org/b\n"


def test_config_is_opt_in_and_preserves_compat_matrix():
    expected = hub.matrix(LIST.replace("    exceptions:\n      marketplace_id: 123\n", ""))
    assert hub.matrix(LIST) == expected
    assert hub.matrix(LIST, exceptions=True)["include"] == [dict(expected["include"][0], marketplace_id="123")]
    assert hub.matrix(LIST, "org/b", exceptions=True) == {"include": []}


@pytest.mark.parametrize("bad", ["false", "-1", "0", "1.1", "'123'", "123\n      token: x"])
def test_invalid_config(bad):
    with pytest.raises(hub.HubError):
        hub.matrix(LIST.replace("123", bad))


def test_private_tracking_advances_past_handled_and_previously_attempted_groups():
    rows = [dict(REPORT, fingerprint=n * 64, report=n * 64) for n in "abcd"]
    rows.append(dict(rows[1], report="f" * 64))
    groups = exceptions.clusters(rows)
    ledger = {}
    pick = lambda: exceptions.select(groups, ledger, {FP}, {"1.0"})
    assert pick()["fingerprint"] == "b" * 64
    assert ledger["b" * 64]["count"] == 2
    groups["b" * 64]["samples"][0]["reports"].append("1" * 64)
    assert [pick()["fingerprint"] for _ in range(3)] == [n * 64 for n in "cdb"]
    assert pick() is None
    assert "org.plugin" not in json.dumps(ledger)


def test_partial_poll_replaces_missing_selection_but_keeps_attempt_history():
    ledger = {}
    first = exceptions.clusters([dict(REPORT, report="1")])
    second = exceptions.clusters([dict(REPORT, fingerprint=HEAD, report="2")])
    assert exceptions.select(first, ledger, set(), {"1.0"})["fingerprint"] == FP
    previous = dict(ledger[FP])
    assert exceptions.select(second, ledger, set(), {"1.0"}, complete=False)["fingerprint"] == HEAD
    assert ledger[FP] == dict(previous, status="attempted")
    assert ledger[HEAD]["status"] == "selected"


def test_only_unseen_eligible_evidence_triggers_and_only_complete_polls_prune():
    first = dict(REPORT, report="1")
    ledger = {}

    def poll(*rows, complete=True):
        return exceptions.select(exceptions.clusters(rows), ledger, set(), {"1.0", "1.1"}, complete=complete)

    assert poll(first)["version"] == "1.0"
    unsupported = dict(first, report="2", build="PY-263.2")
    assert not poll(first, unsupported)
    second = dict(first, report="3", version="1.1", build="IU-263.2")
    assert poll(first, unsupported, second)["build"] == "IU-263.2"
    assert not poll(second, complete=False)
    assert ledger[FP]["attempted"] == ["1", "3"]
    assert not poll(complete=False) and ledger
    assert not poll(second) and ledger[FP]["attempted"] == ["3"]
    assert not poll() and not ledger


def test_hub_ledger_only_writes_private_counts_and_retries_on_manual_dispatch(monkeypatch, tmp_path):
    groups = exceptions.clusters([dict(REPORT, report="f" * 64)])
    for key, value in dict(GITHUB_REPOSITORY="private/hub", PLUGIN_REPO="org/plugin", MARKETPLACE_ID="1",
                           GROUPS_JSON=json.dumps(groups), HANDLED="[]", VERSIONS='["1.0"]', SKIPPED="0",
                           GITHUB_OUTPUT=str(tmp_path / "out"), GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
                           GITHUB_EVENT_NAME="schedule").items():
        monkeypatch.setenv(key, value)
    issues, writes = [], []

    def api(endpoint, method="GET", payload=None, **kwargs):
        assert endpoint.startswith("repos/private/hub/issues")
        if method == "GET":
            return issues
        writes.append(method)
        assert REPORT["cause"] not in payload["body"] and "org.plugin" not in payload["body"]
        if method == "POST":
            issues.append(dict(payload, number=42))
        else:
            issues[0].update(payload)

    monkeypatch.setattr(exceptions, "github", api)
    exceptions.track()
    exceptions.track()
    assert writes == ["POST", "PATCH"]
    assert json.loads(issues[0]["body"])[FP]["status"] == "attempted"
    assert "attempted" in (tmp_path / "summary").read_text(encoding="utf-8")
    monkeypatch.setenv("SKIPPED", "3")
    monkeypatch.setenv("GROUPS_JSON", "{}")
    exceptions.track()
    assert writes == ["POST", "PATCH"]
    assert "missing or malformed" in (tmp_path / "summary").read_text(encoding="utf-8")
    monkeypatch.setenv("SKIPPED", "0")
    monkeypatch.setenv("GROUPS_JSON", json.dumps(groups))
    assert (tmp_path / "out").read_text().count("exception=") == 1
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    exceptions.track()
    assert writes == ["POST", "PATCH", "PATCH"]
    monkeypatch.setenv("HANDLED", json.dumps([FP]))
    exceptions.track()
    assert (tmp_path / "out").read_text().count("exception=") == 2
    assert json.loads(issues[0]["body"])[FP]["status"] == "PR"


@pytest.mark.parametrize("change", [dict(frames=[]), dict(frames=REPORT["frames"][:1]),
                                    dict(version="2.0"), dict(build="263"),
                                    dict(cause="java.lang.ClassNotFoundException")])
def test_insufficient_evidence_stays_private(change):
    ledger = {}
    assert not exceptions.select(exceptions.clusters([dict(REPORT, report="e" * 64, **change)]),
                                 ledger, set(), {"1.0"})
    assert ledger[FP]["status"] == "insufficient evidence"


def test_detect_requires_unique_tag_and_no_prior_pr(monkeypatch):
    monkeypatch.setattr(exceptions, "release_version", lambda product, build: {("IIU", "263.1"): "2026.3"}[product, build])
    monkeypatch.setattr(exceptions, "excerpts", lambda *args, **kwargs: {"org.plugin.Editor.load": "fun load() {}"})
    monkeypatch.setattr(exceptions, "releases", lambda repo: {"1.0": (BASE, False)})
    monkeypatch.setattr(repo_ops, "branch_prs", lambda *args: [])
    fp = marketplace.fingerprint(REPORT["cause"], "", REPORT["frames"])
    sample = dict(REPORT, fingerprint=fp)
    detected = nodes._detect({"exception": sample, "repo_path": "."})
    assert detected["branch"] == "exception/" + fp
    assert detected["exception"]["affected_sha"] == BASE
    assert detected["target_build"] == "263.1"
    assert nodes.target_ide(detected) == "2026.3"
    monkeypatch.setattr(exceptions, "release_version", lambda *args: None)
    assert nodes.target_ide(exceptions.detect(sample, ".")) == "263.1"
    for prompt in (agents.build_fix_prompt(detected), agents._review_prompt("diff", detected)):
        assert BASE in prompt and REPORT["frames"][0] in prompt
        assert "src/main/kotlin" in prompt and "buildSrc" in prompt
    monkeypatch.setattr(repo_ops, "branch_prs", lambda *args: [{"state": "CLOSED"}])
    monkeypatch.setattr(exceptions, "summary", lambda text: None)
    handled = exceptions.detect(sample, ".")
    assert routes.after_detect(handled) == "done"
    assert handled["history"] == ["No investigation. A PR already exists."]
    monkeypatch.setattr(exceptions, "releases", lambda repo: {})
    missing = exceptions.detect(sample, ".")
    assert routes.after_detect(missing) == "done"
    assert missing["history"] == ["Missing or ambiguous release. Diagnosis only."]
    with pytest.raises(repo_ops.SetupError):
        exceptions.detect(REPORT, ".")


def test_clean_baseline_still_investigates_without_bumping_or_tagging():
    state = dict(exception=REPORT, build_ok=True, has_changes=False, problems=[], attempts=0)
    assert routes.after_verify(state) == "fix"
    assert routes.after_verify(dict(state, attempts=1)) == "diagnosis"
    assert routes.after_verify(dict(state, build_ok=False)) == "diagnosis"
    assert routes.after_verify(dict(state, attempts=1, has_changes=True)) == "review"


@pytest.mark.parametrize("terminal", ["pause", "no_changes", "escalate", "hand_over", "agent_unavailable"])
def test_never_writes_on_other_terminal_routes(terminal, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    runner = Runner(dict(exception=REPORT), step=terminal)
    runner.run()
    assert runner.state["status"] == "diagnosis"


@pytest.fixture
def candidate(monkeypatch):
    monkeypatch.setattr(publish, "resource_roots", lambda *args: ())
    record = dict(state=dict(exception=REPORT, run_id="a" * 32, target_build="263.1"), base="main",
                  branch="exception/" + FP, base_sha=BASE, branch_sha="", verify_only=False)
    intent = publish.Intent("pr", "wt", "done", sha=HEAD, branch=record["branch"], base="main", attempts=1,
                            body="private", title="private", op="a" * 32, pinned_base=BASE, limits=limits.initial())
    monkeypatch.setattr(publish, "_import", lambda *args: HEAD)
    monkeypatch.setattr(publish, "check_exception_commit", lambda *args: None)
    monkeypatch.setattr(publish, "sh", lambda *args, **kwargs: (0, ""))
    monkeypatch.setattr(publish, "sh_stdout", lambda cmd, **kwargs:
                        (f":100644 100644 {BASE} {HEAD} M\0" if "--raw" in cmd else "") +
                        "src/main/kotlin/org/plugin/Editor.kt\0")
    monkeypatch.setattr(publish, "ready_issues", lambda *args: [])
    return intent, record


@pytest.mark.parametrize("change", [dict(kind="tag"), dict(kind="hand_over"), dict(kind="resumed"),
                                    dict(branch="compat/263.1"), dict(branch="exception/" + "f" * 64),
                                    dict(label="paused"), dict(cleanup=True), dict(pinned_base=HEAD)])
def test_cross_mode_writes_refused(candidate, change):
    intent, record = candidate
    with pytest.raises(publish.Refused):
        publish.checked(replace(intent, **change), record, Path("."), Path("bundle"))
    with pytest.raises(publish.Refused):
        publish.checked(intent, dict(record, state={"run_id": intent.op}), Path("."), Path("bundle"))


def test_publish_rebuilds_text_and_requires_matching_receipt_and_review(candidate, monkeypatch):
    intent, record = candidate
    receipt = publish.regression_receipt(record, HEAD)
    for proof in ("", receipt.replace(HEAD, BASE), receipt.replace(BASE, HEAD), receipt.replace(FP, "e" * 64), receipt):
        monkeypatch.setenv("FACTORY_REGRESSION", proof)
        out, _ = publish.checked(intent, record, Path("."), Path("bundle"))
        assert out.draft == (proof != receipt)
        assert "private" not in out.title + out.body
        assert publish._initial_pr(out).body == out.body
    held = replace(intent, draft=True, held=True, limits=dict(intent.limits, hold=True))
    assert publish.checked(held, record, Path("."), Path("bundle"))[0].draft


def test_exception_drafts_enforce_guards_and_never_bump(candidate, monkeypatch):
    intent, record = candidate
    monkeypatch.setattr(publish, "sh_stdout", lambda *args, **kwargs: "src/main/kotlin/A.kt\0gradle.properties\0")
    with pytest.raises(publish.Refused):
        publish.checked(replace(intent, draft=True), record, Path("."), Path("bundle"))


def test_inferred_release_stays_draft_even_with_matching_receipt(candidate, monkeypatch):
    intent, record = candidate
    record["state"]["exception"] = dict(REPORT, inferred=True)
    monkeypatch.setenv("FACTORY_REGRESSION", publish.regression_receipt(record, HEAD))
    out, _ = publish.checked(intent, record, Path("."), Path("bundle"))
    assert out.draft and out.held and "inferred" not in out.body


@pytest.mark.parametrize("path", ["gradle.properties", "buildSrc/src/main/java/A.java", "src/test/kotlin/Test.kt"])
def test_non_source_or_test_only_changes_end_in_private_diagnosis(monkeypatch, path):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(nodes, "head_sha", lambda wt: HEAD)
    monkeypatch.setattr(publish, "sh_stdout", lambda *args, **kwargs: f":100644 100644 {BASE} {HEAD} M\0{path}\0")
    state = dict(exception=REPORT, intent_file="intent", review_trusted=True, review={"reviews": [{}]},
                 build_ok=True, has_changes=True, problems=[], verified_sha=HEAD, worktree="wt", pinned_base=BASE)
    assert nodes.open_pr(state)["status"] == "diagnosis"


@pytest.mark.parametrize("body", [
    '/* outer\n/* nested */\nversion = "1.2"\n*/',
    'val example = """\nversion = "1.2"\n"""',
    'ideaVersion {\nversion = "1.2"\n}',
    'configure(\nversion = "1.2"\n)',
    'if (publish)\nversion = "1.2"',
    'if (\nready(checks[0]) && (publish || force)\n)\nversion = "1.2"',
    'while /* condition */\n(ready(checks[0])) // body follows\n/* body */\nversion = "1.2"',
    'for (\nitem in items()\n)\nversion = "1.2"',
    'else\nversion = "1.2"',
    'otherProject.\nversion = "1.2"',
    'version = "1.2"\n  version = "1.3"',
    'version = "1.2"\nproject.version = computed',
    'version = "1.2"\n/* unfinished',
])
def test_release_requires_one_root_literal(body):
    assert exceptions._root_version(body) is None


def test_release_ignores_commented_and_quoted_examples():
    assert exceptions._root_version('/* { */\nversion = "1.2"\nval example = """\nversion = "1.3"\n}"""') == "1.2"


def test_release_accepts_root_literal_after_unrelated_call():
    body = 'configure(\nif (ready()) "enabled" else "disabled"\n)\n/* release */\nversion = "1.2"'
    assert exceptions._root_version(body) == "1.2"


@pytest.mark.parametrize("frame, body, found", [
    ("Editor.load", "class Editor {} class Other { fun load() {} }", False),
    ("Editor.load", "class Editor { class Other { fun load() {} } }", False),
    ("Editor.load", "class Editor { /* fun load() {} */ }", False),
    ("Editor.load", 'class Editor { val sample = """fun load() {}""" }', False),
    ("Editor.load", "class Editor { fun load() {} fun load(i: Int) {} }", False),
    ("Editor$Nested.load", "class Editor { fun load() {} }", False),
    ("Editor$Nested.load", "class Other { class Nested { fun load() {} } }", False),
    ("Editor$Nested.load", "class Editor { class Nested { fun load() {} } }", True),
    ("Editor.<init>", "class Other { constructor() {} }", False),
    ("Editor.<init>", "class Editor { class Other constructor() }", False),
    ("Editor.<init>", "class Editor(val name: String)", True),
    ("Editor.<clinit>", "class Other { companion object {} }", False),
    ("Editor.<clinit>", "class Editor { companion object {} }", True),
    ("Editor.load", "class Other { fun load() {} }\nclass Editor { fun load() {} }", True),
])
def test_strict_excerpt_requires_unique_owner(monkeypatch, frame, body, found):
    path = "src/main/kotlin/org/plugin/Editor.kt"
    content = "package org.plugin\n" + body
    monkeypatch.setattr(exceptions.subprocess, "check_output",
                        lambda cmd, **kwargs: (path if "ls-tree" in cmd else content).encode())
    frames = ["org.plugin." + frame]
    assert bool(exceptions.excerpts(".", HEAD, frames, require_declaration=True)) == found


@pytest.mark.parametrize("method, member", [
    ("load", "private void load() {}"),
    ("<init>", "public Editor() {}"),
    ("<clinit>", "static {}"),
])
def test_strict_java_owner(method, member):
    def locate(body):
        return exceptions._owned_declaration("package org.plugin;\n" + body, "org.plugin.Editor", method, "Editor.java")

    assert locate("class Editor { " + member + " }") == 1
    assert locate("class Editor {} class Other { " + member + " }") is None


@pytest.mark.parametrize("frame, declaration, extension", [
    ("Editor.load", "private void load() {}", "java"),
    ("Editor.<init>", "public Editor() {}", "java"),
    ("Editor.<init>", "class Editor(val text: String)", "kt"),
    ("Editor.access$load", "private fun load() {}", "kt"),
    ("Editor.load$default", "fun load(arg: Int = 1) {}", "kt"),
    ("Editor.load$lambda$0", "fun load() {}", "kt"),
    ("Editor.load$lambda$0$lambda$1", "fun load() {}", "kt"),
    ("Editor$load$1.invokeSuspend", "suspend fun load() {}", "kt"),
    ("EditorKt.load", "fun String.load() {}", "kt"),
])
def test_source_declaration_precedes_calls_and_imports(monkeypatch, frame, declaration, extension):
    path = f"src/main/java/org/plugin/Editor.{extension}"
    frame = "org.plugin." + frame
    content = ("package org.plugin\nimport other.load\nclass Other {\nfun preload() {}\n"
               "return load();\nelse load();\ndo load();\nassert load();\ncase load():\nload();\n"
               + "// filler\n" * 50 + declaration)
    monkeypatch.setattr(exceptions.subprocess, "check_output",
                        lambda cmd, **kwargs: (path if "ls-tree" in cmd else content).encode())
    snippet = exceptions.excerpts(".", HEAD, [frame])[frame]
    assert declaration in snippet and "Unanchored" not in snippet
    content = "package org.plugin\nimport other.load\nfun preload() {}\nload();\n" + "x" * 5000
    snippet = exceptions.excerpts(".", BASE, [frame])[frame]
    assert snippet.startswith("Unanchored") and len(snippet) <= 2500


def test_private_claims_are_escaped_redacted_and_bounded(monkeypatch, tmp_path):
    secret = "test-secret-" * 3
    monkeypatch.setenv("TEST_TOKEN", secret)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    claim = "why\n</pre><img src=x> " + secret + "x" * 5000 + "outside-limit"
    state = dict(exception=dict(REPORT, rationale=claim), coder_notes=claim,
                 review=dict(concerns=[dict(n=1, kind="tests", reviewer="r", text=claim)]))
    prompt = agents._review_prompt("diff", state)
    nodes.diagnosis(state)
    summary = (tmp_path / "summary").read_text(encoding="utf-8")
    assert "Untrusted coder claims" in prompt and "why" in prompt
    assert "Review concerns" in summary and "&lt;img" in summary and "<img" not in summary
    assert secret not in prompt + summary and "outside-limit" not in prompt + summary


def test_jobs_are_isolated_and_serialized():
    root = Path(__file__).parents[1] / ".github/workflows"
    jobs = lambda name: yaml.safe_load((root / (name + ".yml")).read_text(encoding="utf-8"))["jobs"]
    hub_jobs, wrapper, plugin = map(jobs, ("compat-factory", "exceptions", "compat-plugin"))
    task = hub_jobs["exceptions"]
    assert task["needs"] == ["plugins", "run", "evaluate"]
    assert task["strategy"]["max-parallel"] == 1
    assert task["uses"].endswith("/exceptions.yml@" + hub_jobs["plugins"]["env"]["FACTORY_SHA"])
    assert wrapper["retrieve"]["environment"]["name"] == "factory-marketplace"
    assert [job for job in wrapper if "MARKETPLACE_TOKEN" in str(wrapper[job])] == ["retrieve"]
    assert "secrets.APP" not in str(wrapper["retrieve"]) and "secrets.CODEX" not in str(wrapper["retrieve"])
    assert "MARKETPLACE_TOKEN" not in str(plugin)
    assert wrapper["track"]["permissions"]["issues"] == "write"
    assert "needs.retrieve.outputs.skipped" in str(wrapper["track"])
    assert wrapper["investigate"]["uses"] == "./.github/workflows/compat-plugin.yml"
    assert plugin["regression"]["permissions"] == {}
    assert "secrets." not in str(plugin["regression"]) and "environment" not in plugin["regression"]
    assert "needs.regression.result == 'success'" in str(plugin["publish"])
