"""Graph nodes. Each takes the state and returns a partial update."""
from __future__ import annotations

import dataclasses
import itertools
import os
import re
import shutil
import time
from pathlib import Path

from langgraph.types import interrupt

from . import pause as pause_mod  # the `pause` node below would shadow the module
from . import budget, publish, quota, routes, transcripts
from .agents import (AGENT_TIMEOUT, LEFTOVERS_FILE, MAX_DIFF_CHARS, MAX_NOTES_BYTES, MESSAGE_TIMEOUT,
                     SAME_VENDOR_REVIEW_NOTE, USAGE_LIMIT,
                     PreviousReview, agent_message, agent_spec,
                     asks_for_cleanup, build_fix_prompt, build_wrap_up_prompt, file_list, goal_usages,
                     is_usage_limit, new_commit_msg_file, new_notes_file, parse_spec, read_leftovers, read_message_file,
                     recover_commit_message, review_diff, review_history, reviewer_spec, same_vendor_review, split_notes,
                     run_coding_agent,
                     summarize_agent_output, wrap_up_writes)
from .jetbrains import latest_release, release_version
from .platform_sources import branch_of_coord, ensure_sources, is_complete, sources_root, version_of_branch
from .publish import LABEL_TEXT, checked_tag
from .repo_ops import (BLOCKING_KINDS, GRADLE_RAN, MACHINE_FAILURE, NO_VERIFIER_IDE, TIMEOUT_RC, TRANSCRIPTS_ENV, SetupError,
                       added_paths, build_scripts_changed, branch_prs, bump_gradle_properties, branch_of, build_tuple,
                       changed_lines, check_origin, commit_all, commits_ahead, discard_changes, get_prop, goal_texts, guard_checks,
                       handles_build, has_blocking, head_sha, ignored, labelled_prs, open_prs, reason_for,
                       parse_verifier_reports, remote_ref_exists, sh, sh_stdout,
                       stage_all, tail, target_verified, untrusted_env, verified_builds, verified_ides)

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


def _same_ide_version(head_ref: str, build: str) -> bool:
    if not head_ref.startswith("compat/"):
        return False
    try:
        return branch_of(head_ref.removeprefix("compat/")) == branch_of(build)
    except ValueError:
        return False


# ---------------------------------------------------------------- 1. what are we targeting?

def detect_target(state):
    """New work first; with none, a paused draft whose limit has reset (resume_mode, nightly and empty
    manual CI runs). Also the run's id, here so every way into the graph has one before any write
    (publish.done_marker)."""
    if state.get("repo_path"):
        check_origin(state["repo_path"])  # here too: `langgraph dev` runs the graph without run.py
    return {**_detect(state), "run_id": state.get("run_id") or publish.new_op()}


def _detect(state):
    found = _detect_build(state)
    if found["status"] == "running" or not state.get("resume_mode"):
        return found
    return _pick_paused(state) or found


_PAUSED_BRANCH = re.compile(r"compat(?:-cleanup)?/(\d+(?:\.\d+)+)")


def _resume_update(pr: dict, base: str, now: float, any_time: bool) -> dict | None:
    """The run state for resuming `pr`, or for handing it over; None when it's not due yet."""
    resume = {"number": pr["number"], "url": pr["url"], "head": pr["headRefOid"]}
    if pr.get("baseRefName") != base:  # retargeted: the run would merge and review against the wrong branch
        return {"status": "running", "resume": resume,
                "hand_over": f"it now targets {pr.get('baseRefName')}, not {base}"}
    if publish.DONE in (pr.get("body") or ""):
        # A run finished it (escalated) but couldn't remove the label: resuming would redo finished work.
        return {"status": "running", "resume": resume,
                "hand_over": "a run already finished it, but its label couldn't be removed"}
    m = _PAUSED_BRANCH.fullmatch(pr["headRefName"])
    try:
        p = pause_mod.parse(pr.get("body") or "")
    except ValueError as e:
        return {"status": "running", "resume": resume, "hand_over": f"its state block can't be read ({e})",
                "history": [f"Paused PR {pr['url']}: {e}"]}
    target = {"target_build": p.build, "target_version": p.version, "branch": pr["headRefName"]}
    if not m or m.group(1) != p.build or pr["headRefName"].startswith("compat-cleanup/") != bool(p.also_fix):
        return {"status": "running", "resume": resume, **target,
                "hand_over": f"its branch {pr['headRefName']} doesn't match its state block"}
    if pause_mod.expired(p, now):
        return {"status": "running", "resume": resume, **target,
                "hand_over": f"it has been paused for more than {pause_mod.MAX_PAUSE_DAYS} days"}
    if not pause_mod.eligible(p, now, any_time):
        return None
    return {"status": "running", "resume": resume, "resume_heads": [h for h in (p.head, p.pending_head) if h],
            **target, **pause_mod.restore(p), "initial_attempts": p.attempts,
            "history": [f"Resuming paused PR {pr['url']} ("
                        + ("the job ran out of time" if p.role == "time" else
                           f"{p.role} {p.cli} was at its usage limit until {quota.utc(p.resets_at)}")
                        + f"; {p.attempts} attempt(s) used)"]}


def _pick_paused(state) -> dict | None:
    """The oldest paused draft that is due (or due for a hand-over). Only drafts: one marked ready
    was taken over."""
    repo_url = state.get("repo_url")
    cwd = None if repo_url else _repo(state)
    any_time = state.get("resume_mode") == "any"
    for pr in labelled_prs(pause_mod.LABEL, cwd, repo_url):
        if pr.get("isDraft") and _PAUSED_BRANCH.fullmatch(pr["headRefName"]):
            if update := _resume_update(pr, _base(state), pause_mod.now(), any_time):
                return update
    return None


def _detect_build(state):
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
    elif any(map(handles_build, prs := branch_prs(branch, cwd, repo_url))):
        handled = f"a PR from {branch} already exists (open, merged or closed)"
    elif prs and remote_ref_exists(remote, f"refs/heads/{branch}", cwd):
        # Only ignored PRs, but the rerun would push over the branch one of them was kept on.
        handled = (f"{branch} still exists for the ignored PR {prs[0].get('url', '')}; "
                   "rename it to rerun the build (docs/operations.md, \"Rerun a build\")")
    elif pending := [p for p in open_prs(cwd, repo_url)
                     if _same_ide_version(p["headRefName"], build) and not ignored(p)]:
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

