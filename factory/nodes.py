"""Graph nodes. Each takes the state and returns a partial update."""
from __future__ import annotations

import itertools
import os
import re
import shutil
import time
from pathlib import Path

from langgraph.types import interrupt

from .agents import (LEFTOVERS_FILE, VERDICTS_FILE, asks_for_cleanup, build_codex_review_prompt,
                     build_fix_prompt, commit_message, goal_usages, new_commit_msg_file,
                     read_leftovers, review_diff, run_coding_agent, summarize_agent_output)
from .codex_pr_review import (REVIEW_REQUEST, codex_activity, codex_findings, has_any_activity,
                              post_reply, pr_number, read_verdicts, reply_text, review_outcome,
                              review_state)
from .jetbrains import latest_release, release_version
from .platform_sources import branch_of_coord, ensure_sources, is_complete, sources_root, version_of_branch
from .repo_ops import (GRADLE_RAN, MACHINE_FAILURE, NO_VERIFIER_IDE, SetupError, build_scripts_changed,
                       bump_gradle_properties, branch_of, build_tuple, commit_all, commits_ahead, get_prop, goal_texts, has_blocking, head_sha, open_prs,
                       parse_pr_url, parse_verifier_reports, pr_exists, remote_ref_exists, sh, sh_stdout,
                       tail, target_verified, untrusted_env, verified_builds, verified_ides)

WORK_ROOT = Path(os.environ.get("FACTORY_WORK_ROOT", "/tmp/compat-factory"))


def _base(state) -> str:
    return state.get("base_branch", "main")


def _repo(state) -> Path:
    """Local checkout; cloned from repo_url when running in a hosted runtime."""
    if state.get("repo_path"):
        return Path(state["repo_path"]).resolve()
    url = state["repo_url"]
    dest = WORK_ROOT / Path(url.rstrip("/").removesuffix(".git")).name
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        sh(["git", "clone", url, str(dest)], check=True)
    return dest


def checked_tag(build: str) -> str:
    """Marks a build verified with nothing to change. A tag, not a branch: one is pushed per
    checked build, and tags stay out of the branch list."""
    return f"compat-checked/{build}"


def _same_ide_version(head_ref: str, build: str) -> bool:
    if not head_ref.startswith("compat/"):
        return False
    try:
        return branch_of(head_ref.removeprefix("compat/")) == branch_of(build)
    except ValueError:
        return False


# ---------------------------------------------------------------- 1. what are we targeting?

def detect_target(state):
    """Every new build is checked, not just every new IDE version: bugfix and EAP builds can break
    APIs too. Skips a build already checked (tag), or shipped/rejected (a PR from its branch in any
    state), and waits while any compat PR for the same IDE version is still open."""
    version, build = state.get("target_version"), state.get("target_build")
    product = state.get("product_code", "IIU")
    if not build:
        version, build = latest_release(product, state.get("channel", "release"))
    elif state.get("channel", "release") == "release":
        # target_ide names a release by its version, so a bare build needs its own, and a version of
        # another build would verify an IDE other than the one recorded as checked.
        listed = release_version(product, build)
        if version and listed and version != listed:
            raise SetupError(f"Target version {version} doesn't match build {build}, which is {listed}.")
        version = version or listed
    version = version or f"build {build}"
    repo_url = state.get("repo_url")
    remote, cwd = repo_url or "origin", (None if repo_url else _repo(state))

    if state.get("also_fix"):
        # A manual cleanup run stays out of the daily bookkeeping: its own branch prefix (so its PR
        # neither marks the build handled nor makes daily runs wait), no tag check (the tag means
        # compatible at the default level), and it never pushes one. An open cleanup PR is skipped,
        # not reused: prepare_worktree starts from base, so pushing would drop commits added to it.
        branch = f"compat-cleanup/{build}"
        if open_cleanup := [p for p in open_prs(cwd, repo_url) if p["headRefName"] == branch]:
            return {"status": "already_handled", "target_build": build, "target_version": version,
                    "history": [f"cleanup PR {open_cleanup[0]['url']} is still open; nothing to do"]}
        return {"status": "running", "target_build": build, "target_version": version,
                "branch": branch, "attempts": 0,
                "history": [f"Cleanup of {', '.join(state['also_fix'])} usages on {version} "
                            f"(build {build}), branch {branch}"]}

    branch = f"compat/{build}"
    if remote_ref_exists(remote, f"refs/tags/{checked_tag(build)}", cwd):
        handled = f"build {build} was already checked (tag {checked_tag(build)})"
    elif pr_exists(branch, cwd, repo_url):
        handled = f"a PR from {branch} already exists (open, merged or closed)"
    elif pending := [p for p in open_prs(cwd, repo_url) if _same_ide_version(p["headRefName"], build)]:
        handled = f"waiting for the open PR {pending[0]['url']} for the same IDE version"
    else:
        handled = None
    if handled:
        return {"status": "already_handled", "target_build": build, "target_version": version,
                "history": [f"{handled}; nothing to do"]}

    return {"status": "running", "target_build": build, "target_version": version,
            "branch": branch, "attempts": 0,
            "history": [f"Target {version} (build {build}) on branch {branch}"]}


