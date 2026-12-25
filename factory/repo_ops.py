"""Deterministic repository operations."""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

# Problems that must be gone before the change can ship. invalid-plugin is blocking here because
# verifyPlugin's default failureLevel (COMPATIBILITY_PROBLEMS only, IntelliJ Platform Gradle Plugin
# 2.18.1) lets an invalid plugin exit 0. "unverified": no verifier report covers the target build.
# "guard": a guard_checks violation, found by verify so it is repaired before and after the review.
BLOCKING_KINDS = {"build", "compatibility", "invalid-plugin", "unverified", "guard"}

# Per-category files in <ide>/plugins/<id>/<version>/. Names from verifier-cli 1.411
# (DirectoryBasedPluginVerificationReportage); dependencies, telemetry and
# verification-verdict are not problem lists.
REPORT_KINDS = {
    "invalid-plugin": "invalid-plugin",
    "compatibility-problems": "compatibility",
    "compatibility-warnings": "compatibility-warning",
    "plugin-structure-warnings": "structure-warning",
    "deprecated-usages": "deprecated",
    "internal-api-usages": "internal",
    "internal-api-kt-usages": "internal",
    "experimental-api-usages": "experimental",
    "override-only-usages": "override-only",
    "non-extendable-api-usages": "non-extendable",
}

# Kinds a manual run can ask the fixer to remove too (--also-fix); see docs/design.md, "Cleanup runs".
CLEANUP_KINDS = sorted(set(REPORT_KINDS.values()) - BLOCKING_KINDS)


def parse_also_fix(spec: str) -> list[str]:
    """Any combination of CLEANUP_KINDS separated by commas and/or spaces (`deprecated internal`),
    `all` or `none`/empty. Raises ValueError on an unknown kind."""
    names = {s for s in re.split(r"[\s,]+", spec) if s and s != "none"}
    unknown = sorted(names - set(CLEANUP_KINDS) - {"all"})
    if unknown:
        raise ValueError(f"unknown kind(s) {', '.join(unknown)}; choose from {', '.join(CLEANUP_KINDS)} or all")
    return list(CLEANUP_KINDS) if "all" in names else sorted(names)

TIMEOUT_RC = 124
LAUNCH_FAILED_RC = 127  # the program couldn't be started (shell convention for "not found")


class SetupError(RuntimeError):
    """The environment is broken, not the plugin (no JDK, a broken Gradle wrapper). The agent can't
    fix that, so the run stops instead of spending fix attempts and escalating a pointless PR."""


# Any of these in the output means Gradle ran far enough to judge the plugin, so a failure is the
# plugin's (a build-script error shows as "FAILURE:"); none of them means it never started.
GRADLE_RAN = re.compile(r"^(> Task |FAILURE: |BUILD (FAILED|SUCCESSFUL))", re.M)
# Failures of the machine, not the plugin, even though Gradle ran: the agent can't fix them.
MACHINE_FAILURE = re.compile(r"No space left on device")
# IPGP 2.x verifyPlugin when pluginVerification ides resolve nothing (2026-11-26): build
# setup the maintainer owns, so it mustn't reach the fixer as a 'build' problem.
NO_VERIFIER_IDE = re.compile(r"No IDE resolved for verification with the IntelliJ Plugin Verifier")

# ---------------------------------------------------------------- processes