def worktree_path(state, repo: Path) -> Path:
    # A cleanup run and a compat run for the same build must not share a worktree. Compat runs keep
    # the original <repo>-<build> name: a worktree left there by an earlier run still has the branch
    # checked out, and `worktree add -B` refuses it unless prepare_worktree removes it first.
    kind = "cleanup-" if state.get("also_fix") else ""
    return repo.parent / ".compat-worktrees" / f"{repo.name}-{kind}{state['target_build']}"


def prepare_worktree(state):
    repo = _repo(state)
    wt = worktree_path(state, repo)
    sh(["git", "fetch", "--prune", "origin"], cwd=repo, check=True)
    # Always fresh: a leftover worktree holds an older run's commits on an older base. A resumed
    # run never gets here again, because the checkpoint is past this node.
    if wt.exists():
        sh(["git", "worktree", "remove", "--force", str(wt)], cwd=repo)
        shutil.rmtree(wt, ignore_errors=True)
    sh(["git", "worktree", "prune"], cwd=repo, check=True)
    if state.get("resume"):
        return _prepare_resume(state, repo, wt)
    sh(["git", "worktree", "add", "-B", state["branch"], str(wt), f"origin/{_base(state)}"],
       cwd=repo, check=True)
    # The name, not the path: history reaches the PR body, and the path holds the runner's or the
    # maintainer's home directory.
    return {"worktree": str(wt), "history": [f"Worktree {wt.name}"]}


def _prepare_resume(state, repo: Path, wt: Path) -> dict:
    """The paused PR's branch instead of the base. Its head must be the factory's last push (or the
    push a crashed run had recorded as about to happen); anything else means someone pushed to it.
    A base that moved meanwhile is merged in, not rebased: the reviewed commits stay as they were."""
    branch, base = state["branch"], f"origin/{_base(state)}"
    sh(["git", "worktree", "add", "-B", branch, str(wt), f"origin/{branch}"], cwd=repo, check=True)
    head = head_sha(wt)
    update = {"worktree": str(wt), "resume": {**state["resume"], "head": head}, "history": [f"Worktree {wt.name} at {branch}"],
              # The PR head before any base merge: no attempt ran since its counts (goal_progress).
              "keep_goal_prev": bool(state.get("goal_sha")) and head == state.get("goal_sha")}
    if head not in (state.get("resume_heads") or []):
        return {**update, "hand_over": f"its head {head[:7]} isn't the factory's last push; someone pushed to it"}
    if sh(["git", "merge-base", "--is-ancestor", base, "HEAD"], cwd=wt)[0] != 0:
        # No hooks: the merge needs none, as in _codex_review's checkout.
        rc, out = sh(["git", "-c", "core.hooksPath=/dev/null", "merge", "--no-edit", "-m",
                      f"Merge {_base(state)} into {branch} before resuming\n\n{_base(state)} moved while the "
                      "factory's work was paused; merged, not rebased, so reviewed commits keep their hashes.",
                      base], cwd=wt)
        if rc != 0:
            sh(["git", "merge", "--abort"], cwd=wt)
            return {**update, "hand_over": f"merging {_base(state)} into it conflicts:\n{tail(out, 10)}"}
        update["base_merged"] = True
        update["history"].append(f"Merged {_base(state)} into {branch}")
    return update


# ---------------------------------------------------------------- 3. deterministic bump

def bump_versions(state):
    wt = Path(state["worktree"])
    props = wt / "gradle.properties"
    if not props.exists():
        return {"history": ["No gradle.properties; leaving version ranges to the agent"]}
    text, notes = bump_gradle_properties(props.read_text(), branch_of(state["target_build"]),
                                         state.get("platform_version"))
    props.write_text(text)
    if notes:
        target = f"{state['target_version']} ({state['target_build']})"
        commit_all(wt, f"Widen compatibility to {target}\n\n" + "\n".join(notes) + "\n\n"
                   f"So the plugin installs on {target}; the build, tests and Plugin Verifier on it "
                   "run next on this branch.")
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
    # exec fails with EACCES on Linux CI (2026-11-20). sh runs it either way.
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
    # The publish, and a quota probe the next phase may run before its own check.
    timeout = budget.cap(VERIFY_TIMEOUT, budget.PUBLISH + quota.PROBE_TIMEOUT)
    if timeout < budget.MIN_VERIFY:
        return _out_of_time(state, "before the verify")
    # Gradle runs build code the agent may have edited: no GitHub or AI credentials.
    started = time.monotonic()
    rc, out = sh(cmd, cwd=wt, timeout=timeout, env=untrusted_env(target_ide=target_ide(state)))
    minutes = (time.monotonic() - started) / 60
    # Cut short by the job's deadline, not the plugin's fault. The marker, not the code alone: a
    # verify command may exit 124 itself (repo_ops.run).
    if rc == TIMEOUT_RC and timeout < VERIFY_TIMEOUT and "[timed out after" in out:
        return _out_of_time(state, f"during the verify ({minutes:.0f} min)")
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
    history = [f"Verify (attempt {state.get('attempts', 0)}): exit {rc}, problems {counts or 'none'}, "
               f"{minutes:.0f} min"]
    if any(p["kind"] == "build" for p in problems):
        history.append(build_failure_excerpt(out))  # the run log is often all a CI run leaves
    update = {"build_ok": rc == 0, "problems": problems, "verified_sha": head_sha(wt), "keep_goal_prev": False,
              "has_changes": commits_ahead(wt, f"origin/{_base(state)}") > 0}
    # What the fixes answer, for the reviewer: the first verify, plus the first verifier notices when
    # the build failed before the verifier ran (a cleanup's deprecations only show up then).
    start = state.get("start_problems")
    if start is None:
        update["start_problems"] = problems
    elif (all(p["kind"] == "build" for p in start)
          and (notices := [p for p in problems if p["kind"] != "build"])):
        update["start_problems"] = start + notices
    if goal_kinds and rc == 0 and not has_blocking(problems):
        update.update(goal_progress(state, len(goal_texts(problems, goal_kinds)), update["verified_sha"]))
        history.append(f"Goal usages ({', '.join(sorted(goal_kinds))}): {update['goal_count']}, "
                       f"{update['goal_baseline']} at the start")
    blocking = sum(p["kind"] in BLOCKING_KINDS for p in problems)
    return {**update, "history": history,
            "timeline": [{"event": "verify", "attempt": state.get("attempts", 0), "blocking": blocking}]}


