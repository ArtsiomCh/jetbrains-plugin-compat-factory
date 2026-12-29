"""Sequential factory runner. See docs/architecture.md for the routes."""
from __future__ import annotations

import dataclasses
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

from . import limits, nodes, publish, routes, snapshots, transcripts
from .orchestration import runtime
from .repo_ops import (SetupError, check_nested_repositories, discard_changes, head_sha, rev, sh,
                       sh_stdout, worktree_edits)
from .state import FactoryState

NETWORK = {"detect_target", "prepare_worktree", "open_pr", "escalate", "no_changes", "pause", "hand_over"}
ROUTES = {"detect_target": routes.after_detect, "prepare_worktree": routes.after_prepare,
          "bump_versions": lambda state: "verify", "verify": routes.after_verify, "fix": routes.after_fix,
          "review": routes.after_review, "human_gate": routes.after_gate, "open_pr": routes.after_open_pr}


def transient(e: Exception) -> bool:
    return isinstance(e, (RuntimeError, OSError)) and not isinstance(e, SetupError)


def retried(name: str, call, attempts: int = 3, wait: float = 5.0):
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except Exception as e:
            if attempt == attempts or not transient(e):
                raise
            print(transcripts.redact(f"[{name}] attempt {attempt} failed ({type(e).__name__}: {e}); retrying"))
            time.sleep(wait * attempt)
    raise AssertionError("unreachable")


