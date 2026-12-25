# Prompts

What the agents are told, where the prompts live and how to change them safely. The rules behind
the prompts are in [design.md](design.md).

## Where they live

The long, stable coder, reviewer and evaluator sections are plain-text files in [factory/prompts/](../factory/prompts/). The code that
assembles them, picking sections by state and filling in lists, stays in
[agents.py](../factory/agents.py): `build_fix_prompt`, `build_wrap_up_prompt` and `_review_prompt`. Short
fragments that are computed or shared also stay there: the commit-message format (`MESSAGE_FORMAT`, also
used by `recover_commit_message`), `commit_rule`, `sources_note`, the notes from an earlier attempt, the
`(old)` / `(replaced)` notes, the revert sentence for concerns, and the reviewer's verified-IDE and
leftover-reason notes.

## Inline prompts and handoffs

- [decisions.py](../factory/orchestration/decisions.py) gives the coordinator the
  phase, eligible actions and bounded state. Inspection returns counts and flags.
  [runtime.py](../factory/orchestration/runtime.py) feeds results back and meters decisions.
- [consultation.py](../factory/orchestration/consultation.py) asks blind consultants
  for proposals and optionally asks fresh critics about one anonymous design.
  `build_fix_prompt` appends the selected design, coverage, objections and checks as
  untrusted data. Advice cannot change scope or required outputs.
- The coder compares viable fixes on both supported endpoints. The reviewer may
  mention an equally safe, simpler alternative in the summary. That alone is no
  reason to raise a concern. The full round uses `reviewer.md` and, for cleanup,
  `reviewer_cleanup.md`.
- [review.py](../factory/orchestration/review.py) asks the coordinator to classify
  numbered findings. The coder answers them separately. A fresh reviewer can
  check claimed fixes for accepted findings of any kind and their direct duplicates
  once against the revision. Only unresolved correctness or compatibility findings
  hold a PR in draft. Split CI checks eligible held drafts using
  [confirmation.py](../factory/confirmation.py) with both revision and final branch
  diffs. This check cannot introduce new findings.
- [sessions.py](../factory/orchestration/sessions.py) handles structured provider
  turns. Keep the inline instructions and response schemas in sync.

| File | Used by | Placeholders |
|---|---|---|
| coder_task.md | fix: the goal | `$version`, `$build` |
| coder_scope.md | fix: what to change and what to leave | `$what`, `$note` |
| coder_method.md | fix: how to choose a replacement per call site | |
| coder_rules.md | fix: hard rules, how to check, how to read | |
| coder_notes.md | fix: the working-notes file | `$notes_file` |
| coder_cleanup.md | fix, cleanup runs before the review round: the numbered usages to remove | `$kinds`, `$marks`, `$leftovers_file`, `$usages` |
| coder_cleanup_held.md | fix, cleanup runs after the round or a revise: the usages, none to remove | `$kinds`, `$marks`, `$leftovers_file`, `$usages` |
| coder_concerns.md | fix: the attempt that answers the review round, its numbered concerns | `$answers_file`, `$revert`, `$concerns` |
| wrap_up.md | the resumed session after the turn limit | `$turns`, `$notes`, `$written` |
| reviewer.md | both reviewers of the round: criteria, scope, concern kinds | |
| reviewer_cleanup.md | reviews of cleanup runs | `$kinds` |
| evaluator.md | run retrospective (`selfeval.py`): findings with private counterfactuals and public observed, cause and proposal fields | `$rules`, `$outcome`, `$attempts`, `$evidence`, `$max_findings`, `$max_text` |
| pr_evaluator.md | closed PR evaluation (`pr_eval.py`): explains what people changed or why a PR closed, with findings as in evaluator.md | `$rules`, `$facts`, `$evidence`, `$max_findings`, `$max_text` |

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
- They ship as package data. CI's `python .factory/run.py` reads them from the checkout.

## Changing a prompt

1. Edit the template or the Python code assembling the prompt. A new or renamed placeholder goes into the file's
   `_prompt(...)` call too.
