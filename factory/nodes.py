"""Graph nodes. Each takes the state and returns a partial update."""
from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import time
from pathlib import Path

from langgraph.types import interrupt

from . import quota, transcripts
from .agents import (LEFTOVERS_FILE, MAX_DIFF_CHARS, USAGE_LIMIT, PreviousReview, agent_message, agent_spec,
                     asks_for_cleanup, build_fix_prompt, build_wrap_up_prompt, goal_usages,
                     is_usage_limit, new_commit_msg_file, parse_spec, read_leftovers, read_message_file,
                     recover_commit_message, review_diff, review_history, reviewer_spec, run_coding_agent,
                     summarize_agent_output, wrap_up_writes)
from .jetbrains import latest_release, release_version
from .platform_sources import branch_of_coord, ensure_sources, is_complete, sources_root, version_of_branch
from .repo_ops import (GRADLE_RAN, MACHINE_FAILURE, NO_VERIFIER_IDE, TRANSCRIPTS_ENV, SetupError, build_scripts_changed,
                       branch_prs, bump_gradle_properties, branch_of, build_tuple, commit_all, commits_ahead,
                       discard_changes, get_prop, goal_texts, guard_checks, handles_build, has_blocking, head_sha,
                       ignored, open_prs, parse_pr_url, parse_verifier_reports, remote_ref_exists, sh, sh_stdout,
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
    started = time.monotonic()
    rc, out = sh(cmd, cwd=wt, timeout=2 * 3600, env=untrusted_env(target_ide=target_ide(state)))
    minutes = (time.monotonic() - started) / 60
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
    update = {"build_ok": rc == 0, "problems": problems,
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
    wt = state["worktree"]
    history, spec = [], None
    if not os.environ.get("FACTORY_AGENT_CMD"):  # a custom coder's quota is its own business
        cli = parse_spec(agent_spec())[0]
        reading = quota.read(agent_spec())
        spec, note = quota.choose(agent_spec(), os.environ.get("FACTORY_AGENT_FALLBACK"), reading)
        history.append(f"{cli.capitalize()} quota before agent attempt {attempt}: {reading.text}; coder {note}")
        if reading.limited:  # a call would only fail; the maintainer's note stays for a later revise
            history.append(f"Agent attempt {attempt}: not started, {cli} is at its usage limit")
            return {"attempts": attempt, "history": history, "work_to_ship": _work_to_ship(state),
                    "agent_unavailable": f"{cli} usage limit: {reading.text}"}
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
              "history": history, "agent_unavailable": "", "review_unavailable": ""}
    update.update({k: v for k, v in sources.items() if k != "history"})
    if state.get("review_unavailable"):
        # A revise after a failed review: the last review that ran judged an older commit, whose
        # concerns the attempt since has answered. The maintainer's note leads instead.
        state = {**state, "review": {}}
    start = head_sha(wt)
    agent = run_coding_agent(wt, build_fix_prompt(state, msg_file),
                             read_dirs=list((state.get("platform_sources") or {}).values()),
                             target_ide=target_ide(state), wrap_up=build_wrap_up_prompt(state, msg_file),
                             wrap_up_writes=wrap_up_writes(state, msg_file), spec=spec)
    # A coder that commits itself (codex --full-auto, a custom one) goes through the same checks:
    # its commits become staged changes again.
    if head_sha(wt) != start:
        sh(["git", "reset", "-q", "--soft", start], cwd=wt, check=True)
    # Before staging, and only when the prompt asked for the file: a plugin could track one.
    reasons = (read_leftovers(Path(wt) / LEFTOVERS_FILE, goal_usages(state))
               if asks_for_cleanup(state) else {})
    text = read_message_file(Path(wt) / msg_file)
    trailer = f"Factory-Attempt: {attempt}"
    wrapped = " after a turn-limit wrap-up" if agent.wrapped_up else ""
    limited = agent.stopped == USAGE_LIMIT
    if agent.stopped:
        # ga_helper nightly (2026-11-27): a capped attempt's half-done edits were committed.
        saved = _save_edits(wt, attempt)
        discard_changes(wt)
        why = f"turn limit, then the wrap-up: {agent.stopped}" if agent.wrapped_up else agent.stopped
        outcome, reasons = f"unfinished ({why}), edits discarded{saved}", {}
    elif not stage_all(wt):
        outcome = f"no changes{wrapped}"
    else:
        message, recovered = agent_message(text, trailer), ""
        if message is None and agent.session:
            asked, limited = recover_commit_message(wt, agent.session,
                                                    sh_stdout(["git", "diff", "--cached"], cwd=wt), spec)
            message = agent_message(asked, trailer)
            recovered = " (message asked for again)" if message else ""
        if message is None:
            saved = _save_edits(wt, attempt)
            discard_changes(wt)
            outcome, reasons = f"no commit message saying what and why{wrapped}, edits discarded{saved}", {}
        else:
            commit_all(wt, message)
            outcome = f"committed{wrapped}{recovered}: {message.splitlines()[0]}"
    # After the wrap-up and the message recovery, which add to the same session.
    tools = transcripts.keep(agent.session, attempt)
    # Usage below the first line: the PR body's factory log takes only first lines.
    stats = (f"\nUsage: {agent.stats}" if agent.stats else "") + (f"\nTools: {tools}" if tools else "")
    history.append(f"Agent attempt {attempt}: exit {agent.rc}, {outcome}{stats}")
    if agent.output.strip():
        history.append(summarize_agent_output(agent.output))
    if limited:
        said = next((ln.strip() for ln in agent.output.splitlines() if is_usage_limit(ln)), "")
        update.update(agent_unavailable=f"{parse_spec(spec or agent_spec())[0]} usage limit"
                                        f"{f': {said[:200]}' if said else ''}",
                      work_to_ship=_work_to_ship(state))
    if reasons:
        update["leftover_reasons"] = {**state.get("leftover_reasons", {}), **reasons}
    return update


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
                          # Untruncated names: git shortens them to fit 80 columns without a terminal.
                          files=sh_stdout(["git", "diff", "--stat=1000,1000", f"{base}...HEAD"], cwd=wt).rstrip(),
                          earlier=state.get("earlier_concerns") or [])