# ---------------------------------------------------------------- 2. isolated worktree

def prepare_worktree(state):
    repo = _repo(state)
    # A cleanup run and a compat run for the same build must not share a worktree. Compat runs keep
    # the original <repo>-<build> name: a worktree left there by an earlier run still has the branch
    # checked out, and `worktree add -B` refuses it unless this path removes it first.
    kind = "cleanup-" if state.get("also_fix") else ""
    wt = repo.parent / ".compat-worktrees" / f"{repo.name}-{kind}{state['target_build']}"
    sh(["git", "fetch", "--prune", "origin"], cwd=repo, check=True)
    # Always fresh: a leftover worktree holds an older run's commits on an older base. A resumed
    # run never gets here again, because the checkpoint is past this node.
    if wt.exists():
        sh(["git", "worktree", "remove", "--force", str(wt)], cwd=repo)
        shutil.rmtree(wt, ignore_errors=True)
    sh(["git", "worktree", "prune"], cwd=repo, check=True)
    sh(["git", "worktree", "add", "-B", state["branch"], str(wt), f"origin/{_base(state)}"],
       cwd=repo, check=True)
    return {"worktree": str(wt), "history": [f"Worktree {wt}"]}


# ---------------------------------------------------------------- 3. deterministic bump

def bump_versions(state):
    wt = Path(state["worktree"])
    props = wt / "gradle.properties"
    if not props.exists():
        return {"history": ["No gradle.properties; leaving version ranges to the agent"]}
    text, notes = bump_gradle_properties(props.read_text(), branch_of(state["target_build"]),
                                         state.get("platform_version"))
    props.write_text(text)
    commit_all(wt, f"Widen compatibility to {state['target_version']} ({state['target_build']})")
    return {"history": notes or ["Version range already covers the target"]}


# ---------------------------------------------------------------- 4. build + Plugin Verifier

def verify_command(wt: Path, windows: bool = os.name == "nt") -> list[str]:
    # Absolute path: Windows CreateProcess resolves a relative program against the parent's
    # directory, not cwd, and can't run the POSIX `gradlew` script at all.
    args = ["--no-daemon", "--console=plain", "buildPlugin", "test", "verifyPlugin"]
    if windows:
        return [str(wt / "gradlew.bat"), *args]
    wrapper = wt / "gradlew"
    # Repos committed from Windows store gradlew without the executable bit (mode 100644), so
    # exec fails with EACCES on Linux CI (TerminaLinker, 2026-11-20). sh runs it either way.
    launcher = [str(wrapper)] if os.access(wrapper, os.X_OK) else ["sh", str(wrapper)]
    return [*launcher, *args]


_RELEASE_VERSION = re.compile(r"^\d{4}\.\d+(\.\d+)*$")


def target_ide(state) -> str:
    """The IDE a plugin's pluginVerification block should resolve (repo_ops.TARGET_IDE_ENV). A
    release by its version: the installer of 2026.3.0.1 is published under that name, not its build.
    An EAP build, or a run given only --target-build, by the build number."""
    version = state.get("target_version") or ""
    if state.get("channel", "release") == "release" and _RELEASE_VERSION.match(version):
        return version
    return state["target_build"]


