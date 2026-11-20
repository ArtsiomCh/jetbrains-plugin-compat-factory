"""Deterministic repo operations: no LLM and no LangGraph, so they are unit-testable alone."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

# Problems that must be gone before the change can ship. invalid-plugin is blocking here because
# verifyPlugin's default failureLevel (COMPATIBILITY_PROBLEMS only, IntelliJ Platform Gradle Plugin
# 2.18.1) lets an invalid plugin exit 0.
BLOCKING_KINDS = {"build", "compatibility", "invalid-plugin"}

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


def sh(cmd: list[str], cwd: str | Path | None = None, timeout: int = 3600,
       check: bool = False, input: str | None = None) -> tuple[int, str]:
    # Windows CreateProcess finds only .exe on PATH; npm CLIs like codex are .cmd shims.
    # Bare names only: a relative path like ./gradlew would resolve against our cwd, not `cwd`.
    if not any(sep in cmd[0] for sep in "/\\"):
        cmd = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    # Explicit UTF-8: the Windows default (cp1252) can't encode every diff or agent output.
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, input=input)
    out = p.stdout + p.stderr
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({p.returncode}):\n{tail(out)}")
    return p.returncode, out


def tail(text: str, lines: int = 120) -> str:
    return "\n".join(text.splitlines()[-lines:])


def branch_of(build: str) -> int:
    """'253.28294.334' -> 253, '253.*' -> 253."""
    return int(build.strip().split(".")[0])


# ---------------------------------------------------------------- gradle.properties

def _prop_re(key: str) -> re.Pattern[str]:
    return re.compile(rf"^(\s*{re.escape(key)}\s*=[ \t]*)(.*)$", re.M)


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

def parse_verifier_reports(root: Path, max_lines: int = 40) -> list[dict]:
    """Collect problems from build/reports/pluginVerifier/<ide>/plugins/<id>/<version>/<category>.txt."""
    problems: list[dict] = []
    if not root.exists():
        return problems
    for f in sorted(root.glob("**/*.txt")):
        kind = REPORT_KINDS.get(f.stem)
        if not kind:
            continue
        lines = [ln.rstrip() for ln in f.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        src = str(f.relative_to(root))
        problems += [{"kind": kind, "text": ln, "source": src} for ln in lines[:max_lines]]
        if len(lines) > max_lines:
            problems.append({"kind": kind, "source": src,
                             "text": f"... {len(lines) - max_lines} more lines in {f.name}"})
    return problems


def has_blocking(problems: list[dict]) -> bool:
    return any(p["kind"] in BLOCKING_KINDS for p in problems)


# ---------------------------------------------------------------- guards on the agent's diff

def guard_checks(diff: str) -> list[str]:
    """Hard rules the coding agent cannot talk its way around. Returns violations."""
    issues: list[str] = []
    current = ""
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1]
            if current.startswith(".github/"):
                issues.append(f"CI config touched: {current}")
        elif line.startswith("deleted file mode") and "/test/" in f"/{current}":
            issues.append(f"Test file deleted: {current}")
        elif re.match(r"^[+-]\s*pluginSinceBuild\s*=", line):
            issues.append("pluginSinceBuild changed (factory must not narrow compatibility)")
        elif line.startswith("+") and not line.startswith("+++") and re.search(r"@(Ignore|Disabled)\b", line):
            issues.append(f"Test disabled in {current}")
    return sorted(set(issues))


# ---------------------------------------------------------------- git

# Never commit build output, even if the repo's .gitignore misses it.
COMMIT_EXCLUDES = [":(exclude)build", ":(exclude).gradle", ":(exclude).intellijPlatform",
                   ":(exclude)**/build/**"]


def commit_all(worktree: str | Path, message: str) -> bool:
    sh(["git", "add", "-A", "--", ".", *COMMIT_EXCLUDES], cwd=worktree, check=True)
    rc, _ = sh(["git", "diff", "--cached", "--quiet"], cwd=worktree)
    if rc == 0:
        return False
    sh(["git", "commit", "-m", message], cwd=worktree, check=True)
    return True


def remote_branch_exists(remote: str, branch: str, cwd: str | Path | None) -> bool:
    _, out = sh(["git", "ls-remote", "--heads", remote, branch], cwd=cwd)
    return bool(out.strip())


def pr_exists(branch: str, cwd: str | Path | None, repo: str | None = None) -> bool:
    """Any state: a merged PR's branch is often deleted, and a closed one means the maintainer said no."""
    cmd = ["gh", "pr", "list", "--head", branch, "--state", "all", "--limit", "1",
           "--json", "number", "--jq", "length"]
    _, out = sh(cmd + (["--repo", repo] if repo else []), cwd=cwd, check=True)
    return int(out.split()[0]) > 0  # stdout comes first in sh's output


def commits_ahead(worktree: str | Path, base_ref: str) -> int:
    _, out = sh(["git", "rev-list", "--count", f"{base_ref}..HEAD"], cwd=worktree, check=True)
    return int(out.split()[0])
