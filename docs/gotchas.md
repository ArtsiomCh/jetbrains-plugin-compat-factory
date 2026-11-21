# Gotchas

Each cost a CI or local run to find (2026-11-20, first rollout to TerminaLinker).

- **A workflow in this repo's `.github/workflows/` runs here.** The plugin template ran on schedule in plugin-compat-factory and failed (no secrets). It lives in `templates/` now.
- **`gradlew` without the executable bit.** Repos committed from Windows store it as mode `100644`, so `./gradlew` fails on Linux with EACCES (TerminaLinker, ga_helper, github-pr-comments-plugin all do). `verify_command` falls back to `sh gradlew`, and the fixer may run `sh ./gradlew`.
- **`git add` with exclude pathspecs fails once the paths are gitignored.** `git add -A -- . ':(exclude)build'` exits 1 ("paths are ignored") after Gradle creates `build/`. `commit_all` stages with plain `git add -A`, then unstages stray build output.
- **The runner's disk is too small for the Plugin Verifier.** It unpacks every IDE it checks (several GB each) next to the compile platform; a standard runner's ~14 GB free ran out ("No space left on device"). The workflow's "Free disk space" step leaves ~37 GB.
- **Plugin tests written on Windows can fail on Linux.** TerminaLinker had three that build Windows paths from the temp file's path; they are Windows-only now (terminalinker `7baff5f`). Start every new repo with a `verify_only` run.
- **The verifier may check a newer build than the target.** Target 263.7307.200 (latest release), verified 263.8311.30 (TerminaLinker verifies "the newest IDE on any channel"). `target_verified` accepts a newer build of the same version.
- **LangGraph's default retry skips `RuntimeError` and `OSError`,** i.e. every failed `git`/`gh` call. `graph.py` sets `retry_on` explicitly.
- **A secret can be set but blank (2026-11-21).** `CLAUDE_CODE_OAUTH_TOKEN` showed as `***` in the log, yet `claude -p` printed "Not logged in · Please run /login": claude treats a blank or whitespace value as no token (a wrong token gives "401", one with a line break "Invalid auth token"). Likely cause: pasting into `gh secret set`'s hidden prompt. Set it with `--body (Get-Clipboard).Trim()` instead. The workflow's "Check Claude login" step catches a blank one.
- **`TimeoutExpired` carries bytes even with `text=True`,** and Popen raises `OSError` for a missing or non-executable program. `repo_ops.run` turns both into return codes (124, 127).
