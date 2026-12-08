# Case study: a clean verifier run that was still the wrong fix

One PR on [TerminaLinker](https://plugins.jetbrains.com/search?search=TerminaLinker), a terminal-links plugin,
in November 2026: what the factory's first version did, why a human had to rework it, the rules that came of
it, and four replays of the same PR as those rules changed. The plugin repositories are private, so the code
below is cut down to what the story needs. Dates and decisions are in [history.md](history.md); the current
rules in [design.md](design.md#fixes-follow-the-platforms-intent).

## The run

The plugin supports IntelliJ 2025.3 (build 253) through 2026.3 (263). A cleanup run was asked to remove the
API usages that 263 deprecates. One of them was Kotlin's `runReadAction { }` helper, which 263 deprecates in
favour of `ReadAction.nonBlocking` or `runReadActionBlocking`. The second doesn't exist on 253. The helper
was used in a function every link lookup goes through:

```kotlin
/** Runs [block] in a read action, treating a platform failure as "not resolved". */
internal fun <T> runReadActionSafely(block: () -> T?): T? = try {
    runReadAction(block)                       // deprecated on 263
} catch (e: ProcessCanceledException) {
    throw e
} catch (_: Exception) {
    null
}
```

The coder (Claude Code) replaced it, here and at every other call site, with:

```kotlin
ApplicationManager.getApplication().runReadAction(Computable { block() })
```

Plugin Verifier went clean on both builds. The reviewer approved it as "behaviour unchanged", and suggested
`ReadAction.compute` as an alternative. TerminaLinker PR 1 opened ready for review.

## What was wrong

The replacement is the same blocking read under another name, and 263's Javadoc tells plugins to avoid it.
The suggested alternative is deprecated on 263 too. But the real mistake was the blanket rename: the right
answer differs per call site, and nobody had looked at the callers. The verifier can't: it only sees that a
deprecated symbol is no longer referenced.

The fix that merged, a maintainer's commit on top of the agent's three, went site by site:

| Call site | Runs on | Merged fix |
|---|---|---|
| `runReadActionSafely`, used by the console filter | a background thread | The filter hosts already call it under read access, on 253 and 263, so it uses that. Only without one does it fall back to a non-blocking read, with exceptions caught inside: 253's synchronous non-blocking read fails the caller's job on them (fixed in 263). |
| reading a file's lines, for the filter and on a link click | either, and a click may arrive on the EDT without write-intent | `getCachedDocument` with no read action at all: a lock-free lookup on both branches. The non-blocking read would assert there. |
| finding the document to open, on a link click | the EDT | Keeps the blocking `Application.runReadAction(Computable)`: a blocking read on the EDT is the case the deprecation still allows, and that is how 253 spells it. |

```kotlin
internal fun <T> runReadActionSafely(block: () -> T?): T? = vfsLookup {
    if (ApplicationManager.getApplication().isReadAccessAllowed) block()
    // Caught inside: 253's synchronous non-blocking read fails the caller's job on an exception.
    else ReadAction.nonBlocking(Callable { vfsLookup(block) }).executeSynchronously()
}
```

So the agent's swap was right at one call site, by accident, and wrong at two. Every fact in the fix came
from the IntelliJ Platform sources of the two builds and a trace of each call site's thread and lock. Neither
agent had been given either.

## The rules that came of it

Commit [21a71be](https://github.com/ArtsiomCh/jetbrains-plugin-compat-factory/commit/21a71be), "Make the agents
fix what the platform intends, not what the verifier flags", on the same day:

- **Both agents get the platform sources**: the IDEA sources jars of the target and of the oldest supported
  build, unpacked read-only before an agent runs.
- **The coder** is told that the verifier finds problems but doesn't judge fixes; that a deprecated behaviour
  under another name isn't a fix; and to trace every caller's thread, lock and cancellation. It explains
  each call site in the commit body, which the reviewer reads.
- **The reviewer** gets the problems from before the fix, the coder's reasons for anything it left, the commit
  messages newest first (as data, not instructions) and the sources. It looks for renamed deprecated
  behaviour, replacements that are themselves deprecated or discouraged on the target, and claims the sources
  contradict, and finds the callers itself.

Two later refinements made the rule per call site, like the maintainer's fix. Where the successor is missing
on the oldest supported build, the coder may leave the usage with a reason (2026-11-25). And where a caller
needs exactly the blocking behaviour, the non-deprecated sibling may bridge the builds (2026-12-01).

## The replays

The same PR was replayed against its original base four times, and each replay found what the rules still
missed:

1. **Local, 2026-11-22:** both agents cited the 253 and 263 sources, and the renamed blocking read was
   rejected. But the commit bodies were cut at 15 lines, the coder missed the click-time caller, and a
   reviewer that wasn't shown the coder's reason for keeping a blocking read got the click handler rewritten
   as async. All three were fixed before the rule was committed.
2. **Local, 2026-11-24:** the fix matched the maintainer's on the filter path, including the 253 quirk, but
   still missed the click-time caller behind a lambda, and called the synchronous non-blocking read on the
   EDT, where it asserts. Neither agent caught either miss
   ([4d4e911](https://github.com/ArtsiomCh/jetbrains-plugin-compat-factory/commit/4d4e911)). Tracing callers
   through lambdas and knowing what a platform call asserts is the reviewer's job, so CI's reviewer became
   Codex, another vendor's model, at high reasoning effort.
3. **On CI, 2026-11-25 (a draft PR 2, closed):** the coder handled both misses, reading the cached document
   without a read action as the maintainer had, and kept the deprecated helper at the EDT click site with a
   reason. The reviewer (Codex) caught a new test that broke on 263: it relied on a test helper that returns
   the result on 253 and `Unit` on 263, and the factory ran the tests only on the build the plugin compiles
   against. That gap is still [open](open-items.md). The run escalated after spending an attempt on a usage
   the coder had already explained, which the factory now sends to review instead.
4. **On CI through the hub, 2026-12-03 (PR 3, closed after):** the first attempt removed both deprecated
   calls in 10 minutes. The review was then stopped by a simulated usage limit, so the run paused into a
   labelled draft PR, and a second run resumed it. The reviewer requested changes twice: a click-time lookup
   sent through a background-only read, plus a wrong claim about locks in the commit message; then the same
   `Unit` test problem as the run before. It approved the third attempt: the filter path on the caller's read
   access, and the blocking read kept only at the EDT click sites, with a reason at each. Three coder attempts
   cost about $3.70 at list price.

The last replay ended where the maintainer did, with the reviewer, not a human, catching the click-time
read. The repeated test miss is the open gap: tests still run only on the build the plugin compiles with.

## A simpler one: ga_helper PR 2

Not every PR needs this. On [GitHub Actions Helper](https://plugins.jetbrains.com/search?search=GitHub%20Actions%20Helper)
the 263 verification found one blocker on the oldest supported build (233): Kotlin emitted a bridge that
calls an interface default method missing there. The fix is six lines of Gradle:

```kotlin
// With language version 1.8 the default mode is disable (enable only becomes the default at 2.2).
// disable (and enable alike) emits bridges in classes implementing platform interfaces that
// invokespecial the interface's default methods, missing on the oldest supported build.
jvmDefault.set(JvmDefaultMode.NO_COMPATIBILITY)
```

Its first run fixed this in one attempt, then spent two more on cleanup nobody asked for, and escalated; that
gave the factory its scope rules ([design.md](design.md#scope-runs-stay-on-their-task)). The rerun opened
PR 2 in 35 minutes with the same fix and nothing else, approved on the second review after one correction:
the commit message had named the wrong Kotlin default mode. It was merged as is.