def goal_progress(state, count: int, head: str = "") -> dict:
    """Only clean verifies count: a failed build leaves no reports, which would read as zero.
    keep_goal_prev: a resumed run re-verifying the commit its counts came from (a pause before the next
    attempt) compares as that verify did; shifting would read the pending fix as a stall."""
    prev = state.get("goal_prev") if state.get("keep_goal_prev") else state.get("goal_count")
    return {"goal_count": count, "goal_prev": prev, "goal_sha": head, "keep_goal_prev": False,
            "goal_baseline": state.get("goal_baseline", count)}


VERIFY_TIMEOUT = 2 * 3600


def _out_of_time(state, where: str) -> dict:
    """Not enough of the job left for the next phase: the run parks its work (routes: pause) instead of
    being killed with it. Checked where each phase starts, after anything slow before it."""
    left = budget.left() or 0
    return {"out_of_time": True, "work_to_ship": _work_to_ship(state),
            "history": [f"Out of job time {where}: {left / 60:.0f} min left"]}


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
            # The detail on a second line: the PR body takes first lines only, and an OSError names a
            # local path.
            notes.append(f"Platform sources for the {ROLE_TEXT[role]} build ({coords[0]}) unavailable "
                         f"({type(e).__name__})\n{e}")
    if resolved == known and "platform_sources" in state:
        return {}
    sources = {r["label"]: r["path"] for r in resolved.values() if r["path"]}
    found = ", ".join(label.split(",")[0] for label in sources) or "none"
    return {"sources_resolved": resolved, "platform_sources": sources,
            "history": [f"Platform sources: {found}", *notes]}


def coder_spec(state) -> str:
    """Use FACTORY_AGENT before quota fallback. Switch to FACTORY_AGENT_RETRY when set and an
    earlier attempt exists, if the last verify found a failed build or a blocking problem, or
    the maintainer chose revise. A cleanup round after a clean verify is progress."""
    retry = os.environ.get("FACTORY_AGENT_RETRY")
    if not retry or not state.get("attempts"):
        return agent_spec()
    if (state.get("build_ok") is False or has_blocking(state.get("problems") or [])
            or (state.get("decision") or {}).get("action") == "revise"):
        return retry
    return agent_spec()


_STOPPED = {USAGE_LIMIT: "usage_limit", "timeout": "timeout", "turn limit": "turn_limit"}


def _attempt_event(state, attempt: int, spec: str | None, reading: quota.Quota, start: str, result: str,
                   stopped: str = "") -> dict:
    wt = state["worktree"]
    return {"event": "attempt", "attempt": attempt, "coder": spec or "custom", "result": result, "stopped": stopped,
            "lines": changed_lines(wt, f"{start}..HEAD"), "quota": quota.percentages(reading),
            "branch_lines": changed_lines(wt, f"origin/{_base(state)}...HEAD")}