GITHUB_SECRETS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
AI_LOGINS = {"claude": ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"), "codex": ("OPENAI_API_KEY", "CODEX_API_KEY")}
AI_SECRETS = tuple(name for names in AI_LOGINS.values() for name in names)
# Actions' command files: through them, a step's processes set later steps' outputs, environment
# and PATH (the workflow's Publish and notify steps read the factory step's and Publish step's outputs).
GITHUB_COMMAND_FILES = ("GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_PATH", "GITHUB_STATE", "GITHUB_STEP_SUMMARY")
# The directory the workflow uploads as an artifact (transcripts.py). Dropped like the command files:
# build code shouldn't be pointed at it, though its path stays guessable (docs/design.md, accepted risks).
TRANSCRIPTS_ENV = "FACTORY_TRANSCRIPTS"


# Gradle reads ORG_GRADLE_PROJECT_<name> as project property <name>, also in the agent's own Gradle
# runs and a custom --verify-cmd. A plugin's pluginVerification block can verify exactly this IDE: a
# newest-release lookup in Gradle resolves the version's first build (2026.3 -> 263.7307.200), which
# target_verified rejects for a bugfix target (2026-11-26).
TARGET_IDE_ENV = "ORG_GRADLE_PROJECT_compatFactoryTargetIde"


_empty_dir: str | None = None


def _empty_gh_config() -> str:
    """One empty directory per process, removed at exit, so the many calls leave nothing behind."""
    global _empty_dir
    if _empty_dir is None:
        _empty_dir = tempfile.mkdtemp(prefix="compat-factory-gh-")
        atexit.register(shutil.rmtree, _empty_dir, True)
    return _empty_dir


def untrusted_env(keep_ai_login: bool | str = False, target_ide: str | None = None) -> dict[str, str]:
    """Environment for processes that run agent-written code (the agents, Gradle). Without the
    GitHub token, build code the agent edited can't push or call the API as the maintainer; the
    agent CLI itself keeps its own login when keep_ai_login: True keeps every AI login, a vendor
    (AI_LOGINS) only that one's, so a reviewer can't spend or leak the other vendor's. Codex's login
    is a file under CODEX_HOME, so only True and "codex" keep that variable.

    Locally the maintainer's stored logins are also in reach: gh's (its config directory names the
    account, the keyring holds the token) and git's credential helper. Both are cut here, which stops
    gh and git from using them, not code that reads the keyring itself (docs/operations.md)."""
    # An inherited target IDE (exported by hand, or a parent run's) would reach callers that set none.
    # GH_REPO: the write target is the factory's choice (gh_env), not the agents'.
    kept = set(AI_SECRETS) if keep_ai_login is True else set(AI_LOGINS.get(keep_ai_login or "", ()))
    drop = (set(GITHUB_SECRETS) | set(GITHUB_COMMAND_FILES) | (set(AI_SECRETS) - kept)
            | {TARGET_IDE_ENV.upper(), TRANSCRIPTS_ENV, "GH_REPO"}
            | (set() if keep_ai_login is True or keep_ai_login == "codex" else {"CODEX_HOME"}))
    env = {k: v for k, v in os.environ.items() if k.upper() not in drop}
    if target_ide:
        env[TARGET_IDE_ENV] = target_ide
    env["GH_CONFIG_DIR"] = _empty_gh_config()
    env["GIT_TERMINAL_PROMPT"] = "0"
    # An empty credential.helper clears the helpers set before it (gitcredentials(7)). Last of all
    # config: git reads GIT_CONFIG_PARAMETERS (`git -c`) after the GIT_CONFIG_COUNT pairs, so the reset
    # goes at its end, after whatever a parent `git -c` put there.
    env["GIT_CONFIG_PARAMETERS"] = f"{env.get('GIT_CONFIG_PARAMETERS', '')} 'credential.helper'=''".lstrip()
    return env


def run(cmd: list[str], cwd: str | Path | None = None, timeout: int = 3600,
        input: str | None = None, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """(returncode, stdout, stderr). A timeout returns TIMEOUT_RC and a failed launch (missing or
    non-executable program) LAUNCH_FAILED_RC instead of raising, so callers can route them, not crash."""
    # Windows CreateProcess finds only .exe on PATH; npm CLIs like codex are .cmd shims.
    # Bare names only: a path is used as given (pass absolute paths, see nodes.verify_command).
    if not any(sep in cmd[0] for sep in "/\\"):
        cmd = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    try:
        # Explicit UTF-8: the Windows default (cp1252) can't encode every diff or agent output.
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, input=input, env=env)
    except subprocess.TimeoutExpired as e:
        # TimeoutExpired carries bytes even with text=True.
        decode = lambda b: b.decode("utf-8", "replace") if isinstance(b, bytes) else (b or "")
        return TIMEOUT_RC, decode(e.stdout), decode(e.stderr) + f"\n[timed out after {timeout} s]"
    except OSError as e:  # FileNotFoundError, PermissionError
        return LAUNCH_FAILED_RC, "", f"[could not start {cmd[0]}: {type(e).__name__}: {e}]"
    return p.returncode, p.stdout, p.stderr


def sh(cmd: list[str], cwd: str | Path | None = None, timeout: int = 3600, check: bool = False,
       input: str | None = None, env: dict[str, str] | None = None) -> tuple[int, str]:
    """(returncode, stdout + stderr) for logs and agents. Parse only sh_stdout's output."""
    rc, out, err = run(cmd, cwd, timeout, input, env)
    if check and rc != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({rc}):\n{tail(out + err)}")
    return rc, out + err


def sh_stdout(cmd: list[str], cwd: str | Path | None = None, timeout: int = 3600,
              input: str | None = None, env: dict[str, str] | None = None) -> str:
    """stdout of a command that must succeed; stderr only goes into the error."""
    rc, out, err = run(cmd, cwd, timeout, input, env)
    if rc != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({rc}):\n{tail(out + err)}")
    return out


def tail(text: str, lines: int = 120) -> str:
    return "\n".join(text.splitlines()[-lines:])


# ---------------------------------------------------------------- builds

def branch_of(build: str) -> int:
    """'253.28294.334' -> 253, '253.*' -> 253."""
    return int(build.strip().split(".")[0])


def build_tuple(build: str) -> tuple[int, ...]:
    return tuple(int(x) for x in build.strip().split(".") if x.isdigit())


# ---------------------------------------------------------------- gradle.properties

def _prop_re(key: str) -> re.Pattern[str]:
    return re.compile(rf"^(\s*{re.escape(key)}\s*=[ \t]*)([^\r\n]*)(?=\r?$)", re.M)


def get_prop(text: str, key: str) -> str | None:
    m = _prop_re(key).search(text)
    return m.group(2).strip() if m else None


def set_prop(text: str, key: str, value: str) -> str:
    return _prop_re(key).sub(lambda m: m.group(1) + value, text, count=1)


def bump_gradle_properties(text: str, target_branch: int,
                           platform_version: str | None = None) -> tuple[str, list[str]]:
    """Widen pluginUntilBuild to cover target_branch; optionally move platformVersion.

    pluginSinceBuild is never touched: the factory widens compatibility, never narrows it.
    An empty or missing pluginUntilBuild means open-ended, so there is nothing to bump.
    """
    notes: list[str] = []
    until = get_prop(text, "pluginUntilBuild")
    if until and branch_of(until) < target_branch:
        new = f"{target_branch}.*"
        text = set_prop(text, "pluginUntilBuild", new)
        notes.append(f"pluginUntilBuild {until} -> {new}")
    if platform_version:
        old = get_prop(text, "platformVersion")
        if old is not None and old != platform_version:
            text = set_prop(text, "platformVersion", platform_version)
            notes.append(f"platformVersion {old} -> {platform_version}")
    return text, notes


# ---------------------------------------------------------------- Plugin Verifier

def parse_verifier_reports(root: Path, max_lines: int = 40, uncapped: frozenset[str] = frozenset()) -> list[dict]:
    """Collect problems from build/reports/pluginVerifier/<ide>/plugins/<id>/<version>/<category>.txt.
    Kinds in `uncapped` keep every line: --also-fix progress is measured on their exact set."""
    problems: list[dict] = []
    if not root.exists():
        return problems
    for f in sorted(root.glob("**/*.txt")):
        kind = REPORT_KINDS.get(f.stem)
        if not kind:
            continue
        lines = [ln.rstrip() for ln in f.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        src = str(f.relative_to(root))
        limit = len(lines) if kind in uncapped else max_lines
        problems += [{"kind": kind, "text": ln, "source": src} for ln in lines[:limit]]
        if len(lines) > limit:
            problems.append({"kind": kind, "source": src,
                             "text": f"... {len(lines) - limit} more lines in {f.name}"})
    return problems


_IDE_DIR = re.compile(r"^[A-Za-z]+-(\d+(?:\.\d+)+)$")  # IU-263.7307.200


def verified_ides(root: Path) -> list[tuple[str, str]]:
    """(product code, build) per verifier report directory: [("IU", "263.7307.200"), ...]."""
    if not root.is_dir():
        return []
    return sorted((d.name.split("-", 1)[0], m.group(1))
                  for d in root.iterdir() if d.is_dir() and (m := _IDE_DIR.match(d.name)))


def verified_builds(root: Path) -> list[str]:
    return sorted(build for _, build in verified_ides(root))


def target_verified(root: Path, target_build: str) -> bool:
    """A report for the target build, or a newer build of the same branch. Without it a clean
    verify proves nothing: the verifier config may not include the target at all (EAP, pinned ides)."""
    target = build_tuple(target_build)
    return any(b[0] == target[0] and b >= target for b in map(build_tuple, verified_builds(root)))


def has_blocking(problems: list[dict]) -> bool:
    return any(p["kind"] in BLOCKING_KINDS for p in problems)


def goal_texts(problems: list[dict], kinds) -> set[str]:
    """Distinct usages of the --also-fix kinds: the verifier reports the same usage once per IDE."""
    return {p["text"] for p in problems if p["kind"] in kinds}


# A pause block keeps start_problems' texts this long (pause.render).
START_TEXT_CHARS = 300


def reason_for(reasons: dict[str, str], text: str) -> str | None:
    """The coder's reason for leaving the usage `text`, or None. A usage it reverted on a resumed run was
    numbered by its cut text from the pause block (agents.replaced_usages)."""
    if text in reasons:
        return reasons[text]
    return next((r for k, r in reasons.items() if len(k) >= START_TEXT_CHARS and text.startswith(k)), None)


# ---------------------------------------------------------------- guards on the agent's diff

_DIFF_HEADER = re.compile(r'^diff --git "?a/(.*?)"? "?b/(.*?)"?$')
_TEST_PATH = re.compile(r"(^|/)(test|tests|testData|test-data)/")
# Files the agents and the reviewer load as instructions or hooks: an agent editing them could
# steer the reviewer or widen its own permissions. Codex also reads AGENTS.override.md (before
# AGENTS.md) and repo skills in .agents/ (codex-rs core/src/agents_md.rs, ext/skills, 0.166).
# Any case: a case-insensitive file system (Windows, macOS) reads a pushed `.Claude/settings.json` as
# `.claude/settings.json`. A whole component, not a prefix: `.claude` alone may be a symlink to a
# directory of settings, and `claude.md.expected` is test data.
_AGENT_CONFIG = re.compile(
    r"(^|/)(CLAUDE(\.local)?\.md|AGENTS(\.override)?\.md|\.mcp\.json|\.claude|\.codex|\.agents)(/|$)", re.I)
_CI_CONFIG = re.compile(r"\.github(/|$)", re.I)


def protected_paths(paths) -> list[str]:
    """Changes no factory branch may carry, draft or not: CI config runs with the repo's secrets once
    pushed, and agent configuration steers the next run's agents."""
    issues = []
    for p in paths:
        if _CI_CONFIG.match(p):
            issues.append(f"CI config touched: {p}")
        if _AGENT_CONFIG.search(p):
            issues.append(f"Agent configuration touched: {p}")
    return issues


# .kotlin: the Kotlin Gradle plugin's project-local session and error files (2.x); a plugin's
# .gitignore older than that misses it, and a run committed a session marker (2026-12-11).
_BUILD_DIRS = ("build", ".gradle", ".intellijPlatform", ".kotlin")
# Any case, as _AGENT_CONFIG: a case-insensitive file system writes `.Kotlin/` into the tool's `.kotlin/`.
_BUILD_OUTPUT = re.compile(r"(^|/)(" + "|".join(map(re.escape, _BUILD_DIRS)) + ")/", re.I)
_NAMED_PATHS = 5


def build_output_added(added) -> list[str]:
    """Paths a branch adds (`git diff --no-renames --diff-filter=A`) under a build or tool directory.
    stage_all leaves them out of the factory's commits; this catches commits made without it (a
    maintainer's on a resumed PR, a tampered offline run's at publish)."""
    stray = [p for p in added if _BUILD_OUTPUT.search(p)]
    if not stray:
        return []
    more = f" and {len(stray) - _NAMED_PATHS} more" if len(stray) > _NAMED_PATHS else ""
    return [f"Build output or tool files added: {', '.join(stray[:_NAMED_PATHS])}{more}"]


def added_paths(worktree: str | Path, range_: str) -> list[str]:
    """Without renames: a tracked file moved under build/ is an addition there."""
    out = sh_stdout(["git", "diff", "--no-renames", "--name-only", "--diff-filter=A", "-z", range_], cwd=worktree)
    return [p for p in out.split("\0") if p]


def guard_checks(diff: str, added=()) -> list[str]:
    """Hard rules the coding agent cannot talk its way around. Returns violations.
    added: the paths the branch adds (added_paths), for build_output_added.

    Line-based heuristics over `git diff` output: they catch the obvious ways to narrow the
    supported range or weaken tests, and the LLM reviewer covers the rest.
    """
    issues: list[str] = build_output_added(added)
    paths: tuple[str, ...] = ()
    rename_from = ""
    tests_added = tests_removed = 0
    for line in diff.splitlines():
        if m := _DIFF_HEADER.match(line):
            paths = m.groups()
            issues += protected_paths(paths)
            continue
        current = paths[-1] if paths else ""
        if line.startswith("deleted file mode") and _TEST_PATH.search(current):
            issues.append(f"Test file deleted: {current}")
        elif line.startswith("rename from "):
            rename_from = line[len("rename from "):].strip('"')
        elif line.startswith("rename to "):
            if _TEST_PATH.search(rename_from) and not _TEST_PATH.search(line[len("rename to "):].strip('"')):
                issues.append(f"Test file moved out of test sources: {rename_from}")
        elif line.startswith(("+++", "---")):
            continue
        elif line.startswith(("+", "-")):
            body = line[1:]
            # A leading // can still precede code inside a block comment or raw string.
            kotlin_comment = (body.lstrip(" \t").startswith("//") and bool(paths)
                              and "*/" not in body and '"""' not in body and "$" not in body
                              and all(path.endswith((".kt", ".kts")) for path in paths))
            if not kotlin_comment and re.search(r"(?i)since-?build", body):
                issues.append(f"since-build changed in {current} (factory must not narrow compatibility)")
            if "failureLevel" in body:
                issues.append(f"Plugin Verifier failureLevel changed in {current}")
            if line.startswith("+") and re.search(r"@(Ignore|Disabled\w*)\b", body):
                issues.append(f"Test disabled in {current}")
            if re.match(r"\s*@Test\b", body):
                if line.startswith("+"):
                    tests_added += 1
                else:
                    tests_removed += 1
    if tests_removed > tests_added:
        issues.append(f"Test methods removed: {tests_removed - tests_added} more @Test removed than added")
    return sorted(set(issues))


def branch_guards(worktree: str | Path, base: str) -> list[dict]:
    """guard_checks on the branch's whole change, as problems (kind "guard")."""
    range_ = f"{base}...HEAD"
    issues = guard_checks(sh_stdout(["git", "diff", range_], cwd=worktree), added_paths(worktree, range_))
    return [{"kind": "guard", "text": issue, "source": "guards"} for issue in issues]


# ---------------------------------------------------------------- git

def worktree_edits(worktree: str | Path, *, include_ignored: bool = False) -> bool:
    """A verifier can leave untracked reports even in a clean checkout."""
    args = ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"]
    if include_ignored:
        args.append("--ignored")
    status = sh_stdout(args, cwd=worktree)
    return any(entry and not (entry.startswith(("?? ", "!! ")) and _BUILD_OUTPUT.search(entry[3:]))
               for entry in status.split("\0"))


def stage_all(worktree: str | Path) -> bool:
    """True when a change is staged."""
    # An unborn Git fixture under build/ breaks add -A even before we can unstage it.
    # Keep tracked edits there, and still unstage additions the worker staged itself.
    sh(["git", "add", "-u"], cwd=worktree, check=True)
    exclude = [f":(exclude,glob,icase)**/{directory}/**" for directory in _BUILD_DIRS]
    sh(["git", "add", "-A", "--", ".", *exclude], cwd=worktree, check=True)
    # --no-renames: a tracked file deleted while an identical one appears under build/ is a rename,
    # which --diff-filter=A misses; the branch guard would then reject every attempt's commit.
    added = sh_stdout(["git", "diff", "--cached", "--no-renames", "--name-only", "--diff-filter=A", "-z"],
                      cwd=worktree)
    stray = [p for p in added.split("\0") if p and _BUILD_OUTPUT.search(p)]
    # Paths on stdin: build/ can hold more files than a command line takes. Literal: as globs,
    # `build/a[1].txt` would also unstage a tracked edit to `build/a1.txt`.
    if stray:
        sh(["git", "--literal-pathspecs", "reset", "-q", "--pathspec-from-file=-", "--pathspec-file-nul"],
           cwd=worktree, check=True, input="\0".join(stray))
    rc, _ = sh(["git", "diff", "--cached", "--quiet"], cwd=worktree)
    return rc != 0


def commit_all(worktree: str | Path, message: str) -> bool:
    if not stage_all(worktree):
        return False
    sh(["git", "commit", "-m", message], cwd=worktree, check=True)
    return True


def _build_patterns():
    # Git folds case only where core.ignorecase is set. Match _BUILD_OUTPUT everywhere.
    return ["".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in d) + "/" for d in _BUILD_DIRS]


def check_nested_repositories(worktree: str | Path) -> None:
    # Even ignored directories can contain repositories hidden from git status.
    def unreadable(error):
        raise SetupError(f"Cannot inspect checkout: {error}") from error

    wt = Path(worktree)
    for root, dirs, files in os.walk(wt, onerror=unreadable):
        if Path(root) == wt:
            if ".git" in dirs:
                dirs.remove(".git")
        elif (".git" in dirs or ".git" in files
              or ("HEAD" in files and "objects" in dirs and "refs" in dirs)):
            raise SetupError(f"Pre-existing nested repository in {root}. Inspect it before continuing.")


def remove_worktree(repo: Path, wt: Path) -> None:
    try:
        if not wt.is_dir() or wt.is_symlink():
            raise SetupError(f"Unexpected path {wt.name}. Inspect it before starting again.")
        if not any(wt.iterdir()):
            return  # git worktree add accepts an empty directory
        if not (wt / ".git").is_file():
            raise SetupError(f"Unknown directory {wt.name}. Inspect it before starting again.")
        if worktree_edits(wt, include_ignored=True):
            raise SetupError(f"Existing worktree {wt.name} has edits or ignored files. Inspect it before starting again.")
        check_nested_repositories(wt)
        # Let Git check again and refuse unknown edits, even if they appeared since status.
        with tempfile.TemporaryDirectory() as directory:
            excludes = Path(directory) / "exclude"
            excludes.write_text("\n".join(_build_patterns()) + "\n", encoding="ascii")
            sh(["git", "-c", f"core.excludesFile={excludes}", "worktree", "remove", str(wt)], cwd=repo, check=True)
    except SetupError:
        raise
    except (OSError, RuntimeError) as error:
        raise SetupError(f"Cannot safely remove worktree {wt.name}. Inspect git worktree list, locks, "
                         "submodules and local files before starting again.") from error


def discard_changes(worktree: str | Path, *, nested: bool = False) -> None:
    """Back to HEAD. Untracked files go too, but not ignored ones nor the build output commit_all
    leaves out when the repo doesn't ignore it: the verifier reports in build/ are read later
    (source_roles, the reviewer's verified IDEs)."""
    sh(["git", "reset", "-q", "--hard", "HEAD"], cwd=worktree, check=True)
    keep = [arg for pattern in _build_patterns() for arg in ("-e", pattern)]
    sh(["git", "clean", "-ffdq" if nested else "-fdq", *keep], cwd=worktree, check=True)


def head_sha(worktree: str | Path) -> str:
    return sh_stdout(["git", "rev-parse", "HEAD"], cwd=worktree).strip()


def changed_lines(worktree: str | Path, range_: str) -> list[int]:
    """[added, removed], binary files as none. [] when git fails: only the log and the retrospective use it."""
    try:
        rows = [ln.split("\t") for ln in sh_stdout(["git", "diff", "--numstat", range_], cwd=worktree).splitlines()]
        return [sum(int(row[i]) for row in rows if row[i] != "-") for i in (0, 1)]
    except (RuntimeError, ValueError, IndexError):
        return []


def commits_ahead(worktree: str | Path, base_ref: str) -> int:
    return int(sh_stdout(["git", "rev-list", "--count", f"{base_ref}..HEAD"], cwd=worktree).split()[0])


# gradle.properties is left out: bump_versions edits it, and it holds no verifier IDEs.
_BUILD_SCRIPT = re.compile(r"(^|/)[^/]*\.gradle(\.kts)?$|(^|/)buildSrc/|^gradle/")


def build_scripts_changed(worktree: str | Path, base_ref: str) -> bool:
    names = sh_stdout(["git", "diff", "--name-only", base_ref], cwd=worktree).splitlines()
    return any(_BUILD_SCRIPT.search(n) for n in names)


def rev(cwd: str | Path, ref: str) -> str:
    """The commit `ref` names, or "" when there is no such ref."""
    rc, out, _ = run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=cwd)
    return out.strip() if rc == 0 else ""


