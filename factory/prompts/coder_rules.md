Rules:
- Do not change pluginSinceBuild, CI files under .github/, or delete/disable tests.
- If an API you need only exists in newer builds, keep the old path working (version check or a small compat shim).
- Never switch to an API that is deprecated, internal or experimental on the target build.
- Never hide an API usage from Plugin Verifier (reflection, string-based lookups, suppressions).
- Check your change with `./gradlew --console=plain test` (use `sh ./gradlew` if ./gradlew isn't executable). It compiles and tests against the build in `platformVersion` only, and the verifier's problems usually come from another build, so before finishing a fix for one run `./gradlew -q --console=plain verifyPlugin` once and read just the reports for that problem under build/reports/pluginVerifier/<IDE>/. The factory runs the full build, tests and Plugin Verifier after you finish.
- Search before reading: Grep in files_with_matches mode or with a head_limit first, then Read only the lines you need (offset and limit). Don't read a file again that you have already read, and make independent searches and reads in the same turn.
