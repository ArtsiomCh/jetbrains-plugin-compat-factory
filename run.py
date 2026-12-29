#!/usr/bin/env python3
"""Run the factory locally with a SQLite snapshot, so a paused run can be resumed later.

  python run.py start  --repo ../my-plugin   # use the GitHub default branch, detect latest IDE, ask at the gate
  python run.py start  --repo ../my-plugin --remote private --base main   # override both choices
  python run.py start  --repo ../my-plugin --target-build 253.28294.334 --target-version 2025.3
  python run.py start  --repo . --auto-gate   # unattended: no prompt; merging the PR is the gate
  python run.py start  --repo ../my-plugin --no-wait   # pause at the gate and exit
  python run.py start  --repo ../my-plugin --also-fix deprecated   # manual cleanup run
  python run.py resume --thread <id> --action approve|revise|reject|retry_review [--note "..."]
  python run.py start  --repo . --auto-gate --paused due   # continue a paused draft when nothing is new
  python run.py detect --repo .   # a preview: is there work? Prints work=true|false
  python run.py prepare --repo . --paused due --out prep/   # detect, fetch, worktree: the part that needs GitHub ...
  python run.py start --from-prep prep/ --repo work/plugin --auto-gate --intent w.json   # ... the rest, offline ...
  python run.py publish --intent w.json --prep prep/ --bundle w.json.bundle --repo pub/plugin   # ... its write, checked
  python run.py retro --thread <id>   # evaluate a recorded run without continuing the graph

Exit codes: 0 done (including a PR, a draft held for review or escalated, a pause, a hand-over or a recorded write), 1 goal_not_met (--also-fix removed
nothing), agent_unavailable or out_of_time (the coder's usage limit or the CI job's time ran out
with nothing worth a PR) or
verify_problems (--verify-only found a failed build, blocking problems or no report for the
target), 2 setup_error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from factory import nodes, prep, providers, publish, selfeval, snapshots, transcripts
from factory.agents import SAME_VENDOR_REVIEW_NOTE, reviewer_spec, same_vendor_review
from factory.graph import Runner, retried
from factory.nodes import detect_target, worktree_path
from factory.orchestration import sessions
from factory.repo_ops import (CLEANUP_KINDS, TRANSCRIPTS_ENV, SetupError, check_remote, select_remote, has_blocking,
                              parse_also_fix, sh)
from factory.routes import DEFAULT_MAX_FIX_ATTEMPTS

FAILED_STATUSES = {"goal_not_met", "verify_problems", "agent_unavailable", "out_of_time"}
GATE_ACTIONS = ["approve", "revise", "reject", "retry_review"]
FACTORY_TREE = Path(__file__).resolve().parent


def also_fix_arg(spec: str) -> list[str]:
    try:
        return parse_also_fix(spec)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def build_arg(build: str) -> str:
    """At the start, not at publish: the branch and tag named after the build must pass publish's check
    (publish._invalid), which would otherwise refuse the write after all the agents' work."""
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)+", build):
        raise argparse.ArgumentTypeError("a build number such as 263.7307.200")
    return build


def log(node: str, lines) -> None:
    """A node's history lines in the run log, redacted: they carry agent and tool output."""
    secrets = transcripts.secret_values()
    for line in lines:
        print(f"[{node}] {transcripts.redact(line, secrets)}")


def drive(runner, decision, interactive: bool) -> str | None:
    """Returns the final status, the verify-only verdict, or None while paused at the gate."""
    thread = runner.thread
    while True:
        runner.run(decision, log=log)
        if runner.step == "end":
            final = runner.state
            if final.get("status") == "verify_only":
                print("\n=== Verify only: stopped after verify ===")
                for p in final.get("problems", []):
                    print(transcripts.redact(f"\n[{p['kind']}] {p['source']}\n{p['text']}"))
                ok = final.get("build_ok") and not has_blocking(final.get("problems", []))  # as routes.after_verify
                status = "verified" if ok else "verify_problems"
                print(f"\nstatus={status} build_ok={final.get('build_ok')} thread={thread}")
                return status
            print(f"\nstatus={final.get('status')} pr={final.get('pr_url', '-')} thread={thread}")
            # For the hub's compute job: publish_pending decides whether its publish job runs.
            step_output({"status": final.get("status", ""), "pr_url": final.get("pr_url", "")})
            return final.get("status")

        paused = nodes.gate_prompt(runner.state)
        print("\n=== Waiting for you ===\n" + json.dumps(transcripts.redact_data(paused), indent=2, default=str))
        if refusal := paused.get("publish_refused"):
            print(f"\nFix the branch or restore the destination, then: python run.py resume --thread {thread} --action approve")
            print(transcripts.redact(f"\nstatus={publish.REFUSED}\n{refusal_line(refusal)}"), file=sys.stderr)
            return publish.REFUSED
        if not interactive:
            print(f"\nResume later: python run.py resume --thread {thread} --action approve")
            return None
        action = input(f"{' / '.join(GATE_ACTIONS)} > ").strip() or "reject"
        note = input("note for the agent > ").strip() if action == "revise" else ""
        decision = {"action": action, "note": note}


