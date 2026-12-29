from pathlib import Path

import pytest

from factory import gradle_bound, nodes, publish
from factory.repo_ops import SetupError


BUILD = '''val sample = """
untilBuild = "231.*"
"""
/* /* nested */ untilBuild = "232.*" */
intellijPlatform {
    pluginConfiguration {
        ideaVersion {
            sinceBuild = "252"
            untilBuild = "263.*" // keep this
        }
    }
    pluginVerification {
        // untilBuild 263.*
        ides { create(IntelliJPlatformType.IntellijIdeaUltimate, "263-EAP-SNAPSHOT") }
    }
}
'''
RAISED = BUILD.replace('"263.*"', '"271.*"')


def test_direct_setter_is_widened_and_rechecked(monkeypatch):
    script = BUILD.replace('untilBuild = "263.*"', 'untilBuild.set("263.*")')
    raised, notes = gradle_bound.bump_script(script, 271)
    assert raised == script.replace('set("263.*")', 'set("271.*")')
    assert notes == ["untilBuild 263.* -> 271.*"]
    monkeypatch.setattr(gradle_bound, "_script_at", lambda repo, ref: script if ref == "base" else raised)
    assert publish.require_bound("repo", "base", "head", "271.42") == 263


@pytest.mark.parametrize("gap", ["\n", " // comment\n", "\n/* comment */\n// line\n"])
def test_chained_literal_is_rejected_at_bump_and_publish(monkeypatch, gap):
    script = RAISED.replace('"271.*"', '"271.*"' + gap + '.replace("271", "263")')
    with pytest.raises(SetupError, match="untilBuild"):
        gradle_bound.bump_script(script, 272)
    monkeypatch.setattr(gradle_bound, "_script_at", lambda repo, ref: BUILD if ref == "base" else script)
    with pytest.raises(publish.Refused, match="untilBuild"):
        publish.require_bound("repo", "base", "head", "271.42")


def test_literal_bump_only_changes_the_upper_branch(tmp_path, monkeypatch):
    script = tmp_path / "build.gradle.kts"
    script.write_bytes(BUILD.replace("\n", "\r\n").encode())
    commits = []
    monkeypatch.setattr(nodes, "commit_all", lambda wt, msg: commits.append(msg) or True)
    state = dict(worktree=tmp_path, target_build="271.42", target_version="2027.1")
    nodes.bump_versions(state)
    assert script.read_bytes() == RAISED.replace("\n", "\r\n").encode()
    assert len(commits) == 1 and "untilBuild 263.* -> 271.*" in commits[0]
    monkeypatch.setattr(Path, "write_bytes", lambda *args: pytest.fail("no-op write"))
    nodes.bump_versions(state)
    nodes.bump_versions(dict(state, target_build="263.42"))
    assert len(commits) == 1


@pytest.mark.parametrize("replacement", [
    'untilBuild = "263.*"\n            untilBuild.set(provider { null })',
    'untilBuild = "263.*" + suffix',
    'if (flag) { \n            untilBuild = "263.*"\n            }',
    'if (flag)\n            untilBuild = "263.*"',
    'untilBuild = /* generated */ "263.*"',
    'untilBuild = "263.12"',
])
def test_ambiguous_or_unsupported_literal_stops_before_edits(tmp_path, replacement):
    script = tmp_path / "build.gradle.kts"
    text = BUILD.replace('untilBuild = "263.*"', replacement)
    script.write_text(text)
    props = tmp_path / "gradle.properties"
    props.write_text("pluginUntilBuild = 263.*")
    with pytest.raises(SetupError, match="untilBuild"):
        nodes.bump_versions(dict(worktree=tmp_path, target_build="271.42"))
    assert script.read_text() == text and props.read_text() == "pluginUntilBuild = 263.*"


@pytest.mark.parametrize("expression", [
    '(untilBuild).set("263.*")', '(untilBuild) = "263.*"',
    '= ("263.*")', '.set(("263.*"))', '.value("263.*")', '.convention("263.*")',
    '= providers.provider { "263.*" }', '.set(provider {\n "263.*"\n })',
    '= if (ready(flag))\n "263.*" else fallback',
    '= if (flag) fallback\n else "263.*"',
    '= if (flag) fallback else\n "263.*"',
    '= if (flag)\n fallback\n else /* comment */\n if (other)\n "263.*" else null',
    '.convention(providers.gradleProperty("pluginUntilBuild")\n.orElse("263.*"))',
])
def test_unsupported_numeric_expressions_stop_bump_and_publication(monkeypatch, expression):
    script = BUILD.replace('untilBuild = "263.*"', expression if expression.startswith("(") else 'untilBuild' + expression)
    with pytest.raises(SetupError, match="untilBuild"):
        gradle_bound.bump_script(script, 271)
    for before, after in [(script, RAISED), (BUILD, script), ("", script)]:
        monkeypatch.setattr(gradle_bound, "_script_at", lambda repo, ref: before if ref == "base" else after)
        with pytest.raises(publish.Refused, match="untilBuild"):
            publish.require_bound("repo", "base", "head", "271.42")