def fix(state):
    attempt = state.get("attempts", 0) + 1
    msg_file = new_commit_msg_file()
    wt = state["worktree"]
    history, spec, reading = [], None, quota.Quota()
    after = MESSAGE_TIMEOUT + budget.VERIFY + budget.REVIEW + budget.PUBLISH  # what an attempt leaves room for
    if not budget.enough(budget.MIN_ATTEMPT + after):  # before the probe and the download spend more
        return _out_of_time(state, f"before agent attempt {attempt}")
    chosen = coder_spec(state)
    if not os.environ.get("FACTORY_AGENT_CMD"):  # a custom coder's quota is its own business
        cli = parse_spec(chosen)[0]
        reading = quota.read(chosen, "coder")
        spec, note = quota.choose(chosen, os.environ.get("FACTORY_AGENT_FALLBACK"), reading)
        if chosen != agent_spec() and spec == chosen:  # the retry spec itself, not the quota fallback in its place
            note += " (retry spec)"
        history.append(f"{cli.capitalize()} quota before agent attempt {attempt}: {reading.text}; coder {note}")
        if reading.limited:
            # A call would only fail. Not an attempt: none was launched, and a resumed run gets the
            # rest of the budget. The maintainer's note stays for a later revise.
            history.append(f"Agent attempt {attempt}: not started, {cli} is at its usage limit")
            return {"history": history, "work_to_ship": _work_to_ship(state),
                    "agent_unavailable": f"{cli} usage limit: {reading.text}",
                    "coder_limit": {"cli": cli, "resets_at": reading.resets_at}}
    sources = platform_sources(state)
    state = {**state, **sources}
    history += sources.get("history", [])
    # Edits already in the worktree are the maintainer's (made at human_gate before "revise"): kept
    # in their own commit, so discarding this attempt can't take them along.
    if commit_all(wt, f"Keep edits made in the worktree before agent attempt {attempt}\n\n"
                      "They were uncommitted when the attempt started, most likely the maintainer's "
                      "while the run waited at human_gate."):
        history.append(f"Committed edits found in the worktree before agent attempt {attempt}")
    # A new attempt makes a review outage stale: the next review (or the verify) decides again.
    update = {"attempts": attempt, "decision": {},  # the maintainer's note has been used
              "history": history, "agent_unavailable": "", "review_unavailable": "",
              "coder_limit": None, "reviewer_limit": None}
    update.update({k: v for k, v in sources.items() if k != "history"})
    if (state.get("decision") or {}).get("action") == "revise":
        # The maintainer chose another round: the stall rule counts from here.
        update["concern_counts"] = []
    if state.get("review_unavailable"):
        # A revise after a failed review: the last review that ran judged an older commit, whose
        # concerns the attempt since has answered. The maintainer's note leads instead.
        state = {**state, "review": {}}
    # Again after the quota probe and the sources download: what's left now.
    timeout = budget.cap(AGENT_TIMEOUT, after)
    if timeout < budget.MIN_ATTEMPT:
        # Not an attempt: none was launched. The maintainer's note stays for the resumed run.
        out = _out_of_time(state, f"before agent attempt {attempt}")
        return {**out, "history": history + out["history"],
                **{k: v for k, v in sources.items() if k != "history"}}
    start = head_sha(wt)
    notes_file = new_notes_file()
    agent = run_coding_agent(wt, build_fix_prompt(state, msg_file, notes_file),
                             read_dirs=list((state.get("platform_sources") or {}).values()),
                             target_ide=target_ide(state), wrap_up=build_wrap_up_prompt(state, msg_file, notes_file),
                             wrap_up_writes=wrap_up_writes(state, msg_file), spec=spec, timeout=timeout)
    # A coder that commits itself (codex --full-auto, a custom one) goes through the same checks:
    # its commits become staged changes again.
    if head_sha(wt) != start:
        sh(["git", "reset", "-q", "--soft", start], cwd=wt, check=True)
    # First: every path below stages or saves the worktree, and the notes must reach neither.
    notes, question = split_notes(read_message_file(Path(wt) / notes_file, MAX_NOTES_BYTES))
    if agent.stopped == "timeout" and timeout < AGENT_TIMEOUT:
        # Cut short by the job's deadline, not the coder's own 70 minutes: time's, not an attempt (as a
        # verify cut short). Its edits are kept for the maintainer; the resumed run starts it afresh.
        saved = _save_edits(wt, attempt)
        discard_changes(wt)
        transcripts.keep(agent.session, attempt)
        out = _out_of_time(state, f"during agent attempt {attempt} ({timeout // 60} min)")
        return {**out, "history": [*history, f"Agent attempt {attempt}: cut at the job's deadline, edits "
                                              f"discarded{saved}", *out["history"]],
                "timeline": [_attempt_event(state, attempt, spec, reading, start, "unfinished", "job_time")],
                **_notes_update(attempt, notes, discarded=True), "deep_review_question": "",
                **{k: v for k, v in sources.items() if k != "history"}}
    # Before staging, and only when the prompt asked for the file: a plugin could track one.
    reasons = (read_leftovers(Path(wt) / LEFTOVERS_FILE, goal_usages(state))
               if asks_for_cleanup(state) else {})
    text = read_message_file(Path(wt) / msg_file)
    trailer = f"Factory-Attempt: {attempt}"
    wrapped = " after a turn-limit wrap-up" if agent.wrapped_up else ""
    limited = agent.stopped == USAGE_LIMIT
    discarded, result, stopped = True, "unfinished", ""
    if agent.stopped:
        stopped = _STOPPED.get(agent.stopped, "error")
        # 2026-11-27: a capped attempt's half-done edits were committed.
        saved = _save_edits(wt, attempt)
        discard_changes(wt)
        why = f"turn limit, then the wrap-up: {agent.stopped}" if agent.wrapped_up else agent.stopped
        outcome, reasons = f"unfinished ({why}), edits discarded{saved}", {}
    elif not stage_all(wt):
        outcome, discarded, result = f"no changes{wrapped}", False, "no_changes"
    else:
        message, recovered = agent_message(text, trailer), ""
        if message is None and agent.session:
            asked, limited = recover_commit_message(wt, agent.session,
                                                    sh_stdout(["git", "diff", "--cached"], cwd=wt), spec)
            message = agent_message(asked, trailer)
            recovered = " (message asked for again)" if message else ""
        if message is None:
            saved, stopped = _save_edits(wt, attempt), "no_message"
            discard_changes(wt)
            outcome, reasons = f"no commit message saying what and why{wrapped}, edits discarded{saved}", {}
        else:
            # Pushed as written, past both exits (_publish, run.log); the edits themselves aren't redacted.
            message = transcripts.redact(message)
            commit_all(wt, message)
            outcome, discarded = f"committed{wrapped}{recovered}: {message.splitlines()[0]}", False
            result = "committed"
    event = _attempt_event(state, attempt, spec, reading, start, result, stopped)
    update["timeline"] = [event]
    if result == "committed" and event["lines"]:
        outcome += " (+{}/-{})".format(*event["lines"])
    # After the wrap-up and the message recovery, which add to the same session.
    tools = transcripts.keep(agent.session, attempt)
    # Usage below the first line: the PR body's factory log takes only first lines.
    stats = (f"\nUsage: {agent.stats}" if agent.stats else "") + (f"\nTools: {tools}" if tools else "")
    history.append(f"Agent attempt {attempt}: exit {agent.rc}, {outcome}{stats}")
    if agent.output.strip():
        history.append(summarize_agent_output(agent.output))
    if limited:
        cli = parse_spec(spec or agent_spec())[0]
        said = transcripts.redact(next((ln.strip() for ln in agent.output.splitlines() if is_usage_limit(ln)), ""))
        update.update(agent_unavailable=f"{cli} usage limit{f': {said[:200]}' if said else ''}",
                      work_to_ship=_work_to_ship(state),
                      # The CLI's own message has a time without a zone; the reading has the reset.
                      coder_limit={"cli": cli, "resets_at": quota.read(spec or agent_spec()).resets_at})
    if reasons:
        update["leftover_reasons"] = {**state.get("leftover_reasons", {}), **reasons}
    update.update(_notes_update(attempt, notes, discarded))
    # Every attempt replaces it: an earlier attempt's question may be settled, and a discarded
    # attempt's was about edits that are gone.
    update["deep_review_question"] = "" if discarded else question
    return update


def _notes_update(attempt: int, notes: str, discarded: bool) -> dict:
    """The attempt's notes replace the earlier ones (it was given those to build on); none written, the
    earlier ones stay. Kept in the run's state only, not in a paused PR's state block: the PR body is
    as readable as the repository."""
    if not notes:
        return {}
    edits = ", whose edits were discarded" if discarded else ""
    return {"coder_notes": f"From attempt {attempt}{edits}:\n{notes}"}


def _save_edits(wt: str, attempt: int) -> str:
    """Before a discard: the edits go to the coder-transcripts artifact, never to the branch, since
    they're unverified, unreviewed and unchecked by the guards. The log note's tail."""
    if not os.environ.get(TRANSCRIPTS_ENV):
        return ""
    try:
        if not stage_all(wt):
            return ""
        # --binary: a changed icon or other resource applies too.
        kept = transcripts.keep_patch(attempt, sh_stdout(["git", "diff", "--cached", "--binary"], cwd=wt))
    except (RuntimeError, OSError):
        # Best effort: the discard after this must run, or a later attempt would commit the
        # stopped one's edits as the maintainer's.
        kept = False
    if kept:
        return f" (kept as attempt-{attempt}/{transcripts.PATCH_NAME} in the coder-transcripts artifact)"
    return " (not kept: too large, unreadable or not writable)"


def _work_to_ship(state) -> bool:
    """Worth a draft PR after the coder stopped: not an empty branch, nor only the factory's bump, whose
    open draft would stop scheduled runs from trying the build again (detect_target)."""
    base = f"origin/{_base(state)}"
    changed = sh_stdout(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=state["worktree"]).strip()
    return bool(changed) and not _is_factory_bump(state, base)


# ---------------------------------------------------------------- 6. independent review

