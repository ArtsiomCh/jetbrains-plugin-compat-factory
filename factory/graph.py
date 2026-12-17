"""Wiring: nodes + edges (diagram: docs/architecture.md).

detect_target -> prepare_worktree -> bump_versions -> verify
detect_target -> hand_over (a paused draft the factory gives up) | done (nothing to do)
prepare_worktree -> hand_over (a paused draft someone pushed to, or whose base conflicts)
verify  -> review | no_changes (clean, nothing committed) | fix (problems, attempts left)
           | escalate (out of attempts) | cleanup_done (also_fix: nothing to fix, or no progress)
           | pause (CI: the coder at its usage limit) | hand_over (a resumed run ending without a PR)
           | open_pr (CI) / human_gate (local) once the review round is done or after a revise
fix     -> verify | agent_unavailable (coder at its usage limit, nothing worth a PR)
fix / verify / review -> pause | out_of_time (CI: not enough of the job's 6 hours left for the next phase)
review  -> human_gate | fix (reviewer/guard concerns) | open_pr / escalate / pause (auto_gate;
           escalate when the reviewer failed, pause when it was at its usage limit)
human_gate (interrupt) -> open_pr | fix (revise + note) | review (retry_review) | done (reject)
open_pr -> human_gate (local: the guards refused the ready PR's commit) | END
"""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from . import nodes, routes
from .repo_ops import SetupError
from .state import FactoryState

# Network-bound steps get retries; agent and build steps are retried by the fix loop instead.
# retry_on is explicit: LangGraph's default skips RuntimeError and OSError, i.e. every failed
# git/gh call (sh raises RuntimeError) and urllib error, so it would retry almost nothing.
# These nodes are idempotent (publish.execute; recording an intent replaces the file), so a retry after a
# partial success is safe.
# SetupError (a RuntimeError) is excluded: a missing login or JDK fails the same way every time.


def transient(e: Exception) -> bool:
    return isinstance(e, (RuntimeError, OSError)) and not isinstance(e, SetupError)


NET_RETRY = RetryPolicy(max_attempts=3, initial_interval=5.0, retry_on=transient)
# For the review node's git calls and sources download: the reviewer's own failures are caught and
# retried in the node (nodes.review), so they escalate instead of crashing the run.
REVIEW_RETRY = RetryPolicy(max_attempts=2, initial_interval=5.0, retry_on=transient)


def build_graph() -> StateGraph:
    g = StateGraph(FactoryState)

    g.add_node("detect_target", nodes.detect_target, retry_policy=NET_RETRY)
    g.add_node("prepare_worktree", nodes.prepare_worktree, retry_policy=NET_RETRY)
    g.add_node("bump_versions", nodes.bump_versions)
    g.add_node("verify", nodes.verify)
    g.add_node("fix", nodes.fix)
    g.add_node("review", nodes.review, retry_policy=REVIEW_RETRY)
    g.add_node("human_gate", nodes.human_gate)
    g.add_node("open_pr", nodes.open_pr, retry_policy=NET_RETRY)
    g.add_node("escalate", nodes.escalate, retry_policy=NET_RETRY)
    g.add_node("no_changes", nodes.no_changes, retry_policy=NET_RETRY)
    g.add_node("cleanup_done", nodes.cleanup_done)
    g.add_node("agent_unavailable", nodes.agent_unavailable)
    g.add_node("out_of_time", nodes.out_of_time)
    g.add_node("pause", nodes.pause, retry_policy=NET_RETRY)
    g.add_node("hand_over", nodes.hand_over, retry_policy=NET_RETRY)
    g.add_node("done", nodes.finish)

    g.add_edge(START, "detect_target")
    g.add_conditional_edges("detect_target", routes.after_detect, ["prepare_worktree", "hand_over", "done"])
    g.add_conditional_edges("prepare_worktree", routes.after_prepare, ["bump_versions", "hand_over"])
    g.add_edge("bump_versions", "verify")
    g.add_conditional_edges("verify", routes.after_verify, ["review", "no_changes", "fix", "escalate", "cleanup_done",
                                                            "pause", "hand_over", "out_of_time", "open_pr",
                                                            "human_gate"])
    g.add_conditional_edges("fix", routes.after_fix, ["verify", "agent_unavailable", "hand_over", "pause", "out_of_time"])
    g.add_conditional_edges("review", routes.after_review, ["fix", "human_gate", "open_pr", "escalate", "pause",
                                                            "hand_over", "out_of_time"])
    g.add_conditional_edges("human_gate", routes.after_gate, ["open_pr", "fix", "review", "done"])
    g.add_conditional_edges("open_pr", routes.after_open_pr, {"human_gate": "human_gate", "end": END})
    g.add_edge("escalate", END)
    g.add_edge("no_changes", END)
    g.add_edge("cleanup_done", END)
    g.add_edge("agent_unavailable", END)
    g.add_edge("out_of_time", END)
    g.add_edge("pause", END)
    g.add_edge("hand_over", END)
    g.add_edge("done", END)
    return g


# For LangSmith Deployment / `langgraph dev`: the server supplies the checkpointer.
graph = build_graph().compile()
