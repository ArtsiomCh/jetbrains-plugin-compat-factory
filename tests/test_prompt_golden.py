"""The agents' prompts, rendered for fixed states and compared byte for byte with tests/golden/.
UPDATE_GOLDENS=1 rewrites the files; their diff is exactly what the agents will read differently."""
import os
from pathlib import Path

import pytest

from factory import agents

GOLDEN = Path(__file__).parent / "golden"
MSG, NOTES = ".factory-commit-msg-0123456789ab", ".factory-notes-0123456789ab.md"
SOURCES = {"263.7307.200, target": "/cache/263", "253.28294.334, oldest supported": "/cache/253"}
DIFF = "diff --git a/src/Foo.kt b/src/Foo.kt\n-    old()\n+    bar()"
COMMITS = "commit abc1234\nReplace old() in Foo\n\nFoo.update runs on a pooled thread under a read lock."


def _src(ide: str, kind: str = "deprecated-usages") -> str:
    return f"{ide}/plugins/p/1/{kind}.txt"


BLOCKING = [{"kind": "compatibility", "text": "Method EditorTabTitleProvider.getEditorTabTitle(Project, VirtualFile) "
             "is not found", "source": _src("IU-233.15619.7", "compatibility-problems")},
            {"kind": "build", "text": "e: Foo.kt:12 Unresolved reference: bar", "source": "gradle"}]


def _compat():
    return {"target_version": "2026.3", "target_build": "263.7307.200", "base_branch": "main",
            "problems": BLOCKING, "start_problems": BLOCKING, "platform_sources": SOURCES,
            "coder_notes": "From attempt 1:\n- Foo.kt:12 runs on the EDT (Foo.kt:30 caller)",
            "review": {"concerns": ["Foo.kt:12 drops the null check a caller relies on"]},
            "decision": {"action": "revise", "note": "keep the old overload for 233"}}


def _cleanup(tmp_path):
    for ide in ("IU-233.1", "IU-263.1"):
        (tmp_path / "build" / "reports" / "pluginVerifier" / ide).mkdir(parents=True)
    problems = [{"kind": "deprecated", "text": "old key", "source": _src("IU-233.1")},
                {"kind": "deprecated", "text": "old key", "source": _src("IU-263.1")},
                {"kind": "deprecated", "text": "new read", "source": _src("IU-263.1")},
                {"kind": "experimental", "text": "untouched", "source": _src("IU-263.1", "experimental-api-usages")}]
    replaced = {"kind": "deprecated", "text": "gone usage", "source": _src("IU-263.1")}
    return {"worktree": str(tmp_path), "target_version": "2026.3", "target_build": "263.1", "base_branch": "main",
            "also_fix": ["deprecated"], "problems": problems, "start_problems": [*problems, replaced],
            "platform_sources": {}, "leftover_reasons": {"new read": "no replacement keeps the lock on 233"},
            "review": {"concerns": ["A.kt:3 reruns the processor on a restart"]}}


PREVIOUS = agents.PreviousReview(concerns=["Foo.kt:12 drops the null check a caller relies on"],
                                 sha="e3d1338abcdef0123", since="diff --git a/src/Foo.kt\n+    if (x == null) return",
                                 touched=DIFF, files="M\tsrc/Foo.kt", earlier=["Bar.kt:3 lost the guard"])
QUESTION = "Does the lambda at Foo.kt:30 run on the EDT, where Foo.kt:12 now takes a read action?"
REASONS_ONLY = agents.PreviousReview(["A.kt:3 reruns the processor on a restart"], "0123456789abcdef", "", "",
                                     " src/A.kt | 4 ++--")


def _plain_cleanup():
    """No (old) or (replaced) usage, so the cleanup block's marks are empty."""
    return {"target_version": "2026.3", "target_build": "263.1", "also_fix": ["deprecated"],
            "problems": [{"kind": "deprecated", "text": "new read", "source": _src("IU-263.1")}]}