def _is_factory_bump(state, base: str) -> bool:
    """The branch's whole change is exactly what bump_versions makes of the base's gradle.properties:
    deterministic and checked by the guards, nothing for a model to judge. Saves a review and the
    sources download per bump-only build. The file's content, not just its name: a maintainer commit
    or an added file must still get a review."""
    wt = state["worktree"]
    if sh_stdout(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=wt).split() != ["gradle.properties"]:
        return False
    merge_base = sh_stdout(["git", "merge-base", base, "HEAD"], cwd=wt).strip()
    rc, before = sh(["git", "show", f"{merge_base}:gradle.properties"], cwd=wt)
    if rc != 0:
        return False
    expected, _ = bump_gradle_properties(before, branch_of(state["target_build"]), state.get("platform_version"))
    return expected != before and sh_stdout(["git", "show", "HEAD:gradle.properties"], cwd=wt) == expected


def _previous_review(state, base: str) -> PreviousReview | None:
    """The last review, when it requested changes on a commit HEAD still builds on: the re-review then
    gets its concerns and what changed since, not the whole branch again. Otherwise (first review,
    after an approval and a maintainer's revise, after a guard-only rejection no model saw, or a
    branch rewritten under it) a full review."""
    review, sha, wt = state.get("review") or {}, state.get("reviewed_sha"), state["worktree"]
    if (review.get("verdict") != "request_changes" or not review.get("concerns") or not sha
            or not review.get("model_reviewed")):
        return None
    if sh(["git", "merge-base", "--is-ancestor", sha, "HEAD"], cwd=wt)[0] != 0:
        return None
    # A merge brings the base's own commits into the range: they aren't the coder's changes.
    if sh_stdout(["git", "rev-list", "--merges", f"{sha}..HEAD"], cwd=wt).strip():
        return None
    since = sh_stdout(["git", "diff", sha, "HEAD"], cwd=wt)
    paths = sh_stdout(["git", "diff", "--name-only", sha, "HEAD"], cwd=wt).split()
    touched = sh_stdout(["git", "diff", f"{base}...HEAD", "--", *paths], cwd=wt) if paths else ""
    # Cut, a re-review would judge part of the changes and become the baseline for the next one.
    if len(since) + len(touched) > MAX_DIFF_CHARS:
        return None
    return PreviousReview(concerns=review["concerns"], sha=sha, since=since, touched=touched,
                          files=_branch_files(wt, base), earlier=state.get("earlier_concerns") or [])


def _branch_files(wt: str, base: str) -> str:
    # Status letters, not --stat: the reviewer flags an added file no fix needs, not an edited one.
    # No renames: a file moved to debug.log is an A there, not an R100.
    return file_list(sh_stdout(["git", "diff", "--name-status", "--no-renames", f"{base}...HEAD"], cwd=wt),
                     f"{base}...HEAD")


def review(state):
    # The reviewer's inputs that can change: the commits, for --also-fix the coder's reasons for usages it
    # left (a reason-only retry must reach it), and the coder's open question (an attempt that changed
    # nothing but asked one gets it looked at).
    head = head_sha(state["worktree"])
    key = pause_mod.review_key(head, state.get("leftover_reasons") or {}, state.get("deep_review_question") or "")
    attempt = state.get("attempts", 0)
    if state.get("reviewed") == key and state.get("review"):
        # Nothing new since: a second look could approve the diff the last one rejected.
        return {"review_unavailable": "", "reviewer_limit": None,
                "history": [f"Review of attempt {attempt}: nothing new since the last "
                            f"review, its verdict ({state['review']['verdict']}) stands"]}
    base = f"origin/{_base(state)}"
    bump_only = not attempt and _is_factory_bump(state, base)
    llm = reviewer_spec() != "none" and not bump_only
    _, diff = sh(["git", "diff", f"{base}...HEAD"], cwd=state["worktree"])
    added = added_paths(state["worktree"], f"{base}...HEAD")
    # Newest first: a cut keeps the reasoning of the latest attempt, which answers the last review.
    _, commits = sh(["git", "log", "--format=commit %h%n%B", f"{base}..HEAD"], cwd=state["worktree"])
    previous = _previous_review(state, base)
    # A full review gets the file list too: the diff may be cut, and a stray file is easy to miss in it.
    files = previous.files if previous else _branch_files(state["worktree"], base)
    notes, spec, reading = [], None, quota.Quota()
    # Not when the guards reject the diff: no model is called, and the coder gets their concerns.
    model_call = llm and not guard_checks(diff, added)
    wanted = reviewer_spec()
    if model_call and not budget.enough(budget.REVIEW + budget.PUBLISH):  # before the probe and the download
        return _out_of_time(state, "before the review")
    if model_call:
        spec, reading = _pick_reviewer(state, notes)
        if reading.limited:
            cli = parse_spec(wanted)[0]
            return _review_unavailable(attempt, notes, {}, f"{cli} is at its usage limit: {reading.text}",
                                       {"cli": cli, "resets_at": reading.resets_at})
    # Guard checks alone need no sources, nor a diff the guards reject.
    sources = platform_sources(state) if model_call else {}
    notes[:0] = sources.get("history", [])
    state = {**state, **sources}

    def no_time(where: str) -> dict:
        out = _out_of_time(state, where)
        return {**out, "history": [*notes, *out["history"]], **{k: v for k, v in sources.items() if k != "history"}}

    if model_call and not budget.enough(budget.REVIEW + budget.PUBLISH):
        return no_time("before the review")

    def call(who: str | None):
        return review_diff(diff, state, commits.strip(), bump_only=bump_only, previous=previous, reviewer=who,
                           added=added, files=files)

    try:
        try:
            result = call(spec)
        except REVIEWER_FAILURES as e:
            # Caught, not left to LangGraph's retry, whose last failure would crash the run with its commits.
            if isinstance(e, SetupError) or is_usage_limit(str(e)):  # fails the same way again
                raise
            if not budget.enough(budget.REVIEW + budget.PUBLISH):
                return no_time(f"before retrying the review ({_failure_reason(e)})")
            time.sleep(REVIEW_RETRY_WAIT)
            result = call(spec)
    except REVIEWER_FAILURES as e:
        limit = None
        if is_usage_limit(str(e)):  # only a usage limit pauses; a login or a bad verdict needs a human
            cli = parse_spec(spec or wanted)[0]
            limit = {"cli": cli, "resets_at": quota.read(spec or wanted).resets_at}
        return _review_unavailable(attempt, notes, sources, f"the reviewer failed: {_failure_reason(e)}", limit)
    if spec:
        result["reviewer"] = spec
        if (result.get("model_reviewed") and os.environ.get("FACTORY_CODEX_AVAILABLE")
                and same_vendor_review(spec) and not same_vendor_review(wanted)):
            notes.append(SAME_VENDOR_REVIEW_NOTE)
    full = previous is None
    counts = state.get("concern_counts") or []
    if result["verdict"] == "approve":
        counts = []
    elif result.get("model_reviewed") and result["concerns"]:  # guard-only rejections aren't the reviewer's
        # A full review starts a new series: it raises more than a focused one, which isn't a stall
        # (a base merged in on resume, a re-review too large to focus).
        counts = [*([] if full else counts), len(result["concerns"])]
    update = {"review": result, "reviewed": key, "reviewed_sha": head, "review_unavailable": "",
              "reviewer_limit": None, "concern_counts": counts,
              # What the re-reviews since the last full review have asked for, so a later one checks
              # the fixes weren't undone.
              "earlier_concerns": [*previous.earlier, *previous.concerns] if previous and not full else [],
              "history": [*notes, review_history(result, attempt)],
              "timeline": [{"event": "review", "attempt": attempt, "verdict": result["verdict"],
                            "reviewer": spec if spec and result.get("model_reviewed") else "guards",
                            "concerns": result.get("concerns") or [], "quota": quota.percentages(reading)}]}
    update.update({k: v for k, v in sources.items() if k != "history"})
    return update


