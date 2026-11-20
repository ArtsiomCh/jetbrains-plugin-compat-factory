"""Graph nodes. Each takes the state and returns a partial update."""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from langgraph.types import interrupt

from .agents import (VERDICTS_FILE, build_codex_review_prompt, build_fix_prompt, review_diff,
                     run_coding_agent, summarize_agent_output)
from .codex_pr_review import (codex_activity, codex_findings, post_reply, pr_number, read_verdicts,
                              reply_text, review_finished)
from .jetbrains import latest_release
from .repo_ops import (bump_gradle_properties, branch_of, commit_all, commits_ahead,
                       parse_verifier_reports, pr_exists, remote_branch_exists, has_blocking, sh, tail)

DEFAULT_VERIFY = ["./gradlew", "--no-daemon", "--console=plain",
                  "buildPlugin", "test", "verifyPlugin"]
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


# ---------------------------------------------------------------- 1. what are we targeting?

def detect_target(state):
    version, build = state.get("target_version"), state.get("target_build")
    if not build:
        version, build = latest_release(state.get("product_code", "IIU"), state.get("channel", "release"))
    version = version or f"build {branch_of(build)}"
    branch = f"compat/{branch_of(build)}"

    remote = state.get("repo_url") or "origin"
    cwd = None if state.get("repo_url") else _repo(state)
    if remote_branch_exists(remote, branch, cwd):
        handled = f"{branch} already exists on the remote"
    elif pr_exists(branch, cwd, state.get("repo_url")):
        handled = f"a PR from {branch} already exists (open, merged or closed)"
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
    wt = repo.parent / ".compat-worktrees" / f"{repo.name}-{branch_of(state['target_build'])}"
    sh(["git", "fetch", "--prune", "origin"], cwd=repo, check=True)
    if not wt.exists():  # idempotent: a resumed run reuses the worktree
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

def verify(state):
    wt = Path(state["worktree"])
    reports = wt / "build" / "reports" / "pluginVerifier"
    shutil.rmtree(reports, ignore_errors=True)  # no stale reports from the previous attempt

    rc, out = sh(state.get("verify_cmd") or DEFAULT_VERIFY, cwd=wt, timeout=2 * 3600)
    problems = parse_verifier_reports(reports)
    if rc != 0 and not has_blocking(problems):
        problems.append({"kind": "build", "text": tail(out, 80), "source": "gradle"})

    counts: dict[str, int] = {}
    for p in problems:
        counts[p["kind"]] = counts.get(p["kind"], 0) + 1
    return {"build_ok": rc == 0, "problems": problems,
            "has_changes": commits_ahead(wt, f"origin/{_base(state)}") > 0,
            "history": [f"Verify (attempt {state.get('attempts', 0)}): exit {rc}, problems {counts or 'none'}"]}


# ---------------------------------------------------------------- 5. coding agent

def fix(state):
    attempt = state.get("attempts", 0) + 1
    rc, out = run_coding_agent(state["worktree"], build_fix_prompt(state))
    changed = commit_all(state["worktree"],
                         f"Fix compatibility with {state['target_version']} (agent attempt {attempt})")
    history = [f"Agent attempt {attempt}: exit {rc}, {'changes committed' if changed else 'no changes'}"]
    if out.strip():
        history.append(summarize_agent_output(out))
    return {"attempts": attempt, "decision": {},  # the maintainer's note has been used
            "history": history}


# ---------------------------------------------------------------- 6. independent review

def review(state):
    _, diff = sh(["git", "diff", f"origin/{_base(state)}...HEAD"], cwd=state["worktree"])
    result = review_diff(diff, state)
    return {"review": result,
            "history": [f"Review: {result['verdict']} ({len(result['concerns'])} concerns)"]}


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
    leftover = [p for p in state.get("problems", []) if p["kind"] != "build"]
    if leftover:
        lines += ["", "<details><summary>Verifier findings</summary>", "", "```"]
        lines += [f"[{p['kind']}] {p['text']}" for p in leftover[:100]] + ["```", "</details>"]
    lines += ["", "<details><summary>Factory log</summary>", ""]
    lines += [f"- {h.splitlines()[0]}" for h in state.get("history", []) if h.strip()]
    lines += ["</details>"]
    return "\n".join(lines)


def _push_and_pr(state, title: str, body: str, draft: bool) -> str:
    wt = state["worktree"]
    # Plain push (also in reply_codex_review): detect_target checked the branch is new, and only
    # the factory pushes to it, so a conflict here should fail loudly.
    sh(["git", "push", "-u", "origin", state["branch"]], cwd=wt, check=True)
    cmd = ["gh", "pr", "create", "--base", _base(state), "--head", state["branch"],
           "--title", title, "--body", body] + (["--draft"] if draft else [])
    _, out = sh(cmd, cwd=wt, check=True)
    return out.strip().splitlines()[-1]