@pytest.mark.parametrize("value", ['providers.gradleProperty("pluginUntilBuild")', "provider { null }",
                                  'if (ready(flag))\n prop\n else\n fallback\n sinceBuild = "252"',
                                  'providers.gradleProperty("pluginUntilBuild")\n sinceBuild = "252"',
                                  'provider { /* "263.*" */ null } // "263.*"\n sinceBuild = "252"'])
def test_nonliteral_build_is_unchanged(value):
    text = BUILD.replace('"263.*"', value)
    assert gradle_bound.bump_script(text, 271) == (text, [])


def test_exception_skips_all_version_edits(tmp_path, monkeypatch):
    (tmp_path / "gradle.properties").write_text("pluginUntilBuild = 263.*")
    (tmp_path / "build.gradle.kts").write_text(BUILD)
    monkeypatch.setattr(Path, "write_bytes", lambda *args: pytest.fail("exception changed versions"))
    nodes.bump_versions(dict(worktree=tmp_path, target_build="271.42", exception={"fingerprint": "x"}))


def test_literal_only_bump_is_deterministic(monkeypatch):
    monkeypatch.setattr(nodes, "sh", lambda *a, **kw: (0, BUILD))
    outputs = {"diff": "build.gradle.kts\n", "merge-base": "base", "show": RAISED}
    monkeypatch.setattr(nodes, "sh_stdout", lambda cmd, **kw: "" if "--summary" in cmd else outputs[cmd[1]])
    state = dict(worktree="wt", target_build="271.42")
    assert nodes._is_factory_bump(state, "base")
    outputs["show"] += "otherChange()\n"
    assert not nodes._is_factory_bump(state, "base")


@pytest.mark.parametrize("after", ["", BUILD, RAISED.replace('"271.*"', "provider { null }"),
                                  RAISED.replace("271.*", "272.*")])
def test_publication_rechecks_exact_finite_bound(monkeypatch, after):
    monkeypatch.setattr(gradle_bound, "_script_at", lambda repo, ref: BUILD if ref == "base" else after)
    with pytest.raises(publish.Refused, match="finite untilBuild"):
        publish.require_bound("repo", "base", "head", "271.42")
    with pytest.raises(publish.Refused, match="finite untilBuild"):
        publish.require_bound("repo", "base", "base", "271.42")
    assert publish.require_bound("repo", "base", "base", "263.42")


@pytest.mark.parametrize("kind", ["pr", "resumed"])
@pytest.mark.parametrize("changed", [{"verified_sha": "other"}, {"verified_sha": None}, {"build_ok": False},
                                     {"problems": [{"kind": "unverified"}]}])
def test_failed_or_stale_increase_only_records_a_human_draft(tmp_path, monkeypatch, kind, changed):
    head = "c" * 40
    monkeypatch.setattr(gradle_bound, "_script_at", lambda repo, ref: RAISED if ref == head else BUILD)
    state = dict(target_build="271.42", pinned_base="base", build_ok=True, verified_sha=head, problems=[],
                 intent_file=tmp_path / "intent.json")
    intent = publish.Intent(kind, str(tmp_path), "done", sha=head, ready=kind == "resumed", branch="compat/271.42",
                            number=1, lease="a" * 40, op="a" * 32, base="main")
    nodes.publish_intent({**state, **changed}, intent, {})
    recorded = publish.load(state["intent_file"])
    assert recorded.title.startswith("[needs human]") and "Unverified" in recorded.body
    assert not publish.is_ready(recorded) and publish.status(recorded) == "escalated"
    assert not recorded.evidence and not recorded.held