def _pick_reviewer(state, notes: list[str]) -> tuple[str, quota.Quota]:
    """One review per round, its model chosen before it, as a caller picks a model before asking:
    FACTORY_REVIEWER_DEEP when the latest attempt's coder named an open question and the limits allow
    it, FACTORY_REVIEWER_FALLBACK near a limit, FACTORY_REVIEWER otherwise. Read with the main spec's
    CLI: all three are meant to share it. The probe is logged in `notes`."""
    main = reviewer_spec()
    reading = quota.read(main, "reviewer")
    tier, why = quota.reviewer_tier(reading)
    question = state.get("deep_review_question") or ""
    deep, fallback = os.environ.get("FACTORY_REVIEWER_DEEP"), os.environ.get("FACTORY_REVIEWER_FALLBACK")
    if tier == "fallback":
        spec = fallback or main
    elif tier == "deep" and question and deep:
        spec, why = deep, "the coder's open question"
    else:
        spec = main
        if tier == "deep":
            why = "no FACTORY_REVIEWER_DEEP" if question else "no open question from the coder"
        elif question:
            why = f"the coder's open question, but {why}"
    notes.append(f"{parse_spec(main)[0].capitalize()} quota before the review: {reading.text}; "
                 f"reviewer {spec} ({why})")
    if tier == "fallback" and spec != main:
        notes.append(f"Reviewer fallback: {spec}")
    return spec, reading


# A failed CLI call, a missing verdict file, an invalid verdict (pydantic's ValidationError is a
# ValueError), a reviewer login gone mid-run (SetupError).
REVIEWER_FAILURES = (RuntimeError, OSError, ValueError)
REVIEW_RETRY_WAIT = 5.0


def _review_unavailable(attempt: int, notes: list[str], sources: dict, reason: str,
                        limit: dict | None = None) -> dict:
    """The last review that ran stays in `review` (the next re-review builds on it); the run pauses
    (a usage limit, `limit`) or escalates the commits as they are (routes.after_review), never loses
    them. A cleanup run (2026-11-28): Codex's usage limit at the second review crashed the run, and
    both attempts' commits were lost with the runner."""
    update = {"review_unavailable": reason, "reviewer_limit": limit,
              "history": [*notes, f"Review of attempt {attempt}: not run, {reason}"]}
    update.update({k: v for k, v in sources.items() if k != "history"})
    return update


def _failure_reason(e: Exception) -> str:
    """One line for the PR and the log. After _codex_review's first line come codex's error events,
    then its stderr tail, which starts with startup notices: a usage limit or a timeout first."""
    lines = [ln.strip() for ln in str(e).splitlines() if ln.strip()]
    if len(lines) > 1 and lines[0].endswith(":"):
        lines = lines[1:]
    text = (next((ln for ln in lines if is_usage_limit(ln)), None)
            or next((ln for ln in lines if ln.startswith("[timed out")), None)
            or (lines[0] if lines else type(e).__name__))
    for s in transcripts.secret_values():
        text = text.replace(s, transcripts.REDACTED)
    return text[:300]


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
        "review_unavailable": state.get("review_unavailable") or None,
        "review_stalled": _stall_note(state) or None,
        "non_blocking": sorted({p["kind"] for p in state.get("problems", [])}),
        "publish_refused": _refusal(state),
        "resume_with": {"action": "approve | revise | reject | retry_review", "note": "optional, used by revise"},
    })
    # running again: finish records a reject only from it, and a later gate mustn't show a stale refusal.
    return {"decision": decision, "status": "running", "history": [f"Maintainer: {decision.get('action')}"]}


REFUSED_PREFIX = "Publish refused: "


def _refusal(state) -> str | None:
    """Why the approved ready PR was refused (_publish), when the gate is back for that."""
    if state.get("status") != publish.REFUSED:
        return None
    line = next((h for h in reversed(state.get("history", [])) if h.startswith(REFUSED_PREFIX)), "")
    return line[len(REFUSED_PREFIX):] or None


# ---------------------------------------------------------------- 8. ship / escalate

def _pr_body(state, header: str) -> str:
    review = state.get("review") or {}
    if failed := state.get("review_unavailable"):
        # The factory log shows first lines only, so the earlier concerns go here.
        lines = [header, "", f"**Review:** not run - {failed}"]
        if review.get("model_reviewed") and (sha := state.get("reviewed_sha")):
            lines += ["", f"**The last review that ran** (at {sha[:7]}): {review.get('verdict')} - "
                          f"{review.get('summary', '')}"]
            lines += [f"- {c}" for c in review.get("concerns", [])]
    else:
        by = f" ({review['reviewer']})" if review.get("reviewer") else ""
        lines = [header, "", f"**Review{by}:** {review.get('verdict', 'n/a')} - {review.get('summary', '')}"]
        lines += [f"- {c}" for c in review.get("concerns", [])]
    if (review.get("model_reviewed") and (reviewer := review.get("reviewer"))
            and os.environ.get("FACTORY_CODEX_AVAILABLE") and same_vendor_review(reviewer)):
        lines += ["", SAME_VENDOR_REVIEW_NOTE]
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
            lines += [f"- `{t}`: {reason_for(reasons, t) or 'no reason given'}" for t in left[:50]]
    leftover = [p for p in state.get("problems", []) if p["kind"] != "build"]
    if leftover:
        lines += ["", "<details><summary>Verifier findings</summary>", "", "```"]
        # Per IDE: the verifier reports a usage once for each, which read as a duplicated list.
        # Either separator: source is an OS path, backslashed on Windows.
        for ide, group in itertools.groupby(leftover[:100], key=lambda p: re.split(r"[\\/]", p.get("source", ""), 1)[0]):
            lines += [f"{ide}:", *(f"  [{p['kind']}] {p['text']}" for p in group)]
        if len(leftover) > 100:
            lines.append(f"... {len(leftover) - 100} more")
        lines += ["```", "</details>"]
    lines += ["", "<details><summary>Factory log</summary>", ""]
    lines += [f"- {h.splitlines()[0]}" for h in state.get("history", []) if h.strip()]
    lines += ["</details>"]
    # Before with_block cuts the body to GitHub's limit, which could leave half a secret.
    return transcripts.redact("\n".join(lines))