def public_url(url: str) -> str:
    """Without user info, which can be a token (`x-access-token:…@`, also from a url.insteadOf rewrite)."""
    return re.sub(r"^([a-z][a-z0-9+.-]*://)[^/]*@", r"\1", url.strip(), flags=re.I)


# git's URL forms on github.com: HTTPS, ssh:// (with a port) and scp-like.
# ssh.github.com is GitHub's SSH-over-443 host; gh takes neither alias for github.com by itself.
_HOST = r"(?:(?:www|ssh)\.)?github\.com"
_GITHUB_URL = re.compile(rf"(?:(?:https|ssh)://(?:[^/?#\s]*@)?{_HOST}(?::\d+)?/|(?:[^/@:\s]*@)?{_HOST}:)"
                         r"([\w.-]+)/([\w.-]+?)(?:\.git)?/?", re.I)
# A URL or the scp form only: git reads `github.com/o/r` as a local path.
_GITHUB_HOST = re.compile(rf"(?:https|ssh)://(?:[^/]*@)?{_HOST}(?:[:/]|$)|(?:[^/@:]*@)?{_HOST}:", re.I)


def github_repo(url: str) -> str:
    """owner/name of a github.com remote URL, "" for any other remote (notgithub.com, github.com.evil.com)."""
    m = _GITHUB_URL.fullmatch(url.strip())
    if not m or any(part in (".", "..") for part in m.groups()):
        return ""
    return f"{m.group(1)}/{m.group(2)}"