def verify(state):
    wt = Path(state["worktree"])
    reports = wt / "build" / "reports" / "pluginVerifier"
    shutil.rmtree(reports, ignore_errors=True)  # no stale reports from the previous attempt

    cmd = state.get("verify_cmd") or verify_command(wt)
    if not Path(cmd[0]).is_absolute() and (wt / cmd[0]).exists():  # see verify_command
        cmd = [str(wt / cmd[0]), *cmd[1:]]
    # Gradle runs build code the agent may have edited: no GitHub or AI credentials.
    rc, out = sh(cmd, cwd=wt, timeout=2 * 3600, env=untrusted_env(target_ide=target_ide(state)))
    # Only for the default command: a custom verify_cmd needn't print Gradle's markers.
    if rc != 0 and not state.get("verify_cmd") and not GRADLE_RAN.search(out):
        raise SetupError(f"Gradle didn't start (exit {rc}). Fix the environment (e.g. JAVA_HOME) "
                         f"and start a new run:\n{tail(out, 20)}")
    if rc != 0 and (m := MACHINE_FAILURE.search(out)):
        raise SetupError(f"The build machine failed, not the plugin ({m.group(0)}). Fix it and "
                         f"start a new run:\n{build_failure_excerpt(out)}")
    # Not per attempt: Gradle stops at the first failed task, so this shows up only once compile and
    # tests pass, often after a fix. A block the agent may have broken goes back to it as a build
    # problem. A custom command may print the phrase from a step that isn't the verdict.
    if (rc != 0 and not state.get("verify_cmd") and NO_VERIFIER_IDE.search(out)
            and not build_scripts_changed(wt, f"origin/{_base(state)}")):
        raise SetupError("verifyPlugin has no IDE to check. Add or fix the pluginVerification { ides { ... } } "
                         "block: the target from the compatFactoryTargetIde property, and the since-build's branch "
                         "(docs/operations.md, \"Verify against your setup\"). Then start a new run:\n"
                         f"{build_failure_excerpt(out)}")
    goal_kinds = frozenset(state.get("also_fix", []))
    problems = parse_verifier_reports(reports, uncapped=goal_kinds)
    if rc != 0 and not has_blocking(problems):
        problems.append({"kind": "build", "text": tail(out, 80), "source": "gradle"})
    elif rc == 0 and not target_verified(reports, state["target_build"]):
        seen = ", ".join(verified_builds(reports)) or "none"
        problems.append({"kind": "unverified", "source": "verifier", "text":
                         f"No Plugin Verifier report for build {state['target_build']} or a newer "
                         f"{branch_of(state['target_build'])} build (verified: {seen}). Verify the "
                         f"compatFactoryTargetIde property ({target_ide(state)}) in pluginVerification ides "
                         "(docs/operations.md, \"Verify against your setup\")."})

    counts: dict[str, int] = {}
    for p in problems:
        counts[p["kind"]] = counts.get(p["kind"], 0) + 1
    history = [f"Verify (attempt {state.get('attempts', 0)}): exit {rc}, problems {counts or 'none'}"]
    if any(p["kind"] == "build" for p in problems):
        history.append(build_failure_excerpt(out))  # the run log is often all a CI run leaves
    update = {"build_ok": rc == 0, "problems": problems,
              "has_changes": commits_ahead(wt, f"origin/{_base(state)}") > 0}
    # What the fixes answer, for the reviewer: the first verify, plus the first verifier notices when
    # the build failed before the verifier ran (a cleanup's deprecations only show up then).
    start = state.get("start_problems")
    if start is None:
        update["start_problems"] = problems
    elif (state.get("phase") != "codex_review" and all(p["kind"] == "build" for p in start)
          and (notices := [p for p in problems if p["kind"] != "build"])):
        update["start_problems"] = start + notices
    if goal_kinds and rc == 0 and not has_blocking(problems):
        update.update(goal_progress(state, len(goal_texts(problems, goal_kinds))))
        history.append(f"Goal usages ({', '.join(sorted(goal_kinds))}): {update['goal_count']}, "
                       f"{update['goal_baseline']} at the start")
    return {**update, "history": history}


