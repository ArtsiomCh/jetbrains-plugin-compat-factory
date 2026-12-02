#!/usr/bin/env python3
"""Run the factory locally with a SQLite checkpointer, so a paused run can be resumed later.

  python run.py start  --repo ../my-plugin --base main   # detect latest IDE, run, ask at the gate
  python run.py start  --repo ../my-plugin --base main --target-build 253.28294.334 --target-version 2025.3
  python run.py start  --repo . --auto-gate   # CI: no prompt; merging the PR is the gate
  python run.py start  --repo ../my-plugin --base main --no-wait   # pause at the gate and exit
  python run.py start  --repo ../my-plugin --base main --also-fix deprecated   # manual cleanup run
  python run.py resume --thread <id> --action approve|revise|reject|retry_review [--note "..."]
  python run.py start  --repo . --auto-gate --paused due   # CI: continue a paused draft when nothing is new
  python run.py detect --repo . --base main   # CI: is there a build to check? Prints work=true|false
  python run.py start  --repo . --auto-gate --intent w.json   # CI: record the GitHub write instead of doing it ...
  python run.py publish --intent w.json                         # ... and do it in a later step
  python run.py prepare --repo . --paused due --out prep/   # detect, fetch, worktree: the part that needs GitHub ...
  python run.py start --from-prep prep/ --repo work/plugin --auto-gate --intent w.json   # ... the rest, offline

Exit codes: 0 done (including a PR, a draft escalation, a pause, a hand-over or a recorded write), 1 goal_not_met (--also-fix removed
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
import time
import uuid
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from factory import prep, publish
from factory.agents import parse_spec
from factory.graph import build_graph, transient
from factory.nodes import detect_target, worktree_path
from factory.repo_ops import CLEANUP_KINDS, SetupError, default_branch, has_blocking, parse_also_fix, sh
from factory.routes import DEFAULT_MAX_FIX_ATTEMPTS

FAILED_STATUSES = {"goal_not_met", "verify_problems", "agent_unavailable", "out_of_time"}
GATE_ACTIONS = ["approve", "revise", "reject", "retry_review"]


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


def thread_exists(saver, config) -> bool:
    """A start on a used thread would merge into its old values: input fields left out (also_fix,
    the goal counts) keep their previous values, so a plain start could run as a cleanup."""
    return saver.get_tuple(config) is not None


def drive(graph, inp, config, interactive: bool) -> str | None:
    """Returns the final status, the verify-only verdict, or None while paused at the gate."""
    thread = config["configurable"]["thread_id"]
    while True:
        paused = None
        for chunk in graph.stream(inp, config, stream_mode="updates"):
            for node, update in chunk.items():
                if node == "__interrupt__":
                    if update:  # empty for a static breakpoint (--verify-only), handled below
                        paused = update[0].value
                    continue
                for line in (update or {}).get("history", []):
                    print(f"[{node}] {line}")
        if paused is None:
            snap = graph.get_state(config)
            final = snap.values
            if snap.next:  # stopped at the --verify-only breakpoint
                print("\n=== Verify only: stopped before", ", ".join(snap.next), "===")
                for p in final.get("problems", []):
                    print(f"\n[{p['kind']}] {p['source']}\n{p['text']}")
                ok = final.get("build_ok") and not has_blocking(final.get("problems", []))  # as routes.after_verify
                status = "verified" if ok else "verify_problems"
                print(f"\nstatus={status} build_ok={final.get('build_ok')} thread={thread}")
                return status
            print(f"\nstatus={final.get('status')} pr={final.get('pr_url', '-')} thread={thread}")
            # For the workflow's "Notify the maintainer" step.
            step_output({"status": final.get("status", ""), "pr_url": final.get("pr_url", "")})
            return final.get("status")

        print("\n=== Waiting for you ===\n" + json.dumps(paused, indent=2, default=str))
        if not interactive:
            print(f"\nResume later: python run.py resume --thread {thread} --action approve")
            return None
        action = input(f"{' / '.join(GATE_ACTIONS)} > ").strip() or "reject"
        note = input("note for the agent > ").strip() if action == "revise" else ""
        inp = Command(resume={"action": action, "note": note})


def retried(name: str, call, attempts: int = 3, wait: float = 5.0):
    """The graph's NET_RETRY, for a node's work called outside the graph."""
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except Exception as e:
            if attempt == attempts or not transient(e):
                raise
            print(f"[{name}] attempt {attempt} failed ({type(e).__name__}: {e}); retrying")
            time.sleep(wait * attempt)
    raise AssertionError("unreachable")


def detect(inp: dict, attempts: int = 3, wait: float = 5.0) -> bool:
    """The graph's first node alone, without Gradle, agents or a checkpoint: CI runs it before the
    slow setup (freeing disk, installing claude), which most scheduled runs don't need. Appends
    work and the build it found to $GITHUB_OUTPUT when set, so `start` checks that same build even
    if a newer one ships during the setup."""
    update = retried("detect_target", lambda: detect_target(inp), attempts, wait)
    for line in update.get("history", []):
        print(f"[detect_target] {line}")
    work = update.get("status") == "running"
    resume = update.get("resume") or {}
    outputs = {"work": str(work).lower(), "target_build": update.get("target_build", ""),
               "target_version": update.get("target_version", ""),
               # The paused PR to continue (or hand over), pinned with the head seen here.
               "paused_pr": str(resume.get("number", "")), "paused_head": resume.get("head", "")}
    print(" ".join(f"{k}={v}" for k, v in outputs.items()))
    step_output(outputs)
    return work


def publish_recorded(path: str, checked: tuple[Path, Path, Path] | None = None, attempts: int = 3,
                     wait: float = 5.0) -> str:
    """Does the GitHub write `start --intent` recorded. Writes status and pr_url to $GITHUB_OUTPUT, as
    drive does for a run that published itself. checked (prep dir, the run's bundle, a new repo dir):
    the write of a run continued from `prepare`, rebuilt from prepare's record (publish.checked)."""
    lease = None
    if checked:
        prep_dir, bundle, repo = checked
        record = prep.read(prep_dir)
        try:
            intent = publish.load(path)
        except (OSError, ValueError) as e:
            raise publish.Refused(f"the recorded write is unusable: {e}") from e
        prep.materialize(record, prep_dir, repo.resolve(), None)
        if name := prep.github_repo(record["origin"]):
            os.environ["GH_REPO"] = name  # gh's repository, whatever the checkout's remotes say
        intent, lease = publish.checked(intent, record, repo.resolve(), bundle if bundle.exists() else None)
    else:
        intent = publish.load(path)
    update = retried("publish", lambda: publish.execute(intent, lease), attempts, wait)
    for line in update["history"]:
        print(f"[publish] {line}")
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
    graph = build_graph().compile(checkpointer=MemorySaver(), interrupt_before=["bump_versions"])
    config = {"configurable": {"thread_id": "prepare"}}
    for chunk in graph.stream(inp, config, stream_mode="updates"):
        for node, update in chunk.items():
            if node != "__interrupt__":
                for line in (update or {}).get("history", []):
                    print(f"[{node}] {line}")
    snap = graph.get_state(config)
    values, work = snap.values, tuple(snap.next) == ("bump_versions",)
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


def seed(graph, config, record: dict, prep_dir: Path, repo: Path, options: dict) -> None:
    """A new thread that starts where `prepare` stopped: as if prepare_worktree had just run here, so the
    graph's own route takes it on to bump_versions. No checkpoint is copied: it holds the other
    runner's paths."""
    state = record["state"]
    wt = worktree_path(state, repo)
    prep.materialize(record, prep_dir, repo, wt)
    graph.update_state(config, {**state, **options, "repo_path": str(repo), "worktree": str(wt),
                                "history": [*state.get("history", []), f"Continued from the prepared run in {wt}"]},
                       as_node="prepare_worktree")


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
        sh(["git", "bundle", "create", str(result_bundle(intent).resolve()), f"refs/heads/{written.branch}"],
           cwd=repo, check=True, timeout=1800)


def step_output(outputs: dict[str, str]) -> None:
    """Appends to $GITHUB_OUTPUT when set. Values must be single-line."""
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.writelines(f"{k}={v}\n" for k, v in outputs.items())


def add_target_args(p: argparse.ArgumentParser, base: str | None = "main") -> None:
    """What decides the target: shared by start, detect and prepare, so all decide the same way."""
    p.add_argument("--repo", required=True)
    p.add_argument("--base", default=base)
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


def target_input(args) -> dict:
    inp = {"repo_path": args.repo, "base_branch": args.base, "product_code": args.product,
           "channel": args.channel}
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
    s.add_argument("--max-fix-attempts", type=int, default=DEFAULT_MAX_FIX_ATTEMPTS)
    s.add_argument("--auto-gate", action="store_true")
    s.add_argument("--verify-cmd",
                   help="replaces `gradlew --no-daemon --console=plain buildPlugin test verifyPlugin`; "
                        "runs in the worktree, and a relative program path is resolved there")
    s.add_argument("--verify-only", action="store_true",
                   help="stop after verify and print the problems: no agent, no review, no push or PR")
    s.add_argument("--no-wait", action="store_true")
    s.add_argument("--thread")
    s.add_argument("--paused-pr", type=int, help="CI: the paused PR `detect` chose (its paused_pr output)")
    s.add_argument("--paused-head", help="CI: the head `detect` saw on it (its paused_head output)")
    s.add_argument("--intent", metavar="FILE",
                   help="CI: record the run's GitHub write (PR, pause, hand-over, tag) here for `publish` "
                        "instead of doing it; the run ends with status publish_pending")
    s.add_argument("--from-prep", metavar="DIR",
                   help="continue what `prepare` left in DIR, in a new repository at --repo; the target "
                        "comes from DIR. Needs --auto-gate and --intent: nothing here reaches GitHub")

    p = sub.add_parser("prepare")
    add_target_args(p, base=None)
    p.add_argument("--paused-pr", type=int, help="the paused PR `detect` chose (its paused_pr output)")
    p.add_argument("--paused-head", help="the head `detect` saw on it (its paused_head output)")
    p.add_argument("--verify-only", action="store_true", help="the continuing run stops after verify")
    p.add_argument("--out", required=True, metavar="DIR", help="where the record and the bundle go")

    pb = sub.add_parser("publish")
    pb.add_argument("--intent", required=True, metavar="FILE", help="what `start --intent` recorded")
    pb.add_argument("--prep", metavar="DIR", help="a run continued from `prepare`: its record, which decides "
                                                  "what may be published (with --bundle and --repo)")
    pb.add_argument("--bundle", metavar="FILE", help="the bundle `start --from-prep` wrote next to the intent")
    pb.add_argument("--repo", metavar="DIR", help="a new directory to rebuild the repository in")

    r = sub.add_parser("resume")
    r.add_argument("--thread", required=True)
    r.add_argument("--action", required=True, choices=GATE_ACTIONS)
    r.add_argument("--note", default="")

    add_target_args(sub.add_parser("detect"))

    args = ap.parse_args()
    # Used only near a limit or when the coder asks for a deeper review, hours into a run: a typo
    # would then crash it.
    for var in ("FACTORY_AGENT_FALLBACK", "FACTORY_REVIEWER_FALLBACK", "FACTORY_REVIEWER_DEEP"):
        try:
            parse_spec(os.environ.get(var) or "claude")
        except ValueError as e:
            ap.error(f"{var}: {e}")
    if args.cmd in ("start", "prepare") and (args.paused or args.paused_pr):
        # A paused PR is continued without a gate: merging it is the maintainer's.
        if (args.cmd == "start" and not args.auto_gate) or args.verify_only:
            ap.error("--paused and --paused-pr need --auto-gate and no --verify-only")
        if bool(args.paused_pr) != bool(args.paused_head):
            ap.error("--paused-pr and --paused-head go together")
    if args.cmd == "start" and args.intent and not args.auto_gate:
        ap.error("--intent needs --auto-gate")  # an interactive run publishes at its gate's answer
    record = None
    if args.cmd == "start" and args.from_prep:
        if not (args.auto_gate and args.intent):
            ap.error("--from-prep needs --auto-gate and --intent: the continuing run has no GitHub access")
        if (args.target_build or args.target_version or args.also_fix or args.paused or args.paused_pr
                or args.verify_only or (args.base, args.product, args.channel) != ("main", "IIU", "release")):
            ap.error("with --from-prep, the base, the target, the paused PR and --verify-only come from the "
                     "prepared run")
        record = prep.read(Path(args.from_prep))
    if args.cmd == "detect":
        detect(target_input(args))
        return 0
    if args.cmd == "prepare":
        # detect_target's run_id travels in the record: the continuing run's write is this run's.
        inp = {**target_input(args),
               "base_branch": args.base or retried("default_branch", lambda: default_branch(args.repo))}
        if args.paused_pr:
            inp.update(resume_pr=args.paused_pr, resume_head=args.paused_head)
        prepare_run(inp, Path(args.out), args.verify_only)
        return 0
    if args.cmd == "publish":
        given = [args.prep, args.bundle, args.repo]
        if any(given) and not all(given):
            ap.error("--prep, --bundle and --repo go together")
        publish_recorded(args.intent, tuple(map(Path, given)) if all(given) else None)
        return 0
    with SqliteSaver.from_conn_string(args.db) as saver:
        verify_only = args.cmd == "start" and (args.verify_only or bool(record and record["verify_only"]))
        graph = build_graph().compile(checkpointer=saver,
                                      interrupt_after=["verify"] if verify_only else None)

        if args.cmd == "start":
            options = {"max_fix_attempts": args.max_fix_attempts, "auto_gate": args.auto_gate}
            if args.platform_version:
                options["platform_version"] = args.platform_version
            if args.verify_cmd:
                options["verify_cmd"] = shlex.split(args.verify_cmd, posix=os.name != "nt")
            config = {"configurable": {"thread_id": args.thread or f"compat-{uuid.uuid4().hex[:8]}"}}
            if thread_exists(saver, config):
                ap.error(f"thread {args.thread} already has a run; use `resume`, or start without --thread")
            if args.intent:
                # An earlier run's write must not be published for this one, which may end without any.
                # After the thread check: a refused start keeps a write still waiting for `publish`.
                Path(args.intent).unlink(missing_ok=True)
                if record:
                    result_bundle(args.intent).unlink(missing_ok=True)
                options["intent_file"] = str(Path(args.intent).resolve())
            if record:
                seed(graph, config, record, Path(args.from_prep), Path(args.repo).resolve(), options)
                inp = None
            else:
                inp = {**target_input(args), **options, "history": []}
                if args.paused_pr:
                    inp.update(resume_pr=args.paused_pr, resume_head=args.paused_head)
            status = drive(graph, inp, config, interactive=not (args.no_wait or args.auto_gate))
            if record and status == publish.PENDING:
                bundle_result(Path(args.intent), Path(args.repo).resolve())
        else:
            config = {"configurable": {"thread_id": args.thread}}
            status = drive(graph, Command(resume={"action": args.action, "note": args.note}), config,
                           interactive=True)
    return 1 if status in FAILED_STATUSES else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SetupError as e:  # no traceback: the message says what to fix
        print(f"\nstatus=setup_error\n{e}", file=sys.stderr)
        sys.exit(2)
    except publish.Refused as e:
        print(f"\nstatus=publish_refused\n{refusal_line(e)}", file=sys.stderr)
        sys.exit(2)