# Detection and publication each make nested gh calls. Scope the remote to the synchronous
# operation so concurrent graph runs never share a process-wide destination.
_active_remote = ContextVar("factory_remote", default=("origin", ""))


@contextmanager
def using_remote(remote: str, identity: str):
    token = _active_remote.set((remote, identity))
    try:
        yield
    finally:
        _active_remote.reset(token)


def current_remote() -> str:
    return _active_remote.get()[0]


def _ignore_case(cwd: str | Path) -> bool:
    default = "true" if os.name == "nt" else "false"
    return sh_stdout(["git", "config", "--bool", "--default", default, "--get", "core.ignorecase"],
                     cwd=cwd, timeout=60).strip() == "true"


def check_tracking_refs(cwd: str | Path, destinations: dict[str, str]) -> None:
    # Check before fetching: git can update one destination even when another is blocked.
    ignore_case = _ignore_case(cwd)
    refs = sh_stdout(["git", "for-each-ref", "--format=%(refname)", "refs/remotes/"], cwd=cwd)
    for branch, destination in destinations.items():
        target = destination.casefold() if ignore_case else destination
        for ref in refs.splitlines():
            existing = ref.casefold() if ignore_case else ref
            if existing.startswith(target + "/") or target.startswith(existing + "/"):
                raise SetupError(f"Local tracking ref {ref} blocks preparing branch {branch} at {destination}. "
                                 "Inspect and remove the conflicting ref if stale, or use a fresh checkout.")