def goal_progress(state, count: int) -> dict:
    """Only clean verifies count: a failed build leaves no reports, which would read as zero."""
    return {"goal_count": count, "goal_prev": state.get("goal_count"),
            "goal_baseline": state.get("goal_baseline", count)}


def build_failure_excerpt(out: str, max_lines: int = 25) -> str:
    """Gradle's failed tests and "What went wrong" section, else the output's tail."""
    lines = out.splitlines()
    failed_tests = [ln for ln in lines if re.match(r"^\S.* > .* FAILED$", ln)]
    wrong: list[str] = []
    for i, ln in enumerate(lines):
        if ln.startswith("* What went wrong:"):
            wrong = list(itertools.takewhile(lambda l: not l.startswith("* Try:"), lines[i:]))
            break
    picked = failed_tests[:10] + wrong
    return "Build failure:\n" + "\n".join((picked or lines[-max_lines:])[:max_lines])


# ---------------------------------------------------------------- 5. coding agent

IDEA_PRODUCTS = ("IU", "IC")  # other IDEs' build numbers have no IDEA sources jar
ROLE_TEXT = {"target": "target", "oldest": "oldest supported"}


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


def source_roles(state) -> dict[str, list[str]]:
    """Coordinates to try per role, best first. The oldest supported branch is the lowest of the
    oldest verified IDE, platformVersion and pluginSinceBuild, so it is found also when the build
    failed before the verifier ran or the verifier checks only the target's branch."""
    wt, target = Path(state["worktree"]), state["target_build"]
    roles = {"target": _dedupe([target, state.get("target_version") or ""])}
    ides = verified_ides(wt / "build" / "reports" / "pluginVerifier")
    props = (wt / "gradle.properties").read_text() if (wt / "gradle.properties").exists() else ""
    idea = sorted((b for p, b in ides if p in IDEA_PRODUCTS), key=build_tuple)
    candidates = idea[:1] + [get_prop(props, "platformVersion") or ""]
    candidates += [version_of_branch(b) for b in (branch_of_coord(c) for c in
                   [get_prop(props, "pluginSinceBuild") or "", *(b for p, b in ides if p not in IDEA_PRODUCTS)]) if b]
    branches = [(b, c) for c in candidates if c and (b := branch_of_coord(c))]
    if branches and (oldest := min(b for b, _ in branches)) < branch_of(target):
        roles["oldest"] = _dedupe([c for b, c in branches if b == oldest] + [version_of_branch(oldest)])
    return roles


def platform_sources(state) -> dict:
    """A state update with the sources per role, or {} when nothing changed. A role is resolved
    once per branch, available or not (no download per attempt): a later verify that adds the exact
    build doesn't fetch the branch again. A cache entry deleted meanwhile (a resumed run) is fetched
    again."""
    root = sources_root()
    if root is None:
        return {} if "platform_sources" in state else {
            "platform_sources": {}, "history": ["Platform sources: off (FACTORY_PLATFORM_SOURCES=none)"]}
    known, resolved, notes = state.get("sources_resolved") or {}, {}, []
    for role, coords in source_roles(state).items():
        branch, prev = branch_of_coord(coords[0]), known.get(role)
        if prev and prev["branch"] == branch and (prev["path"] is None or is_complete(prev["path"])):
            resolved[role] = prev
            continue
        try:
            path, used = ensure_sources(coords, root)
            resolved[role] = {"branch": branch, "label": f"{used}, {ROLE_TEXT[role]}", "path": str(path)}
        except Exception as e:  # optional: never fail the fix or the review over it
            resolved[role] = {"branch": branch, "label": "", "path": None}
            notes.append(f"Platform sources for the {ROLE_TEXT[role]} build ({coords[0]}) unavailable: "
                         f"{type(e).__name__}: {e}")
    if resolved == known and "platform_sources" in state:
        return {}
    sources = {r["label"]: r["path"] for r in resolved.values() if r["path"]}
    found = ", ".join(label.split(",")[0] for label in sources) or "none"
    return {"sources_resolved": resolved, "platform_sources": sources,
            "history": [f"Platform sources: {found}", *notes]}