def drive_local(runner, decision, interactive: bool, db: str, value: str) -> str | None:
    thread = runner.thread
    out = selfeval.local_dir(db, thread)
    previous = os.environ.get(TRANSCRIPTS_ENV)
    evidence = Path(previous) if previous else out / "transcripts"
    outcome = ""
    try:
        if value != "off" and previous is None:
            os.environ[TRANSCRIPTS_ENV] = str(evidence.resolve())
        status = drive(runner, decision, interactive)
        outcome = status or ""
        return status
    except (KeyboardInterrupt, EOFError):
        outcome = "aborted"
        raise
    except Exception as e:
        outcome = "setup_error" if isinstance(e, SetupError) else "failed"
        raise
    finally:
        if previous is None:
            os.environ.pop(TRANSCRIPTS_ENV, None)
        if outcome and outcome != publish.REFUSED and value != "off":
            selfeval.deliver(lambda: runner.state, out, tree=FACTORY_TREE, outcome=outcome,
                             setting_override=value, evidence=evidence)


def detect(inp: dict, attempts: int = 3, wait: float = 5.0) -> bool:
    """The graph's first node alone, without Gradle, agents or a checkpoint: a preview of what a run
    would pick (a build, a cleanup, a paused PR). Reads GitHub and the releases feed; writes nothing."""
    update = retried("detect_target", lambda: detect_target(inp), attempts, wait)
    log("detect_target", update.get("history", []))
    work = update.get("status") == "running"
    outputs = {"work": str(work).lower(), "target_build": update.get("target_build", ""),
               "target_version": update.get("target_version", ""),
               "paused_pr": str((update.get("resume") or {}).get("number", ""))}
    print(" ".join(f"{k}={v}" for k, v in outputs.items()))
    return work


def publish_recorded(path: str, prep_dir: Path, bundle: Path, repo: Path, attempts: int = 3,
                     wait: float = 5.0) -> str:
    """Does the GitHub write a run continued from `prepare` recorded (`start --from-prep --intent`),
    rebuilt from prepare's record in a new repository (publish.checked). Writes status and pr_url to
    $GITHUB_OUTPUT, as drive does for a run that published itself."""
    record = prep.read(prep_dir)
    try:
        intent = publish.load(path)
    except (OSError, ValueError) as e:
        raise publish.Refused(f"the recorded write is unusable: {e}") from e
    prep.materialize(record, prep_dir, repo.resolve(), None)
    # No bundle for a write that pushes no commit (a tag, a hand-over).
    intent, lease = publish.checked(intent, record, repo.resolve(), bundle if bundle.exists() else None)
    # The first call in a rerun may follow a successful write by an earlier job.
    update = retried("publish", lambda: publish.reconcile(intent, lease), attempts, wait)
    log("publish", update["history"])
    print(f"\nstatus={update['status']} pr={update.get('pr_url', '-')}")
    step_output({"status": update["status"], "pr_url": update.get("pr_url", "")})
    return update["status"]


def prepare_run(inp: dict, out: Path, verify_only: bool) -> str:
    """The part of a run that needs GitHub: detect_target and prepare_worktree, through the graph (its
    routes and retries), stopped before bump_versions. A hand-over is carried out here; with work, the
    record and bundle `start --from-prep` continues from go to `out` (factory/prep.py)."""
    out = out.resolve()  # git writes the bundle from the plugin's directory
    (out / prep.RECORD).unlink(missing_ok=True)  # an earlier run's must not be continued for this one
    prep.check_full_history(Path(inp["repo_path"]))
    runner = Runner(inp)
    runner.run(prepare=True, log=log)
    values, work = runner.state, runner.step == "bump_versions"
    if work:
        prep.write(values, out, verify_only)
    status = "prepared" if work else values.get("status", "")
    resume = values.get("resume") or {}
    outputs = {"work": str(work).lower(), "status": status, "pr_url": values.get("pr_url", ""),
               "target_build": values.get("target_build", ""), "target_version": values.get("target_version", ""),
               "paused_pr": str(resume.get("number", ""))}
    print("\n" + " ".join(f"{k}={v}" for k, v in outputs.items()))
    step_output(outputs)
    return status