def select_remote(cwd: str | Path, requested: str | None) -> str:
    names = sh_stdout(["git", "remote"], cwd=cwd, timeout=60).splitlines()
    if not names:
        raise SetupError("No remotes configured. Configure a remote first with git remote add NAME URL.")
    if requested is None:
        requested = "origin" if "origin" in names else names[0] if len(names) == 1 else None
    if not requested or requested.startswith("-") or requested not in names:
        raise SetupError(f"Choose a configured remote with --remote NAME (available: {', '.join(names)}).")
    if len(names) == 1:
        return requested
    ignore_case = _ignore_case(cwd)
    selected = requested.casefold() if ignore_case else requested
    for other in names:
        if other == requested:
            continue
        candidate = other.casefold() if ignore_case else other
        if candidate == selected or candidate.startswith(selected + "/") or selected.startswith(candidate + "/"):
            raise SetupError(f"Remotes {requested} and {other} overlap under refs/remotes/. "
                             "Rename one with git remote rename or use a separate checkout.")
    return requested


def _remote_urls(cwd: str | Path | None, remote: str, *flags: str) -> list[str]:
    """A failed lookup must never silently drop gh_env's pin."""
    rc, out, err = run(["git", "remote", "get-url", *flags, remote], cwd=cwd, timeout=60)
    if rc == 2:  # git: no such remote
        return []
    if rc != 0:
        raise RuntimeError(f"reading {remote}'s URL in {cwd} failed ({rc}):\n{tail(err)}")
    return [u.strip() for u in out.splitlines() if u.strip()]  # lines: a local path may hold spaces