def open_pr(state):
    v = state["target_version"]
    # Not a draft even under auto_gate: Codex's automatic review runs when a PR is opened for review,
    # and merging is the maintainer's gate.
    url = _push_and_pr(state, f"Compatibility with {v}",
                       _pr_body(state, f"Widens compatibility to {v} ({state['target_build']})."),
                       draft=False)
    return {"pr_url": url, "status": "pr_opened", "history": [f"PR opened: {url}"]}


def escalate(state):
    v = state["target_version"]
    url = _push_and_pr(state, f"[needs human] Compatibility with {v}",
                       _pr_body(state, f"The factory could not finish {v} compatibility "
                                       f"after {state.get('attempts', 0)} agent attempts."),
                       draft=True)
    return {"pr_url": url, "status": "escalated", "history": [f"Escalated as draft PR: {url}"]}


# ---------------------------------------------------------------- 9. Codex review on the PR

CODEX_POLL_SECONDS = 60


def wait_codex_review(state):
    minutes = state.get("codex_review_wait", 0)
    pr, wt = pr_number(state["pr_url"]), state["worktree"]
    deadline = time.monotonic() + minutes * 60
    while not review_finished(activity := codex_activity(pr, wt)):
        if time.monotonic() >= deadline:
            return {"codex_findings": [],
                    "history": [f"No Codex review within {minutes} min; check Code review is on for the repo"]}
        time.sleep(CODEX_POLL_SECONDS)
    findings = codex_findings(activity["inline"])
    return {"codex_findings": findings, "history": [f"Codex review: {len(findings)} inline comment(s)"]}


def address_codex_review(state):
    wt = state["worktree"]
    _, head = sh(["git", "rev-parse", "HEAD"], cwd=wt, check=True)
    rc, out = run_coding_agent(wt, build_codex_review_prompt(state, state["codex_findings"]))
    verdicts = read_verdicts(Path(wt) / VERDICTS_FILE)  # before commit_all, which would commit it
    changed = commit_all(wt, f"Address Codex review of {state['target_version']} compatibility")
    fixed = sum(v.get("verdict") == "fixed" for v in verdicts)
    history = [f"Codex comments: agent exit {rc}, {fixed}/{len(state['codex_findings'])} judged real, "
               f"{'changes committed' if changed else 'no changes'}"]
    if out.strip():
        history.append(summarize_agent_output(out))
    # attempts restarts: the fix loop after this verify gets its own budget.
    return {"phase": "codex_review", "pr_head": head.split()[0], "attempts": 0,
            "codex_verdicts": verdicts, "codex_changed": changed, "history": history}


def reply_codex_review(state):
    """Push the Codex fixes only if they passed verify and review; otherwise drop them. Then answer
    every Codex comment in its thread."""
    wt, pr = state["worktree"], pr_number(state["pr_url"])
    changed = bool(state.get("codex_changed"))
    passed = (changed and state.get("build_ok") and not has_blocking(state.get("problems", []))
              and (state.get("review") or {}).get("verdict") == "approve")
    sha = None
    if passed:
        sh(["git", "push", "origin", state["branch"]], cwd=wt, check=True)
        _, out = sh(["git", "rev-parse", "--short", "HEAD"], cwd=wt, check=True)
        sha = out.split()[0]
    elif changed:
        sh(["git", "reset", "--hard", state["pr_head"]], cwd=wt, check=True)

    verdicts = {str(v["id"]): v for v in state.get("codex_verdicts", [])}
    for f in state.get("codex_findings", []):
        post_reply(pr, f["id"], reply_text(verdicts.get(str(f["id"])), sha, changed and not passed), wt)
    outcome = f"pushed {sha}" if sha else ("fixes dropped" if changed else "no code changes")
    return {"history": [f"Codex review handled: {outcome}, replied to {len(state.get('codex_findings', []))} comment(s)"]}


def no_changes(state):
    """Verified clean with nothing to commit: the range already covers the target (open-ended
    pluginUntilBuild, or a merged bump), so there is no PR to open."""
    v = state["target_version"]
    if not state.get("auto_gate"):
        return {"status": "already_compatible", "history": [f"Already compatible with {v}; nothing to ship"]}
    # Scheduled runs skip a target only if its branch or PR exists; without this marker the next
    # run would build and verify the same target again.
    sh(["git", "push", "origin", state["branch"]], cwd=state["worktree"], check=True)
    return {"status": "already_compatible",
            "history": [f"Already compatible with {v}; pushed {state['branch']} as a marker"]}


def finish(state):
    if state.get("status") == "running":
        return {"status": "rejected", "history": ["Stopped by maintainer"]}
    return {}
