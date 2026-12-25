from factory import agents


def test_comparing_fixes_keeps_blocking_scope_even_with_cleanup_requested():
    state = {"also_fix": ["deprecated"], "problems": [
        {"kind": "compatibility", "text": "missing method"},
        {"kind": "deprecated", "text": "unrelated usage"},
    ]}
    prompt = agents.build_fix_prompt(state, notes_file=".factory-notes-example.md")
    assert "Scope: fix only the blocking problems below" in prompt
    assert "unrelated usage" not in prompt
    assert "verify why it disappears" in prompt
    assert "Don't make extra edits to clear unrelated notices" in prompt
    assert "a smaller fix at the source of the problem with a local workaround" in prompt
    assert "compiler settings" in prompt
    assert "behaviour, regression risk and maintenance cost on the oldest supported build and the target" in prompt
    assert "simplest in-scope option among equally safe fixes" in prompt
    assert "briefly record the choice and the evidence" in prompt
    assert "Keep working notes in .factory-notes-example.md" in prompt


def test_comparison_does_not_reopen_cleanup_or_require_a_notes_file():
    state = {"also_fix": ["deprecated"], "revised": True,
             "problems": [{"kind": "deprecated", "text": "old call", "source": "IU-263/report"}]}
    prompt = agents.build_fix_prompt(state)
    assert "this attempt removes no more of them" in prompt
    assert "limits below on removing usages" in prompt
    assert "If a working notes file is specified below" in prompt
    assert "Keep working notes in" not in prompt


def test_simpler_alternative_is_summary_only():
    prompt = " ".join(agents._review_prompt("diff", {}).split())
    assert "verify on the oldest supported build and the target" in prompt
    assert "materially simpler and equally safe, you may mention it in the summary only" in prompt
    assert "Never raise a concern or request changes solely because such an alternative exists" in prompt
    assert set(agents.REVIEW_SCHEMA["properties"]) == {"verdict", "concerns", "summary"}