def require_github_repo(url: str, remote: str) -> str:
    name = github_repo(url)
    if not name and _GITHUB_HOST.match(url.strip()):
        raise SetupError(f"{remote}'s URL {public_url(url)} is on github.com, but names no owner/repository.")
    if not name:
        raise SetupError(f"{remote} must use a github.com repository over HTTPS or SSH.")
    return name


def gh_env(cwd: str | Path | None) -> dict[str, str]:
    """The environment for a gh call that names no repository: the selected remote's repository on github.com. Without
    it gh picks among all of the checkout's remotes, and in a fork's clone (`gh repo fork` marks upstream
    gh-resolved=base) that's the parent, which would get the run's PRs and labels (docs/design.md, "Agent
    code runs without publish rights"). GH_HOST too: an inherited one redirects gh even with GH_REPO set."""
    remote, identity = _active_remote.get()
    if "/" in identity:
        name = identity
    else:
        urls = _remote_urls(cwd, remote)
        name = require_github_repo(urls[0] if urls else "", remote)
    return {**os.environ, "GH_REPO": name, "GH_HOST": "github.com"}


def _gh_repo_name(spec: str) -> str:
    """GH_REPO's [github.com/]OWNER/REPO or URL as owner/name in lower case, "" for another host."""
    if name := github_repo(spec):
        return name.lower()
    parts = spec.strip().split("/")
    if len(parts) == 3 and parts[0].lower() == "github.com":
        parts = parts[1:]
    return "/".join(parts).lower() if len(parts) == 2 and all(parts) else ""