@dataclasses.dataclass
class Runner:
    state: FactoryState
    step: str = "detect_target"
    db: sqlite3.Connection | None = None
    thread: str = ""
    revision: int = 0
    head: str = ""
    base: str = ""
    lease: str = ""
    pending: dict | None = None
    identity: list | None = None
    fixtures_checked: bool = False
    sessions: Callable | None = None
    advice: str = dataclasses.field(default="", init=False, repr=False)
    used_sessions: list = dataclasses.field(default_factory=list, init=False, repr=False)

    @classmethod
    def load(cls, db, thread, *, sessions=None):
        try:
            saved = snapshots.read(db, thread)
        except ValueError as e:
            raise SetupError(str(e)) from e
        if saved is None:
            raise SetupError(f"No run with thread {thread}")
        return cls(db=db, thread=thread, sessions=sessions, **saved)

    def save(self, **overrides):
        if self.db is not None:
            fields = dict(state=self.state, step=self.step, head=self.head, base=self.base,
                          lease=self.lease, pending=self.pending, identity=self.identity,
                          fixtures_checked=self.fixtures_checked)
            self.revision = snapshots.save(self.db, self.thread, self.revision, **(fields | overrides))

    def prepared(self):
        if wt := self.state.get("worktree"):
            self.identity = self.checkout_identity()
            self.fixtures_checked = False
            self.head = head_sha(wt)
            self.base = rev(wt, nodes._tracking(self.state, nodes._base(self.state)))
            self.state["pinned_base"] = self.base
            self.lease = rev(wt, nodes._tracking(self.state, self.state["branch"]))
        self.save()

    def check(self, *, timed_out=False, allow_edits=False):
        wt = self.state.get("worktree")
        if not wt:
            return
        if self.checkout_identity() != self.identity:
            raise SetupError(f"Checkout identity changed in {wt}. Restore the original checkout or start a new run.")
        branch = sh_stdout(["git", "branch", "--show-current"], cwd=wt).strip()
        head = head_sha(wt)
        ref = nodes._tracking(self.state, nodes._base(self.state))
        base = rev(wt, ref)
        differences = []
        if branch != self.state["branch"]:
            differences.append(f"branch expected {self.state['branch']}, found {branch or 'detached HEAD'}")
        if head != self.head:
            differences.append(f"HEAD expected {self.head}, found {head}")
        if base != self.base and not (
                base and self.base and sh(["git", "merge-base", "--is-ancestor", self.base, base], cwd=wt)[0] == 0
                and sh(["git", "merge-base", "--all", base, head], cwd=wt) == (0, self.base + "\n")):
            differences.append(f"{ref} expected {self.base} or a fast-forward with the same merge base, "
                               f"found {base or 'missing'}")
        # The disposable build's timeout path can only park a commit or end.
        # The bundle reads the branch ref, never the index or verifier leftovers.
        ending = self.state.get("out_of_time") and self.step in ("pause", "hand_over", "out_of_time", "diagnosis")
        parking = self.state.get("from_prep") and self.state.get("intent_file") and (timed_out or ending)
        if not parking and not allow_edits and worktree_edits(wt):
            differences.append("expected a clean worktree, found edits (inspect git status)")
        if differences:
            raise SetupError(f"Checkout changed in {wt}: " + "; ".join(differences)
                             + ". Restore the saved state or start a new run.")

    def checkout_identity(self):
        wt = Path(self.state["worktree"])
        if not wt.is_dir():
            raise SetupError(f"Missing worktree {wt}. Restore the original checkout or start a new run.")
        paths = sh_stdout(["git", "rev-parse", "--path-format=absolute", "--show-toplevel",
                           "--absolute-git-dir", "--git-common-dir"], cwd=wt).splitlines()
        root, git_dir, common = map(Path, paths)
        if not root.samefile(wt):
            raise SetupError(f"Unexpected checkout root in {wt}.")
        if self.state.get("from_prep") and self.state.get("repo_path"):
            repo = Path(self.state["repo_path"])
            if (wt != nodes.worktree_path(self.state, repo) or wt.is_symlink()
                    or not common.samefile(repo / ".git") or not git_dir.parent.samefile(common / "worktrees")
                    or not Path((git_dir / "gitdir").read_text(encoding="utf-8").strip()).samefile(wt / ".git")):
                raise SetupError(f"Unexpected prepared checkout in {wt}.")
        return [[str(path.resolve()), info.st_dev, info.st_ino]
                for path in (root, git_dir, common) for info in [path.stat()]]

    def disposable(self):
        return bool(self.state.get("from_prep") and self.state.get("intent_file") and self.state.get("repo_path"))

    def discard_worker_edits(self, wt):
        self.check(allow_edits=True)
        discard_changes(wt, nested=True)

    def after_verification(self, update):
        """Return whether to stop after saving a completed local verdict."""
        if not self.state.get("worktree"):
            return False
        if update.get("out_of_time"):
            self.check(timed_out=True)
            return False
        self.check(allow_edits=True)
        if update.get("verified_sha") != self.head:
            raise SetupError("Verification commit differs from the saved HEAD.")
        wt = self.state["worktree"]
        if self.state.get("verify_only") or not worktree_edits(wt):
            return False
        if not self.disposable():
            return True
        # Only this disposable checkout passed a clean precheck immediately before
        # the build. Keep the reports used for platform sources and review.
        discard_changes(wt, nested=True)
        self.check()
        update.setdefault("history", []).append("Restored the verified commit after build edits")
        return False

    def reserve(self, attempt, charged):
        self.check()
        # Only the durable copy spends the attempt now. A normal return replaces it with
        # the node's actual charge (including quota and job-time refunds).
        reserved = {**self.state, "attempts": attempt, "charged_attempts": charged + 1,
                    "keep_goal_prev": bool(self.head and self.state.get("goal_sha") == self.head),
                    "attempt_result": "unfinished", "decision": {}, "verified_sha": "", "build_ok": False,
                    "history": [*self.state.get("history", []), f"Agent attempt {attempt}: interrupted"]}
        self.save(state=reserved, step="verify")

    def intend(self, intent, update):
        self.check()
        if self.head and intent.sha and intent.sha != self.head:
            raise SetupError("Publication commit differs from the saved HEAD.")
        self.pending = {"intent": dataclasses.asdict(intent), "update": update}
        self.save()

    def call(self):
        if self.step in NETWORK - {"detect_target", "prepare_worktree"}:
            runtime.reconcile_hold(self.state, self.head)
        if self.pending:
            self.check()
            return nodes.publish_intent(self.state, publish.Intent(**self.pending["intent"]),
                                        self.pending["update"], self.lease, retry=True)
        if self.step == "fix":
            worker = {**self.state, "_reserve": self.reserve}
            if self.advice:
                worker["_advice"], self.advice = self.advice, ""
            if self.disposable() and self.fixtures_checked:
                worker["_discard"] = self.discard_worker_edits
            return nodes.fix(worker)
        if self.step == "review" and self.sessions is not None and not self.state.get("verify_only"):
            return nodes.review({**self.state, "_check_review": self.check})
        if self.step in NETWORK - {"detect_target", "prepare_worktree"}:
            return getattr(nodes, self.step)({**self.state, "_intend": self.intend, "_lease": self.lease})
        return getattr(nodes, "finish" if self.step == "done" else self.step)(self.state)

    def run(self, decision=None, *, prepare=False, log=lambda name, lines: None):
        active = self.sessions is not None and not self.state.get("verify_only")
        if active:
            self.state.setdefault("limits", limits.initial())
        if "limits" in self.state:
            try:
                limits.validate(self.state["limits"])
            except ValueError as e:
                raise SetupError(str(e)) from e
        while self.step != "end":
            name = self.step
            if self.state.get("exception") and name in ("pause", "hand_over", "escalate", "no_changes",
                                                        "agent_unavailable", "out_of_time", "cleanup_done"):
                self.step = name = "diagnosis"
            if active and "coordination" not in self.state and name != "detect_target":
                self.state["coordination"] = {"inherited_hold": self.state["limits"]["hold"]}
                runtime.reconcile_hold(self.state, self.head)
            if name == "coordinate":
                if not active:
                    raise SetupError("Resume this checkpoint with its injected orchestration adapter.")
                start = len(self.state.get("history", []))
                self.step, self.advice = runtime.Runtime(self).run()
                self.save()
                log(name, self.state.get("history", [])[start:])
                continue
            stop_for_edits = False
            if prepare and name == "bump_versions":
                return
            if name == "human_gate" and decision is None:
                return
            if name == "human_gate":
                if decision["action"] != "reject":
                    self.check()
                update = nodes.human_gate(self.state, decision)
                decision = None
            else:
                if name != "done":
                    self.check()
                # Later turns can inherit ignored Git fixtures from this same checkout's build.
                if (name in ("verify", "fix") and self.disposable() and not self.state.get("verify_only")
                        and not self.fixtures_checked):
                    check_nested_repositories(self.state["worktree"])
                    self.fixtures_checked = True
                    self.save()
                if active and name == "fix" and not self.pending:
                    # Advice is transient and may be gone on resume even after a successful panel.
                    supplied = "yes" if self.advice else "no"
                    handoff = "Advice supplied to fix: " + supplied
                    self.state.setdefault("timeline", []).append(dict(event="coordinator", phase="fix",
                                                                     route="fix", action="advice", detail=supplied))
                    self.state.setdefault("history", []).append(handoff)
                    log(name, [handoff])
                update = retried(name, self.call, 3 if name in NETWORK else 2 if name == "review" else 1)
            if name == "bump_versions" and self.state.get("worktree"):
                self.head = head_sha(self.state["worktree"])
            if name == "fix" and self.state.get("worktree"):
                if update.get("attempt_result") == "committed":
                    self.head = update["timeline"][0]["origin"]["commit"]
            if name == "verify":
                stop_for_edits = self.after_verification(update)
            if name == "review":
                self.check()
            for key, value in update.items():
                if key in ("history", "timeline"):
                    self.state.setdefault(key, []).extend(value)
                else:
                    self.state[key] = value
            self.pending = None
            self.step = ROUTES[name](self.state) if name in ROUTES else "end"
            if active and name in ("verify", "review"):
                runtime.schedule(self, name)
            if name == "verify" and self.state.get("verify_only"):
                self.state["status"] = "verify_only"
                self.step = "end"
            if name == "prepare_worktree":
                self.prepared()
            elif name != "detect_target" or self.step != "prepare_worktree":
                self.save()
            if name == "fix":
                self.check()
            log(name, update.get("history", []))
            if stop_for_edits:
                raise SetupError(f"Verification saved. Inspect git status in {self.state['worktree']}, "
                                 f"preserve your edits and restore a clean checkout at {self.head}, "
                                 f"then resume --thread {self.thread}.")