def fix(state):
    attempt = state.get("attempts", 0) + 1
    msg_file = new_commit_msg_file()
    sources = platform_sources(state)
    state = {**state, **sources}
    rc, out = run_coding_agent(state["worktree"], build_fix_prompt(state, msg_file),
                               read_dirs=list((state.get("platform_sources") or {}).values()),
                               target_ide=target_ide(state))
    # Before commit_all, and only when the prompt asked for the file: a plugin could track one.
    reasons = (read_leftovers(Path(state["worktree"]) / LEFTOVERS_FILE, goal_usages(state))
               if asks_for_cleanup(state) else {})
    if state.get("phase") == "codex_review":  # attempts restarted at 0 there; don't reuse the numbers
        fallback = f"Fix the Codex review changes (agent attempt {attempt})"
        trailer = f"Factory-Step: Codex review fix, attempt {attempt}"
    else:
        what = (f"Remove {', '.join(state['also_fix'])} API usages" if state.get("also_fix")
                else f"Fix compatibility with {state['target_version']}")
        fallback, trailer = f"{what} (agent attempt {attempt})", f"Factory-Attempt: {attempt}"
    message = commit_message(Path(state["worktree"]) / msg_file, fallback, trailer)
    changed = commit_all(state["worktree"], message)
    outcome = f"committed: {message.splitlines()[0]}" if changed else "no changes"
    history = [*sources.get("history", []), f"Agent attempt {attempt}: exit {rc}, {outcome}"]
    if out.strip():
        history.append(summarize_agent_output(out))
    update = {"attempts": attempt, "decision": {},  # the maintainer's note has been used
              "history": history}
    update.update({k: v for k, v in sources.items() if k != "history"})
    if reasons:
        update["leftover_reasons"] = {**state.get("leftover_reasons", {}), **reasons}
    return update


# ---------------------------------------------------------------- 6. independent review

def review(state):
    # A bump-only change reaches review without a fix; guard checks alone need no sources.
    sources = platform_sources(state) if os.environ.get("FACTORY_REVIEWER", "codex") != "none" else {}
    state = {**state, **sources}
    base = f"origin/{_base(state)}"
    _, diff = sh(["git", "diff", f"{base}...HEAD"], cwd=state["worktree"])
    # Newest first: a cut keeps the reasoning of the latest attempt, which answers the last review.
    _, commits = sh(["git", "log", "--format=commit %h%n%B", f"{base}..HEAD"], cwd=state["worktree"])
    result = review_diff(diff, state, commits.strip())
    update = {"review": result, "history": [*sources.get("history", []),
                                            f"Review: {result['verdict']} ({len(result['concerns'])} concerns)"]}
    update.update({k: v for k, v in sources.items() if k != "history"})
    return update


# ---------------------------------------------------------------- 7. human gate

def human_gate(state):
    # Nothing with side effects before interrupt(): the node re-runs from the top on resume.
    _, stat = sh(["git", "diff", "--stat", f"origin/{_base(state)}...HEAD"], cwd=state["worktree"])
    decision = interrupt({
        "question": f"Open a PR for {state['target_version']} compatibility?",
        "branch": state["branch"],
        "worktree": state["worktree"],
        "diffstat": stat,
        "review": state.get("review"),
        "non_blocking": sorted({p["kind"] for p in state.get("problems", [])}),
        "resume_with": {"action": "approve | revise | reject", "note": "optional, used by revise"},
    })
    return {"decision": decision, "history": [f"Maintainer: {decision.get('action')}"]}


# ---------------------------------------------------------------- 8. ship / escalate