def review(state):
    # The reviewer's inputs that can change: the commits and, for --also-fix, the coder's reasons for
    # usages it left (a reason-only retry must reach it).
    # A string: tuples would come back from the checkpoint as lists and never compare equal.
    head = head_sha(state["worktree"])
    key = head + json.dumps(state.get("leftover_reasons") or {}, sort_keys=True)
    attempt = state.get("attempts", 0)
    if state.get("reviewed") == key and state.get("review"):
        # Nothing new since: a second look could approve the diff the last one rejected.
        return {"review_unavailable": "",
                "history": [f"Review of attempt {attempt}: nothing new since the last "
                            f"review, its verdict ({state['review']['verdict']}) stands"]}
    base = f"origin/{_base(state)}"
    bump_only = not attempt and _is_factory_bump(state, base)
    llm = reviewer_spec() != "none" and not bump_only
    _, diff = sh(["git", "diff", f"{base}...HEAD"], cwd=state["worktree"])
    # Newest first: a cut keeps the reasoning of the latest attempt, which answers the last review.
    _, commits = sh(["git", "log", "--format=commit %h%n%B", f"{base}..HEAD"], cwd=state["worktree"])
    previous = _previous_review(state, base)
    notes, spec = [], None
    # Not when the guards reject the diff: no model is called, and the coder gets their concerns.
    if llm and not guard_checks(diff):
        cli = parse_spec(reviewer_spec())[0]
        reading = quota.read(reviewer_spec())
        spec, note = quota.choose(reviewer_spec(), os.environ.get("FACTORY_REVIEWER_FALLBACK"), reading)
        notes.append(f"{cli.capitalize()} quota before the review: {reading.text}; reviewer {note}")
        if reading.limited:
            return _review_unavailable(attempt, notes, {}, f"{cli} is at its usage limit: {reading.text}")
    # Guard checks alone need no sources.
    sources = platform_sources(state) if llm else {}
    notes[:0] = sources.get("history", [])
    state = {**state, **sources}

    def call():
        return review_diff(diff, state, commits.strip(), bump_only=bump_only, previous=previous, reviewer=spec)

    try:
        try:
            result = call()
        except REVIEWER_FAILURES as e:
            # Caught, not left to LangGraph's retry, whose last failure would crash the run with its commits.
            if isinstance(e, SetupError) or is_usage_limit(str(e)):  # fails the same way again
                raise
            time.sleep(REVIEW_RETRY_WAIT)
            result = call()
    except REVIEWER_FAILURES as e:
        return _review_unavailable(attempt, notes, sources, f"the reviewer failed: {_failure_reason(e)}")
    update = {"review": result, "reviewed": key, "reviewed_sha": head, "review_unavailable": "",
              # What the re-reviews since the last full review have asked for, so a later one checks
              # the fixes weren't undone.
              "earlier_concerns": [*previous.earlier, *previous.concerns] if previous else [],
              "history": [*notes, review_history(result, attempt)]}
    update.update({k: v for k, v in sources.items() if k != "history"})
    return update