2. Run `pytest tests/test_prompt_golden.py` for the fixed examples of fix, wrap-up,
   commit-message recovery and full review in [tests/golden/](../tests/golden/).
   These byte comparisons omit coordinator, advice, confirmation and evaluator prompts.
   Run the [corresponding behavior tests](architecture.md#tests) for those paths and
   `tests/test_solution_selection.py` for the comparison rules.
3. If the change is intended, rewrite the golden files with `UPDATE_GOLDENS=1` set and review their diff
   with the change.
4. A change of behaviour also updates [design.md](design.md).

## Why the rules are worded as they are

Most reasons came from a run that went wrong without the rule.

| Rule | Why |
|---|---|
| coder_method.md as a whole | Told only to make `verifyPlugin` pass, a coder replaced a deprecated blocking read with the same blocking read under another name, which the target's Javadoc tells plugins to avoid. |
| coder_method.md, step 2 (every caller, including indirect ones) | A coder claimed a helper's "only callers" were console filters; a link click reached it on the EDT too. |
| coder_method.md, step 2 and reviewer.md (platform callbacks) | Plugin Verifier can't tell whether a phase runs twice or receives an invalid range. |
| coder_method.md, step 3 exception | [Bridging sibling](design.md#fixes-follow-the-platforms-intent): a restartable replacement reruns callbacks with side effects. |
| coder_method.md, last line (one problem at a time) | A capped attempt is wrapped up from where it stopped, so finished problems survive. |
| coder_scope.md | Offered other notices "if small and safe", a coder fixed the blocking problem in its first attempt, then spent two capped attempts on unrequested cleanup that the reviewer kept rejecting. |
| coder_scope.md and coder_method.md, comparing fixes | A coder tried a compiler setting but chose a Java adapter out of concern about side effects. Checking the generated code and behaviour on both builds distinguishes a harmless side effect from a wider regression. Clearing another notice incidentally doesn't authorise extra cleanup. |
| reviewer.md, simpler alternatives | A verified, equally safe simplification belongs in the summary. Putting it in a concern would require the coder to answer it during the repair attempt. |
| coder_rules.md, never hide a usage | An unrequested cleanup looked up platform methods by reflection so that neither build's bytecode referenced them. |
| coder_rules.md, `test` then `verifyPlugin` once, read the reports | The verifier's console lists every notice per IDE and filled the coder's context; the factory verifies again after every attempt anyway. `-q` on `test` would hide which tests failed. Whether `-q` quiets the verifier's own console is unchecked; the reports are what the coder should read. |
| coder_rules.md, search before reading | Each turn re-sends the whole context: a whole file or a content grep over the platform sources (up to 17k characters) stays in it for the rest of the attempt. |
| coder_cleanup.md, callers' contracts | A restartable read and fallback colour keys changed what callers and users got, and four attempts added machinery to restore it ([cleanup runs](design.md#cleanup-runs---also-fix)). |
| coder_concerns.md, smallest change and the revert sentence | Rewriting the same code for each round's concerns drew new concerns every review. |
| coder_concerns.md, answer each by number, declining allowed, one focused confirmation for eligible claims | [One review round](design.md#review): five reviews of one run raised 2, 3, 2, 4 and 4 concerns, mostly one cosmetic colour difference, and the answers grew the change fourfold. The focused check cannot reopen the full round. A human reads each answer and a cosmetic, speculative or out-of-scope concern is declined with a reason instead of fixed. |
| coder_cleanup_held.md | After the round no attempt removes more usages: a removal would be code no reviewer saw. |
| wrap_up.md, files deleted | Written before the cap, they may describe work the wrap-up undid. |
| reviewer.md, platform-intent criteria | A reviewer approved a renamed deprecated read as "behaviour unchanged" and suggested an API that was itself deprecated on the target. |
| reviewer.md, concerns need a real trigger | Reviews kept raising new concerns each round, and the loop spent all its attempts answering them. |
| reviewer.md, cosmetic differences under changed settings are observations; concern kinds | The concerns of hub run 49784420744 were mostly one colour difference that shows only in a customised scheme. The kind, the reviewer's, decides which declined concerns hold the PR as a draft. |
| reviewer_cleanup.md, reasons hold up | Not shown the coder's reason for keeping a blocking read on the EDT, a reviewer requested changes and got a click handler rewritten as async. |
| reviewer_cleanup.md, revert instead of a new mechanism | Concerns answered with new machinery drew new concerns each round ([cleanup runs](design.md#cleanup-runs---also-fix)). |
| reviewer.md, files no fix needs | A run committed a Kotlin session marker (`.kotlin/sessions/*.salive`); the reviewer saw it but judged only caller failures ([history](history.md#2026-12-11-build-and-tool-directories-stay-out-of-commits-a-branch-that-adds-files-there-is-rejected)). |