def _pr_body(state, header: str) -> str:
    review = state.get("review") or {}
    lines = [header, "", f"**Review:** {review.get('verdict', 'n/a')} - {review.get('summary', '')}"]
    lines += [f"- {c}" for c in review.get("concerns", [])]
    if (kinds := state.get("also_fix")) and "goal_baseline" in state:
        baseline, problems = state["goal_baseline"], state.get("problems", [])
        if not state.get("build_ok") or has_blocking(problems):
            # A failed build leaves no reports, so the current findings would read as all removed.
            lines += ["", f"**Usages removed:** unknown for the final commit (it didn't verify); "
                          f"{baseline - state.get('goal_count', baseline)} of {baseline} "
                          f"({', '.join(kinds)}) at the last clean verify"]
            left = []
        else:
            left = sorted(goal_texts(problems, kinds))
            lines += ["", f"**Usages removed:** {baseline - len(left)} of {baseline} ({', '.join(kinds)})"]
        reasons = state.get("leftover_reasons", {})
        if left:
            lines += ["", "**Left in place:**"]
            lines += [f"- `{t}`: {reasons.get(t) or 'no reason given'}" for t in left[:50]]
    leftover = [p for p in state.get("problems", []) if p["kind"] != "build"]
    if leftover:
        lines += ["", "<details><summary>Verifier findings</summary>", "", "```"]
        lines += [f"[{p['kind']}] {p['text']}" for p in leftover[:100]] + ["```", "</details>"]
    lines += ["", "<details><summary>Factory log</summary>", ""]
    lines += [f"- {h.splitlines()[0]}" for h in state.get("history", []) if h.strip()]
    lines += ["</details>"]
    return "\n".join(lines)


def _push_and_pr(state, title: str, body: str, draft: bool) -> str:
    """Idempotent, so the node can be retried or resumed after any step succeeded."""
    wt = state["worktree"]
    if state.get("also_fix"):
        # detect_target's open-PR check may be hours old (another run, or a PR reopened while this
        # one waited at the gate), and the lease below accepts a tip fetched after that PR's push.
        # A PR at our own HEAD is this node's earlier attempt (retry), not someone else's.
        head = head_sha(wt)
        if theirs := [p for p in open_prs(wt)
                      if p["headRefName"] == state["branch"] and p.get("headRefOid") != head]:
            raise RuntimeError(f"cleanup PR {theirs[0]['url']} was opened while this run worked; "
                               "not overwriting it")
    # --force-with-lease: a branch left by a run that died before opening its PR is factory-owned
    # (detect_target found no PR for it) and is replaced; the lease still refuses if the branch
    # moved since prepare_worktree's fetch.
    sh(["git", "push", "--force-with-lease", "-u", "origin", state["branch"]], cwd=wt, check=True)
    existing = [p for p in open_prs(wt) if p["headRefName"] == state["branch"]]
    if existing:
        return existing[0]["url"]
    out = sh_stdout(["gh", "pr", "create", "--base", _base(state), "--head", state["branch"],
                     "--title", title, "--body", body] + (["--draft"] if draft else []), cwd=wt)
    return parse_pr_url(out)


def open_pr(state):
    v, kinds = state["target_version"], state.get("also_fix")
    if kinds:
        title = f"Remove {', '.join(kinds)} API usages (verified on {v})"
        header = (f"Replaces {', '.join(kinds)} API usages reported by Plugin Verifier for {v} "
                  f"({state['target_build']}). Started manually with --also-fix.")
    else:
        title, header = f"Compatibility with {v}", f"Widens compatibility to {v} ({state['target_build']})."
    # Not a draft even under auto_gate: Codex's automatic review runs when a PR is opened for review,
    # and merging is the maintainer's gate.
    url = _push_and_pr(state, title, _pr_body(state, header), draft=False)
    update = {"pr_url": url, "status": "pr_opened", "history": [f"PR opened: {url}"]}
    if kinds:
        update["goal_at_pr"] = sorted(goal_texts(state.get("problems", []), kinds))
    return update


def escalate(state):
    v = state["target_version"]
    unverified = [p for p in state.get("problems", []) if p["kind"] == "unverified"]
    what = f"the {', '.join(state['also_fix'])} cleanup on {v}" if state.get("also_fix") else f"{v} compatibility"
    header = (f"The factory could not verify {v}: {unverified[0]['text']}" if unverified else
              f"The factory could not finish {what} after {state.get('attempts', 0)} agent attempts.")
    title = (f"[needs human] Remove {', '.join(state['also_fix'])} API usages ({v})" if state.get("also_fix")
             else f"[needs human] Compatibility with {v}")
    url = _push_and_pr(state, title, _pr_body(state, header), draft=True)
    return {"pr_url": url, "status": "escalated", "history": [f"Escalated as draft PR: {url}"]}