def seed(runner, record: dict, prep_dir: Path, repo: Path, options: dict) -> None:
    """Continue on this machine with new checkout paths and the prepared history."""
    state = record["state"]
    wt = worktree_path(state, repo)
    prep.materialize(record, prep_dir, repo, wt)
    runner.state = {**state, **options, "repo_path": str(repo), "worktree": str(wt), "from_prep": True,
                    "history": [*state.get("history", []), f"Continued from the prepared run in {wt.name}"]}
    runner.step = "verify" if state.get("exception") else "bump_versions"
    runner.prepared()


def refusal_line(e: Exception) -> str:
    """One bounded line: a refusal quotes the run's own values (field names, paths), and a line of them
    starting with :: would be a workflow command."""
    return " ".join(str(e).split())[:1000]


def result_bundle(intent: str | Path) -> Path:
    """Named after the whole intent file, so it can't be another file's sibling (w.json -> w.json.bundle)."""
    return Path(f"{intent}.bundle")


def bundle_result(intent: Path, repo: Path) -> None:
    """The commit a prepared run's write pushes, for `publish --bundle`: the intent alone names a sha the
    publishing job doesn't have. The whole branch, so the bundle needs nothing the publisher lacks."""
    written = publish.load(intent)
    if written.kind in ("pr", "resumed"):
        refs = [f"refs/heads/{written.branch}"]
        if publish.EXCEPTION_BRANCH.fullmatch(written.branch) and written.evidence:
            reviewed = written.evidence["round"]["sha"]
            sh(["git", "update-ref", publish.REVIEW_REF, reviewed], cwd=repo, check=True)
            refs.append(publish.REVIEW_REF)
        sh(["git", "bundle", "create", str(result_bundle(intent).resolve()), *refs],
           cwd=repo, check=True, timeout=1800)


def step_output(outputs: dict[str, str]) -> None:
    """Appends to $GITHUB_OUTPUT when set. Values must be single-line."""
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.writelines(f"{k}={v}\n" for k, v in outputs.items())


def add_target_args(p: argparse.ArgumentParser) -> None:
    """What decides the target: shared by start, detect and prepare, so all decide the same way."""
    p.add_argument("--repo", required=True)
    p.add_argument("--remote", help="configured remote name (origin, otherwise the only remote)")
    p.add_argument("--base", help="base branch (default from GitHub)")
    p.add_argument("--product", default="IIU")
    p.add_argument("--channel", default="release", choices=["release", "eap"])
    p.add_argument("--target-build", type=build_arg)
    p.add_argument("--target-version")
    p.add_argument("--also-fix", type=also_fix_arg, default=[], metavar="KINDS",
                   help=f"manual cleanup: also remove these verifier kinds ({', '.join(CLEANUP_KINDS)}, "
                        "any combination, comma- or space-separated, or all) on branch compat-cleanup/<build>")
    p.add_argument("--paused", choices=["due", "any"],
                   help="with no new build to check, continue a draft labelled compat-factory-paused: one "
                        "whose usage limit has reset (due), or the oldest regardless (any)")


@contextmanager
def _remote_preflight():
    # CLI preflight runs outside the graph's retry policy.
    try:
        yield
    except SetupError:
        raise
    except (RuntimeError, OSError) as e:
        raise SetupError(str(e)) from e


def target_input(args) -> dict:
    inp = {"repo_path": args.repo, "remote": args.remote, "remote_identity": args.remote_identity,
           "product_code": args.product, "channel": args.channel}
    if args.base is not None:
        inp["base_branch"] = args.base
    for key in ("target_build", "target_version"):
        if getattr(args, key):
            inp[key] = getattr(args, key)
    if args.also_fix:
        inp["also_fix"] = args.also_fix
    if args.paused:
        inp["resume_mode"] = args.paused
    return inp