# A failed CLI call, a missing verdict file, an invalid verdict (pydantic's ValidationError is a
# ValueError), a reviewer login gone mid-run (SetupError).
REVIEWER_FAILURES = (RuntimeError, OSError, ValueError)
REVIEW_RETRY_WAIT = 5.0


def _review_unavailable(attempt: int, notes: list[str], sources: dict, reason: str) -> dict:
    """The last review that ran stays in `review` (the next re-review builds on it); the run
    escalates the commits as they are (routes.after_review), never loses them. ga_helper cleanup
    (2026-11-28): Codex's usage limit at the second review crashed the run, and both attempts' commits
    were lost with the runner."""
    update = {"review_unavailable": reason,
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
        "non_blocking": sorted({p["kind"] for p in state.get("problems", [])}),
        "resume_with": {"action": "approve | revise | reject | retry_review", "note": "optional, used by revise"},
    })
    return {"decision": decision, "history": [f"Maintainer: {decision.get('action')}"]}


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
    # Not a draft even under auto_gate: merging is the maintainer's gate.
    url = _push_and_pr(state, title, _pr_body(state, header), draft=False)
    return {"pr_url": url, "status": "pr_opened", "history": [f"PR opened: {url}"]}


def escalate(state):
    v = state["target_version"]
    unverified = [p for p in state.get("problems", []) if p["kind"] == "unverified"]
    what = f"the {', '.join(state['also_fix'])} cleanup on {v}" if state.get("also_fix") else f"{v} compatibility"
    if unverified:
        header = f"The factory could not verify {v}: {unverified[0]['text']}"
    elif state.get("review_unavailable"):
        header = f"The review of {what} didn't run ({state['review_unavailable']}). The commits need a human review."
    elif state.get("agent_unavailable"):
        header = (f"The coder stopped on {what} ({state['agent_unavailable']}). This is the work from before it "
                  "stopped. If the stopped attempt had edits and the run keeps a coder-transcripts artifact, "
                  "they are there as attempt-N/edits.patch (the factory log says).")
    else:
        header = f"The factory could not finish {what} after {state.get('attempts', 0)} agent attempts."
    title = (f"[needs human] Remove {', '.join(state['also_fix'])} API usages ({v})" if state.get("also_fix")
             else f"[needs human] Compatibility with {v}")
    url = _push_and_pr(state, title, _pr_body(state, header), draft=True)
    return {"pr_url": url, "status": "escalated", "history": [f"Escalated as draft PR: {url}"]}


def cleanup_done(state):
    """--also-fix ended without a PR. No tag either: tags mark the daily compatibility check."""
    kinds = ", ".join(state["also_fix"])
    if not state.get("goal_baseline"):
        return {"status": "nothing_to_fix", "history": [f"No {kinds} usages reported; nothing to fix"]}
    if state.get("agent_unavailable"):
        return agent_unavailable(state)
    return {"status": "goal_not_met", "history": [
        f"No {kinds} usage removed after {state.get('attempts', 0)} agent attempt(s); no PR"]}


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
    sh(["git", "push", "origin", f"HEAD:refs/tags/{checked_tag(build)}"], cwd=state["worktree"], check=True)
    return {"status": "already_compatible",
            "history": [f"Already compatible with {v} ({build}); pushed tag {checked_tag(build)}"]}


def finish(state):
    if state.get("status") == "running":
        return {"status": "rejected", "history": ["Stopped by maintainer"]}
    return {}