# ---------------------------------------------------------------- 9. Codex review on the PR

CODEX_POLL_SECONDS = 60
# Codex's automatic review didn't start on a PR the factory opened (TerminaLinker PR 1,
# 2026-11-22), though a "@codex review" comment did within seconds. Wait this long for the
# automatic one first, so a working trigger doesn't get a second, duplicate review.
CODEX_REQUEST_AFTER_SECONDS = 180


def wait_codex_review(state):
    minutes = state.get("codex_review_wait", 0)
    pr, wt = pr_number(state["pr_url"]), state["worktree"]
    head = head_sha(wt)  # open_pr pushed it; the review must be of this commit
    start = time.monotonic()
    deadline = start + minutes * 60
    # A quarter of a short wait, so the requested review still has time to finish.
    request_after = min(CODEX_REQUEST_AFTER_SECONDS, minutes * 60 / 4)
    last_error, requested_here, activity = "", False, None
    while True:
        try:  # a GitHub hiccup must not end the wait: the PR is open and won't be revisited
            activity = codex_activity(pr, wt)
            finished, inline, note = review_outcome(activity, head)
            if finished:
                break
            # `requested` also covers a request from an earlier attempt of this node (retry, resume).
            if (not requested_here and not activity["requested"] and not has_any_activity(activity)
                    and time.monotonic() - start >= request_after):
                sh_stdout(["gh", "pr", "comment", str(pr), "--body", REVIEW_REQUEST], cwd=wt, timeout=300)
                requested_here = True
        except RuntimeError as e:
            last_error = str(e).splitlines()[0]
        if time.monotonic() >= deadline:
            seen = review_state(activity["comments"], head) if activity else None
            why = (f"; review state {seen}" if seen is not None else
                   "; check Code review is on for the repo")
            why += f"; last GitHub error: {last_error}" if last_error else ""
            return {"codex_findings": [], "history": [f"No finished Codex review within {minutes} min{why}"]}
        time.sleep(CODEX_POLL_SECONDS)
    findings = codex_findings(inline)
    asked = f" (after the factory posted {REVIEW_REQUEST})" if requested_here else ""
    history = [f"Codex review: {len(findings)} inline comment(s){asked}"] + ([note] if note else [])
    return {"codex_findings": findings, "history": history}


def address_codex_review(state):
    wt, findings = state["worktree"], state["codex_findings"]
    # The pushed PR head, not local HEAD: on a re-run after the agent committed, HEAD would already
    # hold the unverified fix.
    pr_head = sh_stdout(["git", "rev-parse", f"origin/{state['branch']}"], cwd=wt).strip()
    msg_file = new_commit_msg_file()
    sources = platform_sources(state)  # this phase may run on a resumed checkpoint, hours later
    state = {**state, **sources}
    rc, out = run_coding_agent(wt, build_codex_review_prompt(state, findings, msg_file),
                               read_dirs=list((state.get("platform_sources") or {}).values()),
                               target_ide=target_ide(state))
    verdicts = read_verdicts(Path(wt) / VERDICTS_FILE, {f["id"] for f in findings})  # before commit_all
    message = commit_message(Path(wt) / msg_file, "Address Codex review comments", "Factory-Step: Codex review")
    committed = commit_all(wt, message)
    changed = head_sha(wt) != pr_head  # also counts commits the agent made itself
    fixed = sum(v["verdict"] == "fixed" for v in verdicts)
    outcome = (f"committed: {message.splitlines()[0]}" if committed else
               "changes committed" if changed else "no changes")
    history = [*sources.get("history", []),
               f"Codex comments: agent exit {rc}, {fixed}/{len(findings)} judged real, {outcome}"]
    if changed and not fixed:
        # This phase only fixes confirmed comments; edits without one don't ride along.
        sh(["git", "reset", "--hard", pr_head], cwd=wt, check=True)
        changed = False
        history.append("Dropped the agent's edits: no comment was judged real")
    if out.strip():
        history.append(summarize_agent_output(out))
    # attempts restarts: the fix loop after this verify gets its own budget.
    return {"phase": "codex_review", "pr_head": pr_head, "attempts": 0,
            "codex_verdicts": verdicts, "codex_changed": changed, "history": history,
            **{k: v for k, v in sources.items() if k != "history"}}


