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
import shlex
import sys
import time
import uuid
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from factory import publish
from factory.agents import parse_spec
from factory.graph import build_graph, transient
from factory.nodes import detect_target
from factory.repo_ops import CLEANUP_KINDS, SetupError, has_blocking, parse_also_fix
from factory.routes import DEFAULT_MAX_FIX_ATTEMPTS

FAILED_STATUSES = {"goal_not_met", "verify_problems", "agent_unavailable", "out_of_time"}
GATE_ACTIONS = ["approve", "revise", "reject", "retry_review"]


def also_fix_arg(spec: str) -> list[str]:
    try:
        return parse_also_fix(spec)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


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


def retried(name: str, call, attempts: int = 3, wait: float = 5.0) -> dict:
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


def publish_recorded(path: str, attempts: int = 3, wait: float = 5.0) -> str:
    """Does the GitHub write `start --intent` recorded. Writes status and pr_url to $GITHUB_OUTPUT, as
    drive does for a run that published itself."""
    intent = publish.load(path)
    update = retried("publish", lambda: publish.execute(intent), attempts, wait)
    for line in update["history"]:
        print(f"[publish] {line}")
    print(f"\nstatus={update['status']} pr={update.get('pr_url', '-')}")
    step_output({"status": update["status"], "pr_url": update.get("pr_url", "")})
    return update["status"]


def step_output(outputs: dict[str, str]) -> None:
    """Appends to $GITHUB_OUTPUT when set. Values must be single-line."""
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.writelines(f"{k}={v}\n" for k, v in outputs.items())


def add_target_args(p: argparse.ArgumentParser) -> None:
    """What decides the target: shared by start and detect, so both decide the same way."""
    p.add_argument("--repo", required=True)
    p.add_argument("--base", default="main")
    p.add_argument("--product", default="IIU")
    p.add_argument("--channel", default="release", choices=["release", "eap"])
    p.add_argument("--target-build")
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

    pb = sub.add_parser("publish")
    pb.add_argument("--intent", required=True, metavar="FILE", help="what `start --intent` recorded")

    r = sub.add_parser("resume")
    r.add_argument("--thread", required=True)
    r.add_argument("--action", required=True, choices=GATE_ACTIONS)
    r.add_argument("--note", default="")

    add_target_args(sub.add_parser("detect"))

    args = ap.parse_args()
    # Used only once a window reaches the threshold or a re-review comes, hours into a run: a typo
    # would then crash it.
    for var in ("FACTORY_AGENT_FALLBACK", "FACTORY_REVIEWER_FALLBACK", "FACTORY_REREVIEWER"):
        try:
            parse_spec(os.environ.get(var) or "claude")
        except ValueError as e:
            ap.error(f"{var}: {e}")
    if args.cmd == "start" and (args.paused or args.paused_pr):
        # A paused PR is continued without a gate: merging it is the maintainer's.
        if not args.auto_gate or args.verify_only:
            ap.error("--paused and --paused-pr need --auto-gate and no --verify-only")
        if bool(args.paused_pr) != bool(args.paused_head):
            ap.error("--paused-pr and --paused-head go together")
    if args.cmd == "start" and args.intent and not args.auto_gate:
        ap.error("--intent needs --auto-gate")  # an interactive run publishes at its gate's answer
    if args.cmd == "detect":
        detect(target_input(args))
        return 0
    if args.cmd == "publish":
        publish_recorded(args.intent)
        return 0
    with SqliteSaver.from_conn_string(args.db) as saver:
        verify_only = args.cmd == "start" and args.verify_only
        graph = build_graph().compile(checkpointer=saver,
                                      interrupt_after=["verify"] if verify_only else None)

        if args.cmd == "start":
            inp = {**target_input(args), "max_fix_attempts": args.max_fix_attempts,
                   "auto_gate": args.auto_gate, "history": []}
            if args.platform_version:
                inp["platform_version"] = args.platform_version
            if args.verify_cmd:
                inp["verify_cmd"] = shlex.split(args.verify_cmd, posix=os.name != "nt")
            if args.paused_pr:
                inp.update(resume_pr=args.paused_pr, resume_head=args.paused_head)
            config = {"configurable": {"thread_id": args.thread or f"compat-{uuid.uuid4().hex[:8]}"}}
            if thread_exists(saver, config):
                ap.error(f"thread {args.thread} already has a run; use `resume`, or start without --thread")
            if args.intent:
                # An earlier run's write must not be published for this one, which may end without any.
                # After the thread check: a refused start keeps a write still waiting for `publish`.
                Path(args.intent).unlink(missing_ok=True)
                inp["intent_file"] = str(Path(args.intent).resolve())
            status = drive(graph, inp, config, interactive=not (args.no_wait or args.auto_gate))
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