def check_remote(cwd: str | Path, remote: str, expected: str = "", repo_url: str | None = None) -> str:
    """Return a credential-free identity. Legacy checkpoints have no expected identity."""
    fetch = _remote_urls(cwd, remote)
    pushes = _remote_urls(cwd, remote, "--push", "--all") if fetch else []
    if not fetch or not pushes:
        raise SetupError(f"Missing remote {remote}; check --remote and the checkout.")
    # A new remote can overlap the selected tracking namespace without changing either URL.
    select_remote(cwd, remote)
    name = require_github_repo(fetch[0], remote)
    # Hosted clones are cached by repository name, which different owners can share.
    if repo_url:
        requested = require_github_repo(repo_url, "repo_url")
        if requested.lower() != name.lower():
            raise SetupError("The cached checkout's remote does not match repo_url.")
    identity = name.lower()
    if expected and expected != identity:
        raise SetupError(f"Remote {remote} changed since detection; restore the original repository.")
    pinned = os.environ.get("GH_REPO", "").strip()
    if pinned and _gh_repo_name(pinned) != name.lower():
        raise SetupError(f"GH_REPO is {public_url(pinned)}, but the run pushes to {remote} ({name}); unset "
                         f"GH_REPO or set it to {name}.")
    # The strict parser: git reads `a/fork` or `github.com/a/fork.git` as a local path.
    if other := [u for u in pushes if github_repo(u).lower() != name.lower()]:
        raise SetupError(f"{remote} pushes to {public_url(other[0])} but fetches from {name}; the run reads "
                         f"PRs from one and pushes to the other. Remove remote.{remote}.pushurl or point it "
                         f"at the same repository.")
    return identity


def default_branch(cwd: str | Path) -> str:
    """From the API: a scheduled run's event payload doesn't reliably carry the repository, and a CI
    checkout has no origin/HEAD."""
    # gh repo view can ignore GH_REPO in a fork checkout (docs/history.md, 2026-12-22).
    env = gh_env(cwd)
    name = sh_stdout(["gh", "api", "repos/{owner}/{repo}", "--jq", ".default_branch // empty"],
                     cwd=cwd, timeout=300, env=env).strip()
    if not name:
        raise SetupError(f"No default branch found for the repository in {cwd}; pass --base.")
    return name


def remote_ref_exists(remote: str, ref: str, cwd: str | Path | None) -> bool:
    """Full ref name, e.g. refs/heads/compat/263.1.2. Raises when the remote can't be read: an
    error must not look like "already handled", which would skip the target silently."""
    rc, out, err = run(["git", "ls-remote", "--exit-code", remote, ref], cwd=cwd, timeout=300)
    if rc == 2:  # --exit-code: no matching ref
        return False
    if rc != 0:
        raise RuntimeError(f"git ls-remote {remote} {ref} failed ({rc}):\n{tail(out + err)}")
    return any(line.split("\t")[-1] == ref for line in out.splitlines())


# ---------------------------------------------------------------- GitHub PRs

def _gh_pr_list(args: list[str], cwd: str | Path | None, repo: str | None) -> list[dict]:
    out = sh_stdout(["gh", "pr", "list", *args, *(["--repo", repo] if repo else [])], cwd=cwd, timeout=300,
                    env=None if repo else gh_env(cwd))
    return json.loads(out or "[]")


# A maintainer's way to rerun a build, keeping its PR as a reference: GitHub can't delete a PR, and
# renaming its branch closes it but may leave its old head name (2026-11-27).
IGNORE_LABEL = "compat-factory-ignore"


def ignored(pr: dict) -> bool:
    return any(label.get("name") == IGNORE_LABEL for label in pr.get("labels") or [])