@pytest.mark.parametrize("kind", ["pr", "resumed", "tag"])
def test_unchanged_bound_allows_normal_drafts_only_without_verification(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(gradle_bound, "_script_at", lambda *_: BUILD)
    state = dict(target_build="263.42", pinned_base="base")
    intent = publish.Intent(kind, str(tmp_path), "done", sha="head", ready=kind == "resumed")
    with pytest.raises(publish.Refused, match="verification"):
        nodes._bound_intent(state, intent)
    if kind != "tag":
        draft = publish.Intent(kind, str(tmp_path), "done", sha="head", draft=True, title="[paused] existing")
        assert nodes._bound_intent(state, draft) is draft


@pytest.mark.parametrize("change", [{"isDraft": False}, {"title": "ready"}, {"body": "not marked"}, {}])
def test_existing_draft_must_match_the_warning_and_be_a_draft(monkeypatch, change):
    intent = publish.Intent("pr", "wt", "done", sha="a" * 40, base="main", branch="compat/271.42",
                            draft=True, title="[needs human] increase", body="Unverified")
    pr = dict(number=1, state="OPEN", isDraft=True, headRefName=intent.branch, headRefOid=intent.sha,
              baseRefName=intent.base, url="url", title=intent.title, body=intent.body)
    monkeypatch.setattr(publish, "head_prs", lambda *_: [pr])
    monkeypatch.setattr(publish, "pr_view", lambda *_: {**pr, **change})
    monkeypatch.setattr(publish, "sh", lambda *_a, **_kw: pytest.fail("unexpected push"))
    if change:
        with pytest.raises(publish.Refused, match="Draft PR"):
            publish.execute(intent)
    else:
        assert publish.execute(intent)["status"] == "escalated"


@pytest.mark.parametrize("increased", [True, False])
@pytest.mark.parametrize("resumed", [True, False])
def test_pause_transfers_only_an_unverified_increase_to_a_human(tmp_path, monkeypatch, increased, resumed):
    head = "c" * 40
    monkeypatch.setattr(nodes, "head_sha", lambda *_: head)
    monkeypatch.setattr(gradle_bound, "_script_at", lambda _, ref: RAISED if ref == head or not increased else BUILD)
    state = dict(worktree=str(tmp_path), target_build="271.42", target_version="2027.1", pinned_base="a" * 40,
                 branch="compat/271.42", run_id="b" * 32, intent_file=str(tmp_path / "intent.json"),
                 out_of_time=True, work_to_ship=True)
    if resumed:
        state["resume"] = dict(number=1, url="url", head="d" * 40)
    nodes.pause(state)
    intent = publish.load(state["intent_file"])
    assert not publish.is_ready(intent)
    if increased:
        assert publish.status(intent) == "escalated"
        assert intent.title.startswith("[needs human]") and "Unverified" in intent.body
        assert "Paused:" not in intent.body and "compat-factory-state" not in intent.body
        assert not intent.label and intent.block is None
    else:
        assert publish.status(intent) == ("still_paused" if resumed else "paused")
        assert intent.title.startswith("[paused]")


def test_unverified_increase_creates_a_real_draft(tmp_path, monkeypatch):
    head = "c" * 40
    monkeypatch.setattr(gradle_bound, "_script_at", lambda _, ref: RAISED if ref == head else BUILD)
    monkeypatch.setattr(publish, "head_prs", lambda *_: [])
    monkeypatch.setattr(publish, "sh", lambda *a, **kw: None)
    monkeypatch.setattr(publish, "gh_env", lambda *_: {})
    calls = []
    monkeypatch.setattr(publish, "sh_stdout", lambda cmd, **kw: calls.append(cmd) or "https://github.com/a/b/pull/1")
    intent = publish.Intent("pr", str(tmp_path), "done", sha=head, branch="compat/271.42", base="main")
    result = nodes.publish_intent(dict(target_build="271.42", pinned_base="base"), intent, {}, lease="")
    assert result["status"] == "escalated" and len(calls) == 1
    assert "--draft" in calls[0] and calls[0][calls[0].index("--title") + 1].startswith("[needs human]")


def test_checked_tag_must_be_covered_by_prepared_base(tmp_path, monkeypatch):
    monkeypatch.setattr(gradle_bound, "_script_at", lambda *_: BUILD)
    run_id = "a" * 32
    record = dict(verify_only=False, state=dict(run_id=run_id, target_build="271.42"),
                  base_sha="base", branch="compat/271.42")
    intent = publish.Intent("tag", str(tmp_path), "done", sha="base", op=run_id,
                            tag=publish.checked_tag("271.42"))
    with pytest.raises(publish.Refused, match="finite untilBuild"):
        publish.checked(intent, record, tmp_path, None)


def test_verified_bump_records_a_pr_for_human_merge(tmp_path, monkeypatch):
    head = "c" * 40
    monkeypatch.setattr(gradle_bound, "_script_at", lambda repo, ref: RAISED if ref == head else BUILD)
    monkeypatch.setattr(nodes, "head_sha", lambda *_: head)
    path = tmp_path / "intent.json"
    state = dict(worktree=str(tmp_path), branch="compat/271.42", target_version="2027.1",
                 target_build="271.42", pinned_base="b" * 40, build_ok=True, verified_sha=head,
                 problems=[], intent_file=str(path), run_id="a" * 32, auto_gate=True)
    nodes.open_pr(state)
    intent = publish.load(path)
    assert intent.kind == "pr" and intent.sha == head and not intent.draft