def _redact_outside_blocks(text: str, secrets: list[str]) -> str:
    parts, last = [], 0
    for m in pause_mod.BLOCK.finditer(text):
        parts += [transcripts.redact(text[last:m.start()], secrets), m.group(0)]
        last = m.end()
    return "".join([*parts, transcripts.redact(text[last:], secrets)])


def _publish(state, intent: publish.Intent, **update) -> dict:
    """The run's one GitHub write, done here, or recorded for `run.py publish` when the run has an
    intent_file (CI). `update`: the node's own fields, kept unless the write found the PR not ours."""
    # Every text the write puts on GitHub, redacted here as well as where it is cut (_pr_body,
    # pause.render): CI's publish job doesn't hold the AI logins. Not inside a state block, which
    # render cleaned field by field; a replacement there could break its marker or a commit.
    secrets = transcripts.secret_values()
    texts = {f: _redact_outside_blocks(getattr(intent, f), secrets)
             for f in ("title", "body", "label_text", "comment", "done") if getattr(intent, f)}
    intent = dataclasses.replace(intent, **texts, progress=transcripts.redact_data(intent.progress, secrets))
    if path := state.get("intent_file"):
        # Every kind carries the run's id, so the publisher can tell this run's write from another's.
        publish.record(dataclasses.replace(intent, op=intent.op or _op(state)), path)
        return {**update, "status": publish.PENDING, "history": [f"Recorded the {intent.kind} write for run.py publish"]}
    # As run.py publish's checked() does in CI. Only the hard guards: approving over the model's concerns
    # stays the maintainer's call.
    if publish.is_ready(intent) and (issues := publish.ready_issues(intent.worktree, f"origin/{intent.base}",
                                                                    intent.sha)):
        refusal = "the commits break the guards: " + "; ".join(issues)
        if state.get("auto_gate"):
            raise publish.Refused(refusal)
        # Back to a fresh gate (routes.after_open_pr): left pending in open_pr, the next resume's action
        # was ignored and the old approve published whatever HEAD then was.
        return {"status": publish.REFUSED, "history": [f"{REFUSED_PREFIX}{refusal}"]}
    done = publish.execute(intent)
    return done if done["status"] == "already_handled" else {**update, **done}


def _new_pr(state, title: str, body: str, draft: bool, done: str, label: str = "",
            label_text: str = "") -> publish.Intent:
    wt = state["worktree"]
    return publish.Intent(kind="pr", worktree=wt, done=done, sha=head_sha(wt), branch=state["branch"],
                          base=_base(state), title=title, body=body, draft=draft, label=label, label_text=label_text,
                          cleanup=bool(state.get("also_fix")), op=_op(state), attempts=state.get("attempts", 0))


def _resumed(state, title: str, body: str, block: str | None, ready: bool, done: str) -> publish.Intent:
    wt, resume = state["worktree"], state["resume"]
    return publish.Intent(kind="resumed", worktree=wt, done=done, sha=head_sha(wt), branch=state["branch"],
                          base=_base(state), title=title, body=body, number=resume["number"], url=resume["url"],
                          lease=resume["head"], block=block, progress=publish.progress(state), ready=ready,
                          op=_op(state), attempts=state.get("attempts", 0))


def _op(state) -> str:
    """The same for every attempt of the run's one write (NET_RETRY rebuilds the intent), so a retry finds
    the marker an earlier attempt left. detect_target sets run_id; only a thread checkpointed before it
    did falls back to a new id per attempt."""
    return state.get("run_id") or publish.new_op()


def _resumed_end(state, title: str, body: str, ready: bool, done: str) -> dict:
    return _publish(state, _resumed(state, title, body, None, ready=ready, done=f"{done}: {{url}}"))


def _header_notes(state) -> str:
    notes = []
    if state.get("resume"):
        notes.append("Resumed after a pause; the earlier runs' logs are in their workflow runs.")
    if state.get("base_merged"):
        notes.append(f"{_base(state)} was merged in before resuming"
                     + ("; usage counts are against the base of the first run." if state.get("also_fix") else "."))
    if (sha := state.get("verified_sha")) and sha != head_sha(state["worktree"]):
        notes.append(f"The latest commit isn't verified (the job ran out of time); the findings below are "
                     f"from {sha[:7]}.")
    return ("\n\n" + " ".join(notes)) if notes else ""


def open_pr(state):
    v, kinds = state["target_version"], state.get("also_fix")
    if kinds:
        title = f"Remove {', '.join(kinds)} API usages (verified on {v})"
        header = (f"Replaces {', '.join(kinds)} API usages reported by Plugin Verifier for {v} "
                  f"({state['target_build']}). Started manually with --also-fix.")
    else:
        title, header = f"Compatibility with {v}", f"Widens compatibility to {v} ({state['target_build']})."
    body = _pr_body(state, header + _header_notes(state))
    if state.get("resume"):
        return _resumed_end(state, title, body, ready=True, done="Paused PR finished")
    # Not a draft even under auto_gate: merging is the maintainer's gate.
    return _publish(state, _new_pr(state, title, body, draft=False, done="PR opened: {url}"))


def _what(state) -> str:
    v = state["target_version"]
    return f"the {', '.join(state['also_fix'])} cleanup on {v}" if state.get("also_fix") else f"{v} compatibility"


def _title(state, prefix: str) -> str:
    v = state["target_version"]
    return (f"{prefix}Remove {', '.join(state['also_fix'])} API usages ({v})" if state.get("also_fix")
            else f"{prefix}Compatibility with {v}")