def handles_build(pr: dict) -> bool:
    """Any state: a merged PR's branch is often deleted, and a closed one means the maintainer said no.
    Except a closed, unmerged PR labelled IGNORE_LABEL. An open one still counts, as the run would push
    over its branch; a merged one too, or the merged build would get a second PR."""
    return pr.get("state") != "CLOSED" or not ignored(pr)


def _own_prs(args: list[str], fields: str, cwd: str | Path | None, repo: str | None) -> list[dict]:
    """This repo's PRs only: anyone can open one from a fork's branch of the same name, which would
    otherwise count as the factory's (a build handled, a paused draft to resume)."""
    prs = _gh_pr_list([*args, "--json", f"{fields},isCrossRepository"], cwd, repo)
    return [p for p in prs if not p.get("isCrossRepository")]


def branch_prs(branch: str, cwd: str | Path | None, repo: str | None = None) -> list[dict]:
    """Every PR from `branch`; gh pages past its first 30 up to the limit."""
    return _own_prs(["--head", branch, "--state", "all", "--limit", "500"], "number,state,labels,url", cwd, repo)


def open_prs(cwd: str | Path | None, repo: str | None = None) -> list[dict]:
    return _own_prs(["--state", "open", "--limit", "200"], "number,headRefName,headRefOid,url,labels", cwd, repo)


def head_prs(branch: str, cwd: str | Path | None, state: str = "open") -> list[dict]:
    """Filter by branch on GitHub because a repo-wide list can miss one."""
    return _gh_pr_list(["--head", branch, "--state", state, "--limit", "100", "--json",
                        "number,state,headRefName,headRefOid,baseRefName,isCrossRepository,url"], cwd, None)


_PR_FIELDS = "number,url,state,isDraft,labels,headRefName,headRefOid,baseRefName,title,body"


def labelled_prs(label: str, cwd: str | Path | None, repo: str | None = None) -> list[dict]:
    """Open PRs with `label`, oldest first."""
    prs = _own_prs(["--state", "open", "--label", label, "--limit", "100"], _PR_FIELDS, cwd, repo)
    return sorted(prs, key=lambda p: p["number"])


def pr_view(number: int, cwd: str | Path | None) -> dict:
    out = sh_stdout(["gh", "pr", "view", str(number), "--json", _PR_FIELDS], cwd=cwd, timeout=300, env=gh_env(cwd))
    return json.loads(out)


def has_label(pr: dict, name: str) -> bool:
    return any(label.get("name") == name for label in pr.get("labels") or [])


def gh_api(path: str, cwd: str | Path, method: str = "GET", payload: dict | None = None) -> str:
    """REST, not `gh pr edit`, which needs a read:project scope (docs/gotchas.md). The payload goes on
    stdin: a PR body can exceed the Windows command-line limit. `{owner}/{repo}` in the path is the
    selected repository (gh_env)."""
    cmd = ["gh", "api", "-X", method, path] + (["--input", "-"] if payload is not None else [])
    return sh_stdout(cmd, cwd=cwd, timeout=300, input=json.dumps(payload) if payload is not None else None,
                     env=gh_env(cwd))


def update_pr(number: int, cwd: str | Path, **fields: str) -> None:
    gh_api(f"repos/{{owner}}/{{repo}}/pulls/{number}", cwd, "PATCH", fields)


def comments_text(number: int, cwd: str | Path) -> str:
    """Every comment body on a PR, joined: enough to find a marker in."""
    return sh_stdout(["gh", "api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{number}/comments",
                      "--jq", ".[].body"], cwd=cwd, timeout=300, env=gh_env(cwd))


def comment_pr(number: int, cwd: str | Path, body: str) -> None:
    gh_api(f"repos/{{owner}}/{{repo}}/issues/{number}/comments", cwd, "POST", {"body": body})


def add_label(number: int, cwd: str | Path, name: str, description: str = "") -> None:
    rc, out, err = run(["gh", "api", "-X", "POST", "repos/{owner}/{repo}/labels", "--input", "-"], cwd=cwd,
                       timeout=300, input=json.dumps({"name": name, "color": "c5def5", "description": description}),
                       env=gh_env(cwd))
    if rc != 0 and "already_exists" not in out + err:  # 422 already_exists: created by an earlier run
        raise RuntimeError(f"creating label {name} failed ({rc}):\n{tail(out + err)}")
    gh_api(f"repos/{{owner}}/{{repo}}/issues/{number}/labels", cwd, "POST", {"labels": [name]})


def remove_label(number: int, cwd: str | Path, name: str) -> None:
    rc, out, err = run(["gh", "api", "-X", "DELETE", f"repos/{{owner}}/{{repo}}/issues/{number}/labels/{name}"],
                       cwd=cwd, timeout=300, env=gh_env(cwd))
    if rc != 0 and "Label does not exist" not in out + err:  # 404: removed already (a retry)
        raise RuntimeError(f"removing label {name} failed ({rc}):\n{tail(out + err)}")


def parse_pr_url(text: str) -> str:
    urls = re.findall(r"https://\S+/pull/\d+", text)
    if not urls:
        raise RuntimeError(f"No PR URL in gh output:\n{tail(text, 20)}")
    return urls[-1]