def reply_codex_review(state):
    """Push the Codex fixes only if they passed verify and review; otherwise drop them. Then answer
    every Codex comment in its thread."""
    wt, pr = state["worktree"], pr_number(state["pr_url"])
    changed = bool(state.get("codex_changed"))
    checks_ok = (changed and state.get("build_ok") and not has_blocking(state.get("problems", []))
                 and (state.get("review") or {}).get("verdict") == "approve")
    added = new_goal_usages(state) if checks_ok else set()
    sha, dropped = None, None
    if added:
        # Own reason: compared by text, so a rename that changes an unchanged usage's location
        # text also lands here, and "didn't pass the build" would mislead.
        dropped = (f"with it Plugin Verifier reports {len(added)} {', '.join(state['also_fix'])} "
                   "usage(s) the PR didn't have")
    elif checks_ok:
        try:
            # Plain push: if someone pushed to the PR meanwhile, the fix was built on a stale head.
            sh(["git", "push", "origin", state["branch"]], cwd=wt, check=True)
            sha = head_sha(wt, short=True)
        except RuntimeError:
            dropped = "the PR branch changed while the fix was being made"
    elif changed:
        dropped = "the fix didn't pass the build, Plugin Verifier or review checks"
    if dropped:
        sh(["git", "reset", "--hard", state["pr_head"]], cwd=wt, check=True)

    verdicts = {v["id"]: v for v in state.get("codex_verdicts", [])}
    failed = 0
    for f in state.get("codex_findings", []):
        try:  # one failed reply must not stop the others
            post_reply(pr, f["id"], reply_text(verdicts.get(f["id"]), sha, dropped), wt)
        except RuntimeError:
            failed += 1
    outcome = f"pushed {sha}" if sha else (f"fixes dropped ({dropped})" if dropped else "no code changes")
    replied = len(state.get("codex_findings", [])) - failed
    return {"history": [f"Codex review handled: {outcome}, replied to {replied} comment(s)"
                        + (f", {failed} replies failed" if failed else "")]}


def new_goal_usages(state) -> set[str]:
    """Usages the cleanup PR removes or left, added back by the Codex fixes. Compared by text, not
    count: removing one usage and adding another keeps the count."""
    if not state.get("also_fix"):
        return set()
    return goal_texts(state.get("problems", []), state["also_fix"]) - set(state.get("goal_at_pr", []))


def cleanup_done(state):
    """--also-fix ended without a PR. No tag either: tags mark the daily compatibility check."""
    kinds = ", ".join(state["also_fix"])
    if not state.get("goal_baseline"):
        return {"status": "nothing_to_fix", "history": [f"No {kinds} usages reported; nothing to fix"]}
    return {"status": "goal_not_met", "history": [
        f"No {kinds} usage removed after {state.get('attempts', 0)} agent attempt(s); no PR"]}


def no_changes(state):
    """Verified clean with nothing to commit: the range already covers the target (open-ended
    pluginUntilBuild, or a merged bump), so there is no PR to open."""
    v, build = state["target_version"], state["target_build"]
    if not state.get("auto_gate"):
        return {"status": "already_compatible", "history": [f"Already compatible with {v}; nothing to ship"]}
    # Scheduled runs skip a build only if its tag or PR exists; without the tag the next run would
    # build and verify the same build again. HEAD is the base commit here.
    sh(["git", "push", "origin", f"HEAD:refs/tags/{checked_tag(build)}"], cwd=state["worktree"], check=True)
    return {"status": "already_compatible",
            "history": [f"Already compatible with {v} ({build}); pushed tag {checked_tag(build)}"]}


def finish(state):
    if state.get("status") == "running":
        return {"status": "rejected", "history": ["Stopped by maintainer"]}
    return {}