def main() -> int:
    # A pipe (CI) makes stdout block-buffered: a nightly run (2026-11-27) printed its whole
    # hour of progress in the last second.
    sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="factory.sqlite")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("start")
    add_target_args(s)
    s.add_argument("--platform-version")
    s.add_argument("--agent", "--coder", help="coding agent, vendor[:model[:effort]]")
    s.add_argument("--orchestrator", help="coordinator, vendor[:model[:effort]] (defaults to the native coder)")
    s.add_argument("--reviewer", help="required reviewer, vendor[:model[:effort]]")
    s.add_argument("--reviewer-second", "--second-reviewer", help="optional reviewer spec or none")
    s.add_argument("--max-fix-attempts", type=int, default=DEFAULT_MAX_FIX_ATTEMPTS)
    s.add_argument("--auto-gate", action="store_true")
    s.add_argument("--verify-cmd",
                   help="replaces `gradlew --no-daemon --console=plain buildPlugin test verifyPlugin`; "
                        "runs in the worktree, and a relative program path is resolved there")
    s.add_argument("--verify-only", action="store_true",
                   help="stop after verify and print the problems: no agent, no review, no push or PR")
    s.add_argument("--no-wait", action="store_true")
    s.add_argument("--thread")
    s.add_argument("--self-eval", help=f"override {selfeval.SETTING}: auto, off or vendor:model:effort")
    s.add_argument("--intent", metavar="FILE",
                   help="with --from-prep: record the run's GitHub write (PR, pause, hand-over, tag) here for "
                        "`publish` instead of doing it; the run ends with status publish_pending")
    s.add_argument("--from-prep", metavar="DIR",
                   help="continue what `prepare` left in DIR, in a new repository at --repo; the target "
                        "comes from DIR. Needs --auto-gate and --intent: nothing here reaches GitHub")

    p = sub.add_parser("prepare")
    add_target_args(p)
    p.add_argument("--verify-only", action="store_true", help="the continuing run stops after verify")
    p.add_argument("--out", required=True, metavar="DIR", help="where the record and the bundle go")

    pb = sub.add_parser("publish")
    pb.add_argument("--intent", required=True, metavar="FILE", help="what `start --from-prep --intent` recorded")
    pb.add_argument("--prep", required=True, metavar="DIR",
                    help="the prepared run's directory: its record decides what may be published")
    pb.add_argument("--bundle", required=True, metavar="FILE",
                    help="the bundle `start --from-prep` wrote next to the intent (absent when nothing is pushed)")
    pb.add_argument("--repo", required=True, metavar="DIR", help="a new directory to rebuild the repository in")

    r = sub.add_parser("resume")
    r.add_argument("--thread", required=True)
    r.add_argument("--action", choices=GATE_ACTIONS, help="only for a pending human gate")
    r.add_argument("--note", default="")

    retro = sub.add_parser("retro")
    retro.add_argument("--thread", required=True)
    retro.add_argument("--self-eval")
    retro.add_argument("--out", type=Path)
    retro.add_argument("--publish-dir", type=Path)
    retro.add_argument("--factory-outcome", choices=["success", "failure", "cancelled", "skipped"], default="success")

    add_target_args(sub.add_parser("detect"))

    args = ap.parse_args()
    if args.cmd == "retro":
        if args.factory_outcome == "cancelled":
            print("Self-evaluation skipped: the factory step was cancelled.")
            return 0
        local = selfeval.local_dir(args.db, args.thread)
        out = args.out or local
        evidence = Path(path) if (path := os.environ.get(TRANSCRIPTS_ENV)) else local / "transcripts"
        return selfeval.deliver(lambda: selfeval.checkpoint(args.db, args.thread), out, tree=FACTORY_TREE,
                                outcome="failed" if args.factory_outcome == "failure" else "",
                                setting_override=args.self_eval, publish_dir=args.publish_dir, evidence=evidence)
    if args.cmd in ("start", "prepare") and args.paused:
        # A paused PR is continued without a gate: merging it is the maintainer's.
        if args.verify_only:
            ap.error("--paused can't go with --verify-only")
        if args.cmd == "start" and not args.auto_gate:
            ap.error("--paused needs --auto-gate")
    if args.cmd == "start" and args.intent and not args.from_prep:
        # Only a prepared run's write can be checked when it's published (publish.checked).
        ap.error("--intent needs --from-prep")
    record = None
    codex = None
    if args.cmd == "start" and args.from_prep:
        if not (args.auto_gate and args.intent):
            ap.error("--from-prep needs --auto-gate and --intent: the continuing run has no GitHub access")
        if (args.target_build or args.target_version or args.also_fix or args.paused
                or args.remote is not None or args.verify_only or (args.base, args.product, args.channel) != (None, "IIU", "release")):
            ap.error("with --from-prep, the remote, the base, the target, the paused PR and --verify-only come from the "
                     "prepared run")
        record = prep.read(Path(args.from_prep))
        if not record["verify_only"]:
            codex = os.environ.get("FACTORY_CODEX_AVAILABLE")
    verify_only = args.cmd == "start" and (args.verify_only or bool(record and record["verify_only"]))
    roles = {}
    orchestrator = ""
    if args.cmd == "start":
        value = args.self_eval if args.self_eval is not None else os.environ.get(selfeval.SETTING) or "auto"
        if not verify_only:
            choices = {}
            for key, flag, override in ((providers.AGENT, "--agent", args.agent),
                                        (providers.ORCHESTRATOR, "--orchestrator", args.orchestrator),
                                        (providers.REVIEWER, "--reviewer", args.reviewer),
                                        (providers.SECOND, "--reviewer-second", args.reviewer_second)):
                if override is not None:
                    if not override:
                        ap.error(f"{flag} cannot be empty")
                    if override != "none" or key in (providers.AGENT, providers.ORCHESTRATOR):
                        try:
                            providers.parse_spec(override)
                        except ValueError as error:
                            ap.error(f"{flag}: {error}")
                    choices[key] = override
            env = providers.overrides(os.environ, choices)
            if args.agent:
                os.environ.pop("FACTORY_AGENT_CMD", None)
                env.pop("FACTORY_AGENT_CMD", None)
            try:
                roles = providers.resolve(env, None if codex is None else codex == "true",
                                          claude=env.get("FACTORY_CLAUDE_AVAILABLE") != "false")
                orchestrator = providers.orchestrator(env, roles)
                automatic = value == "auto"
                value = selfeval.for_roles(value, {} if env.get("FACTORY_AGENT_CMD") else roles)
                if value.startswith("codex:"):
                    if automatic and not selfeval.codex_available():
                        ap.error("The selected roles require a Codex login. Run 'codex login'.")
                    if not automatic:
                        selfeval.resolve(value)
                if not (value.startswith("codex:") and orchestrator.partition(":")[0] == "codex"):
                    providers.require_orchestrator_login(orchestrator)
            except ValueError as e:
                ap.error(str(e))
            os.environ.update(roles)
            os.environ[providers.ORCHESTRATOR] = orchestrator
            os.environ[selfeval.SETTING] = value
            if same_vendor_review(reviewer_spec()):
                print(SAME_VENDOR_REVIEW_NOTE, flush=True)
    if args.cmd in ("start", "detect", "prepare") and not record:
        with _remote_preflight():
            args.remote = select_remote(args.repo, args.remote)
            args.remote_identity = check_remote(args.repo, args.remote)
    if args.cmd == "detect":
        detect(target_input(args))
        return 0
    if args.cmd == "prepare":
        # detect_target's run_id travels in the record: the continuing run's write is this run's.
        with snapshots.checkout_lock(args.repo):
            inp = target_input(args)
            if raw := os.environ.get("FACTORY_EXCEPTION"):
                if args.verify_only or args.also_fix or args.target_build or args.paused:
                    ap.error("Exception preparation cannot use compatibility options")
                inp["exception"] = json.loads(raw)
            prepare_run(inp, Path(args.out), args.verify_only)
        return 0
    if args.cmd == "publish":
        publish_recorded(args.intent, Path(args.prep), Path(args.bundle), Path(args.repo))
        return 0
    with snapshots.database(args.db) as db, ExitStack() as locks:
        decision = None
        if args.cmd == "start":
            locks.enter_context(snapshots.checkout_lock(args.repo))
            options = {"max_fix_attempts": args.max_fix_attempts, "auto_gate": args.auto_gate,
                       "self_eval": value, "verify_only": verify_only, "agent_roles": roles,
                       "custom_coder": bool(os.environ.get("FACTORY_AGENT_CMD"))}
            if orchestrator:
                options["orchestrator"] = orchestrator
            if args.platform_version:
                options["platform_version"] = args.platform_version
            if args.verify_cmd:
                options["verify_cmd"] = shlex.split(args.verify_cmd, posix=os.name != "nt")
            thread = args.thread or f"compat-{uuid.uuid4().hex[:8]}"
            runner = Runner({}, db=db, thread=thread, sessions=None if verify_only else sessions.session)
            print(f"thread={thread}")
            if db.execute("SELECT 1 FROM runs WHERE thread=?", (thread,)).fetchone():
                ap.error(f"thread {args.thread} already has a run; use `resume`, or start without --thread")
            if args.intent:
                # An earlier run's write must not be published for this one, which may end without any.
                # After the thread check: a refused start keeps a write still waiting for `publish`.
                Path(args.intent).unlink(missing_ok=True)
                result_bundle(args.intent).unlink(missing_ok=True)
                options["intent_file"] = str(Path(args.intent).resolve())
            if record:
                seed(runner, record, Path(args.from_prep), Path(args.repo).resolve(), options)
            else:
                runner.state = {**target_input(args), **options, "history": []}
            interactive = not (args.no_wait or args.auto_gate)
        else:
            runner = Runner.load(db, args.thread, sessions=sessions.session)
            if repo := runner.state.get("repo_path"):
                locks.enter_context(snapshots.checkout_lock(repo))
                # Another process may have finished between discovery and acquisition.
                runner = Runner.load(db, args.thread, sessions=sessions.session)
            state = runner.state
            if runner.step == "end":
                raise SetupError("This run has already finished.")
            if args.action:
                if runner.step != "human_gate" or runner.pending:
                    raise SetupError("No pending human gate. Omit --action to recover the interrupted run.")
                decision = {"action": args.action, "note": args.note}
            # A crash can leave only finish() to record the saved rejection.
            rejecting = args.action == "reject" or (
                runner.step == "done" and runner.pending is None and state.get("status") == "running"
                and (state.get("decision") or {}).get("action") == "reject")
            needs_agents = (not state.get("verify_only") and args.action not in ("approve", "reject")
                            and runner.step in ("detect_target", "prepare_worktree", "bump_versions", "verify",
                                                "coordinate", "fix", "review", "human_gate"))
            if not state.get("verify_only") and not rejecting and state.get("agent_roles"):
                try:
                    providers.restore_roles(state)
                    if needs_agents:
                        providers.require_orchestrator_login(state["orchestrator"])
                except ValueError as e:
                    ap.error(str(e))
            if not rejecting and (repo := state.get("repo_path")):
                with _remote_preflight():
                    check_remote(repo, state.get("remote") or "origin", state.get("remote_identity") or "",
                                 state.get("repo_url"))
            if not rejecting and state.get("worktree") and runner.checkout_identity() != runner.identity:
                raise SetupError("Checkout identity changed. Restore the original checkout or start a new run.")
            if needs_agents and not state.get("agent_roles"):
                raise SetupError("Missing saved agent roles. Start a new run.")
            interactive = True
            value = state.get("self_eval", os.environ.get(selfeval.SETTING) or "auto")
            os.environ[selfeval.SETTING] = value
        if runner.state.get("verify_only") or runner.state.get("intent_file") or record:
            status = drive(runner, decision, interactive)
        else:
            status = drive_local(runner, decision, interactive, args.db, value)
        if status == publish.PENDING:
            bundle_result(Path(runner.state["intent_file"]), Path(runner.state["repo_path"]))
    if status == publish.REFUSED:  # as an uncaught publish.Refused, so scripts see the refusal
        return 2
    return 1 if status in FAILED_STATUSES else 0


def _redacted_traceback(kind, value, tb) -> None:
    """An uncaught error's message can quote tool output, as the history does."""
    import traceback
    sys.stderr.write(transcripts.redact("".join(traceback.format_exception(kind, value, tb))))


if __name__ == "__main__":
    sys.excepthook = _redacted_traceback
    try:
        sys.exit(main())
    except SetupError as e:  # no traceback: the message says what to fix; it quotes Gradle's output
        print(transcripts.redact(f"\nstatus=setup_error\n{e}"), file=sys.stderr)
        sys.exit(2)
    except publish.Refused as e:
        print(transcripts.redact(f"\nstatus=publish_refused\n{refusal_line(e)}"), file=sys.stderr)
        sys.exit(2)
