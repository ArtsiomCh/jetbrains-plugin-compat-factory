"""Wiring: nodes + edges (see README for the diagram).

detect_target -> prepare_worktree -> bump_versions -> verify
verify  -> review | no_changes (clean, nothing committed) | fix (problems, attempts left)
           | escalate (out of attempts) | cleanup_done (also_fix: nothing to fix, or no progress)
fix     -> verify | agent_unavailable (coder at its usage limit, nothing worth a PR)
review  -> human_gate | fix (reviewer/guard concerns) | open_pr / escalate (auto_gate; escalate also
           when the reviewer failed)
human_gate (interrupt) -> open_pr | fix (revise + note) | review (retry_review) | done (reject)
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
# These nodes are idempotent (see _push_and_pr), so a retry after a partial success is safe.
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
    g.add_node("done", nodes.finish)

    g.add_edge(START, "detect_target")
    g.add_conditional_edges("detect_target", routes.after_detect, ["prepare_worktree", "done"])
    g.add_edge("prepare_worktree", "bump_versions")
    g.add_edge("bump_versions", "verify")
    g.add_conditional_edges("verify", routes.after_verify,
                            ["review", "no_changes", "fix", "escalate", "cleanup_done"])
    g.add_conditional_edges("fix", routes.after_fix, ["verify", "agent_unavailable"])
    g.add_conditional_edges("review", routes.after_review, ["fix", "human_gate", "open_pr", "escalate"])
    g.add_conditional_edges("human_gate", routes.after_gate, ["open_pr", "fix", "review", "done"])
    g.add_edge("open_pr", END)
    g.add_edge("escalate", END)
    g.add_edge("no_changes", END)
    g.add_edge("cleanup_done", END)
    g.add_edge("agent_unavailable", END)
    g.add_edge("done", END)
    return g


# For LangSmith Deployment / `langgraph dev`: the server supplies the checkpointer.
graph = build_graph().compile()