def _cut_review(monkeypatch) -> str:
    """A cleanup still blocked by a compatibility problem, with the commits and the diff over their caps."""
    monkeypatch.setattr(agents, "MAX_COMMITS_CHARS", 40)
    monkeypatch.setattr(agents, "MAX_DIFF_CHARS", 30)
    state = {**_plain_cleanup(), "problems": BLOCKING[:1], "start_problems": [*BLOCKING[:1], *_plain_cleanup()["problems"]]}
    return agents._review_prompt(DIFF, state, COMMITS)


def _recovery_prompt(monkeypatch) -> str:
    seen = {}

    def fake_run(cmd, **kw):
        seen["input"] = kw["input"]
        return 1, "", ""

    monkeypatch.setattr(agents, "run", fake_run)
    agents.recover_commit_message("wt", "session", "diff --git a/src/Foo.kt\n+    bar()", "claude:opus:high")
    return seen["input"]


CASES = {
    "fix_compat": lambda tmp, mp: agents.build_fix_prompt(_compat(), MSG, NOTES),
    "fix_minimal": lambda tmp, mp: agents.build_fix_prompt(
        {"target_version": "2026.3", "target_build": "263.7307.200", "problems": BLOCKING[:1]}),
    "fix_cleanup": lambda tmp, mp: agents.build_fix_prompt(_cleanup(tmp), MSG, NOTES),
    "fix_cleanup_plain": lambda tmp, mp: agents.build_fix_prompt(_plain_cleanup(), MSG),
    "fix_nothing_listed": lambda tmp, mp: agents.build_fix_prompt({"target_version": "2026.3", "target_build": "263.1"}),
    "wrap_up_compat": lambda tmp, mp: agents.build_wrap_up_prompt(_compat(), MSG, NOTES),
    "wrap_up_compat_no_notes": lambda tmp, mp: agents.build_wrap_up_prompt(_compat(), MSG),
    "wrap_up_cleanup": lambda tmp, mp: agents.build_wrap_up_prompt(_cleanup(tmp), MSG),
    "wrap_up_cleanup_notes": lambda tmp, mp: agents.build_wrap_up_prompt(_cleanup(tmp), MSG, NOTES),
    "review_full": lambda tmp, mp: agents._review_prompt(DIFF, _compat(), COMMITS, files="M\tsrc/Foo.kt"),
    "review_cleanup": lambda tmp, mp: agents._review_prompt(DIFF, _cleanup(tmp), COMMITS),
    "review_blocked_cleanup_cut": lambda tmp, mp: _cut_review(mp),
    "rereview_compat": lambda tmp, mp: agents._review_prompt(DIFF, _compat(), COMMITS, PREVIOUS),
    "review_question": lambda tmp, mp: agents._review_prompt(DIFF, {**_compat(), "deep_review_question": QUESTION}, COMMITS),
    "rereview_question": lambda tmp, mp: agents._review_prompt(
        DIFF, {**_compat(), "deep_review_question": QUESTION}, COMMITS, PREVIOUS),
    "rereview_nothing_touched": lambda tmp, mp: agents._review_prompt(
        DIFF, _compat(), COMMITS, agents.PreviousReview(["Foo.kt:12 drops the null check"], "e3d1338abcdef0123",
                                                        "diff --git a/README.md\n+note", "", " README.md | 1 +")),
    "rereview_cleanup_reasons_only": lambda tmp, mp: agents._review_prompt(DIFF, _cleanup(tmp), "", REASONS_ONLY),
    "recover_message": lambda tmp, mp: _recovery_prompt(mp),
}


@pytest.mark.parametrize("name", CASES)
def test_prompt_matches_golden(name, tmp_path, monkeypatch):
    text = CASES[name](tmp_path, monkeypatch)
    path = GOLDEN / f"{name}.txt"
    if os.environ.get("UPDATE_GOLDENS"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    # Text mode: a checkout with CRLF line endings reads the same.
    assert text == path.read_text(encoding="utf-8")