def pause(state):
    """An AI at its usage limit, or the job out of time, with work on the branch: the work waits in a
    labelled draft, and a later nightly run picks it up (detect_target). A resumed run that stops
    again updates the same draft. A usage limit's reset wins over time's "now": a resume before it
    would only stop again."""
    reviewer = bool(state.get("review_unavailable") and state.get("reviewer_limit"))
    limit = state.get("reviewer_limit") if reviewer else state.get("coder_limit")
    if limit:
        role, reason = ("reviewer", state["review_unavailable"]) if reviewer else ("coder", state["agent_unavailable"])
        cli, resets = limit["cli"], limit.get("resets_at")
        why = f"the {role} ({cli}) is at its usage limit until {quota.utc(resets)}"
        when = "on the first nightly run after that"
    else:
        role, reason, cli, resets = "time", budget.REASON, "", pause_mod.now()
        why, when = budget.REASON, "on the next nightly run"
    first = state.get("paused_at") or pause_mod.now()
    wt = state["worktree"]
    block = pause_mod.render(pause_mod.from_state(state, role=role, cli=cli, reason=reason,
                                                  resets_at=resets, paused_at=first, head=head_sha(wt)))
    header = (f"Paused: {why}. The factory continues {_what(state)} {when}, or on a manual run without inputs, "
              f"within {pause_mod.MAX_PAUSE_DAYS} days of the first pause. To take it over, remove the "
              f"{pause_mod.LABEL} label.")
    title, body = _title(state, "[paused] "), _pr_body(state, header + _header_notes(state))
    if state.get("resume"):
        return _publish(state, _resumed(state, title, body, block, ready=False,
                                        done=f"Paused again: {{url}} ({reason})"), paused_at=first)
    return _publish(state, _new_pr(state, title, pause_mod.with_block(body, block), draft=True,
                                   done=f"Paused as draft PR: {{url}} ({reason})", label=pause_mod.LABEL,
                                   label_text=LABEL_TEXT), paused_at=first)


def hand_over(state):
    """A paused draft the factory won't continue: its base doesn't merge, someone pushed to it, its
    state block is unreadable, or the pause outlived MAX_PAUSE_DAYS. The label goes, and the workflow
    mentions the maintainer."""
    resume = state["resume"]
    # Routed here without a reason: a resumed run that would have ended without a PR (routes._ends).
    reason = state.get("hand_over") or (
        f"{budget.REASON} and the branch has nothing to ship" if state.get("out_of_time")
        else "the coder is still at its usage limit and the branch has nothing new to ship" if state.get("agent_unavailable")
        else "the resumed run found nothing more to do (no changes left against the base, or no cleanup progress)")
    cwd = str(state.get("worktree") or _repo(state))
    return _publish(state, publish.Intent(
        kind="hand_over", worktree=cwd, done=f"Handed over {{url}}: {reason}",
        number=resume["number"], url=resume["url"], lease=resume["head"], op=_op(state),
        comment=f"The factory handed this paused PR over and won't continue it: {reason}."))


def _stall_note(state) -> str:
    """Why a run with attempts left stopped asking the coder (routes.stalled)."""
    review = state.get("review") or {}
    counts = routes.stalled(state)
    if not counts or review.get("verdict") != "request_changes" or not routes.attempts_left(state):
        return ""
    return (f"the review didn't converge (the last reviews raised {counts} concerns, never fewer than the "
            "round before), so the remaining attempts were left unused")


def escalate(state):
    v = state["target_version"]
    unverified = [p for p in state.get("problems", []) if p["kind"] == "unverified"]
    what = _what(state)
    if unverified:
        header = f"The factory could not verify {v}: {unverified[0]['text']}"
    elif state.get("review_unavailable"):
        header = f"The review of {what} didn't run ({state['review_unavailable']}). The commits need a human review."
    elif state.get("agent_unavailable"):
        header = (f"The coder stopped on {what} ({state['agent_unavailable']}). This is the work from before it "
                  "stopped. If the stopped attempt had edits and the run keeps a coder-transcripts artifact, "
                  "they are there as attempt-N/edits.patch (the factory log says).")
    elif stall := _stall_note(state):
        header = f"The factory stopped {what} after {state.get('attempts', 0)} agent attempts: {stall}."
    else:
        header = f"The factory could not finish {what} after {state.get('attempts', 0)} agent attempts."
    title, body = _title(state, "[needs human] "), _pr_body(state, header + _header_notes(state))
    if state.get("resume"):
        return _resumed_end(state, title, body, ready=False, done="Paused PR escalated")
    return _publish(state, _new_pr(state, title, body, draft=True,
                                   done="Escalated as draft PR: {url}"))


def cleanup_done(state):
    """--also-fix ended without a PR. No tag either: tags mark the daily compatibility check."""
    kinds = ", ".join(state["also_fix"])
    if not state.get("goal_baseline"):
        return {"status": "nothing_to_fix", "history": [f"No {kinds} usages reported; nothing to fix"]}
    if state.get("agent_unavailable"):
        return agent_unavailable(state)
    return {"status": "goal_not_met", "history": [
        f"No {kinds} usage removed after {state.get('attempts', 0)} agent attempt(s); no PR"]}


def out_of_time(state):
    """The job's time ran out with nothing worth a PR: no draft, no tag, so a later run starts over."""
    return {"status": "out_of_time", "history": [f"Stopped: {budget.REASON}; nothing worth a PR yet, so no PR or tag"]}


def agent_unavailable(state):
    """The coder stopped at its usage limit with nothing worth a PR. No draft and no tag, so a later
    run tries the build again."""
    return {"status": "agent_unavailable", "history": [
        f"Stopped: {state['agent_unavailable']}; nothing worth a PR yet, so no PR or tag"]}


def no_changes(state):
    """Verified clean with nothing to commit: the range already covers the target (open-ended
    pluginUntilBuild, or a merged bump), so there is no PR to open."""
    v, build = state["target_version"], state["target_build"]
    if not state.get("auto_gate"):
        return {"status": "already_compatible", "history": [f"Already compatible with {v}; nothing to ship"]}
    # Scheduled runs skip a build only if its tag or PR exists; without the tag the next run would
    # build and verify the same build again. HEAD is the base commit here.
    wt = state["worktree"]
    return _publish(state, publish.Intent(
        kind="tag", worktree=wt, sha=head_sha(wt), tag=checked_tag(build),
        done=f"Already compatible with {v} ({build}); pushed tag {checked_tag(build)}"))


def finish(state):
    if state.get("status") == "running":
        return {"status": "rejected", "history": ["Stopped by maintainer"]}
    return {}
