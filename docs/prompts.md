# Prompts

What the coder and the reviewer are told, where it lives, and how to change it safely. The rules behind
the prompts are in [design.md](design.md).

## Where they live

The long, stable sections are plain-text files in [factory/prompts/](../factory/prompts/). The code that
assembles them, picking sections by state and filling in lists, stays in
[agents.py](../factory/agents.py): `build_fix_prompt`, `build_wrap_up_prompt` and `_review_prompt`. Short
fragments that are computed or shared also stay there: the commit-message format (`MESSAGE_FORMAT`, also
used by `recover_commit_message`), `commit_rule`, `sources_note`, the notes from an earlier attempt, the
`(old)` / `(replaced)` notes, the revert sentence for concerns, and the reviewer's verified-IDE and
leftover-reason notes.

| File | Used by | Placeholders |
|---|---|---|
| coder_task.md | fix: the goal | `$version`, `$build` |
| coder_scope.md | fix: what to change and what to leave | `$what`, `$note` |
| coder_method.md | fix: how to choose a replacement per call site | |
| coder_rules.md | fix: hard rules, how to check, how to read | |
| coder_notes.md | fix: the working-notes file and its `deep-review:` line | `$notes_file` |
| coder_cleanup.md | fix, cleanup runs: the numbered usages | `$kinds`, `$marks`, `$leftovers_file`, `$usages` |
| coder_concerns.md | fix: the reviewer's concerns | `$revert`, `$concerns` |
| wrap_up.md | the resumed session after the turn limit | `$turns`, `$notes`, `$written` |
| reviewer.md | every model review: criteria and scope | |
| reviewer_cleanup.md | reviews of cleanup runs | `$kinds` |
| rereview.md | focused re-reviews | `$sha`, `$concerns`, `$earlier`, `$base` |
| rereview_earlier.md | re-reviews after earlier re-reviews | `$concerns` |
| rereview_reasons.md | re-reviews of cleanup runs | |
| reviewer_question.md | any review after an attempt that left a `deep-review:` question, last in the prompt | `$question` |

## Format

- The files are the prompt text, not rendered markdown. Every line break inside is sent as it is; the
  file's final newline is dropped. Keep a paragraph on one line where the prompt has it on one line.
- Placeholders are `string.Template` names (`$name`, or `${name}` before a letter, digit or underscore);
  write `$$` for a literal dollar sign. JSON braces need no escaping. Values are inserted as they are: a
  `$` or a brace in a concern or a diff isn't read as a placeholder.
- `_prompt` checks each file at import against the placeholders the code passes: a missing file, a
  stray or mistyped `$word`, or a placeholder the code doesn't fill fails at once, not when its branch
  first renders.
- No comments in the files: everything in them reaches the agent. Reasons go in the table below.
- They ship as package data (`pyproject.toml`), for installs of the package (`pip install`, the
  LangGraph image). CI's `python .factory/run.py` reads them from the checkout.

## Changing a prompt

1. Edit the file (or the assembly in `agents.py`). A new or renamed placeholder goes into the file's
   `_prompt(...)` call too.
2. Run `pytest tests/test_prompt_golden.py`. It renders every prompt for fixed states and compares the
   result byte for byte with [tests/golden/](../tests/golden/); a failure shows what the agents would
   now read differently.
3. If the change is intended, rewrite the golden files with `UPDATE_GOLDENS=1` set and review their diff
   with the change.
4. A change of behaviour also updates [design.md](design.md).

## Why the rules are worded as they are

Most reasons came from a run that went wrong without the rule.

| Rule | Why |
|---|---|
| coder_method.md as a whole | Told only to make `verifyPlugin` pass, a coder replaced a deprecated blocking read with the same blocking read under another name, which the target's Javadoc tells plugins to avoid. |
| coder_method.md, step 2 (every caller, including indirect ones) | A coder claimed a helper's "only callers" were console filters; a link click reached it on the EDT too. |
| coder_method.md, step 3 exception | [Bridging sibling](design.md#fixes-follow-the-platforms-intent): a restartable replacement reruns callbacks with side effects. |
| coder_method.md, last line (one problem at a time) | A capped attempt is wrapped up from where it stopped, so finished problems survive. |
| coder_scope.md | Offered other notices "if small and safe", a coder fixed the blocking problem in its first attempt, then spent two capped attempts on unrequested cleanup that the reviewer kept rejecting. |
| coder_rules.md, never hide a usage | An unrequested cleanup looked up platform methods by reflection so that neither build's bytecode referenced them. |
| coder_rules.md, `test` then `verifyPlugin` once, read the reports | The verifier's console lists every notice per IDE and filled the coder's context; the factory verifies again after every attempt anyway. `-q` on `test` would hide which tests failed. Whether `-q` quiets the verifier's own console is unchecked; the reports are what the coder should read. |
| coder_rules.md, search before reading | Each turn re-sends the whole context: a whole file or a content grep over the platform sources (up to 17k characters) stays in it for the rest of the attempt. |
| coder_cleanup.md, callers' contracts | A restartable read and fallback colour keys changed what callers and users got, and four attempts added machinery to restore it ([cleanup runs](design.md#cleanup-runs---also-fix)). |
| coder_concerns.md, smallest change and the revert sentence | Rewriting the same code for each round's concerns drew new concerns every review. |
| wrap_up.md, files deleted | Written before the cap, they may describe work the wrap-up undid. |
| reviewer.md, platform-intent criteria | A reviewer approved a renamed deprecated read as "behaviour unchanged" and suggested an API that was itself deprecated on the target. |
| reviewer.md, concerns need a real trigger | Reviews kept raising new concerns each round, and the loop spent all its attempts answering them. |
| reviewer_cleanup.md, reasons hold up | Not shown the coder's reason for keeping a blocking read on the EDT, a reviewer requested changes and got a click handler rewritten as async. |
| reviewer_cleanup.md, revert instead of a new mechanism | Concerns answered with new machinery drew new concerns each round ([cleanup runs](design.md#cleanup-runs---also-fix)). |
| rereview*.md | [Focused re-reviews](design.md#review): a re-review of a small fix re-read a whole branch the first review had already judged. |
| reviewer.md, files no fix needs; rereview.md, the file-list exception | A run committed a Kotlin session marker (`.kotlin/sessions/*.salive`); the reviewer saw it but judged only caller failures, and a re-review's scope excluded what earlier reviews had seen ([history](history.md#2026-12-11-build-and-tool-directories-stay-out-of-commits-a-branch-that-adds-files-there-is-rejected)). |
| coder_notes.md, the `deep-review:` line; reviewer_question.md | [One review per round](design.md#review): the coder knows what it couldn't settle, and that question picks the deeper reviewer instead of a second review confirming the first. The examples (a caller through a lambda, whether a platform call asserts its thread) are the two misses neither agent caught in an earlier replay. Size is excluded: a large change isn't a hard one. |
