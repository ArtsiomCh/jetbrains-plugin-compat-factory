"""--also-fix: a manual run that also removes deprecated (etc.) API usages. Real git with a local
bare remote; the verifier is a script that reports the lines of usages.txt, the agent is faked."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from factory import agents, nodes, publish, routes
from factory.agents import COMMIT_MSG_FILE, LEFTOVERS_FILE, asks_for_cleanup, build_fix_prompt, read_leftovers
from factory.repo_ops import CLEANUP_KINDS, parse_also_fix, parse_verifier_reports, remote_ref_exists, sh

ROOT = Path(__file__).resolve().parent.parent


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1]


# ---------------------------------------------------------------- the setting

def test_parse_also_fix():
    assert parse_also_fix("deprecated, internal") == ["deprecated", "internal"]
    assert parse_also_fix(" override-only  deprecated,experimental ") == ["deprecated", "experimental", "override-only"]
    assert parse_also_fix("all") == parse_also_fix("deprecated all") == CLEANUP_KINDS
    assert "compatibility" not in CLEANUP_KINDS
    assert parse_also_fix("none") == parse_also_fix("") == []
    for bad in ("compatibility", "deprecatd", "all deprecatd"):  # a blocking kind, a typo, a typo beside all
        with pytest.raises(ValueError, match="unknown kind"):
            parse_also_fix(bad)


def test_workflow_input_lists_cleanup_kinds():
    text = (ROOT / ".github" / "workflows" / "compat-factory.yml").read_text(encoding="utf-8")
    listed = re.search(r"or all:([^.]*)\.", text)[1].split()
    assert sorted(listed) == CLEANUP_KINDS


def test_cli_rejects_unknown_kind():
    r = subprocess.run([sys.executable, str(ROOT / "run.py"), "start", "--repo", ".", "--also-fix", "compatibility"],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 2 and "unknown kind(s) compatibility" in r.stderr


def test_goal_kinds_are_not_capped(tmp_path):
    d = tmp_path / "IU-263.1" / "plugins" / "p" / "1"
    d.mkdir(parents=True)
    (d / "deprecated-usages.txt").write_text("\n".join(f"use {i}" for i in range(50)))
    assert len(parse_verifier_reports(tmp_path)) == 41  # 40 lines + "... 10 more lines"
    assert len(parse_verifier_reports(tmp_path, uncapped=frozenset({"deprecated"}))) == 50


# ---------------------------------------------------------------- routing

CLEAN = {"build_ok": True, "problems": [], "also_fix": ["deprecated"], "max_fix_attempts": 3}


@pytest.mark.parametrize("goal, attempts, expected", [
    ({"goal_baseline": 0, "goal_count": 0}, 0, "cleanup_done"),             # nothing to fix
    ({"goal_baseline": 2, "goal_count": 2}, 0, "fix"),                       # first clean verify
    ({"goal_baseline": 2, "goal_count": 1, "goal_prev": 2}, 1, "fix"),       # progress: keep going
    ({"goal_baseline": 2, "goal_count": 1, "goal_prev": 1}, 2, "review"),    # stalled after progress
    ({"goal_baseline": 2, "goal_count": 0, "goal_prev": 1}, 2, "review"),    # all gone
    ({"goal_baseline": 2, "goal_count": 2, "goal_prev": 2}, 1, "cleanup_done"),  # no progress at all
    ({"goal_baseline": 2, "goal_count": 1, "goal_prev": 2}, 3, "review"),    # out of attempts
])
def test_cleanup_routing(goal, attempts, expected):
    assert routes.after_verify({**CLEAN, **goal, "attempts": attempts}) == expected


@pytest.mark.parametrize("reasons, expected", [
    ({"usage b": "runReadActionBlocking is missing on 253"}, "review"),  # every leftover explained
    ({"usage b": ""}, "fix"),                                            # an empty reason isn't one
    ({}, "fix"),
    ({"usage b": "missing on 253", "usage c": "missing on 253"}, "review"),
])
def test_cleanup_reviews_instead_of_refixing_explained_leftovers(reasons, expected):
    state = {**CLEAN, "goal_baseline": 3, "goal_count": 1, "goal_prev": 3, "attempts": 1,
             "problems": [{"kind": "deprecated", "text": "usage b"}], "leftover_reasons": reasons}
    assert routes.after_verify(state) == expected


def test_cleanup_refixes_while_one_leftover_is_unexplained():
    state = {**CLEAN, "goal_baseline": 3, "goal_count": 2, "goal_prev": 3, "attempts": 1,
             "problems": [{"kind": "deprecated", "text": "usage b"}, {"kind": "deprecated", "text": "usage c"}],
             "leftover_reasons": {"usage b": "missing on 253"}}
    assert routes.after_verify(state) == "fix"


def test_a_blank_leftover_reason_is_none(tmp_path):
    f = tmp_path / "left.json"
    f.write_text(json.dumps([{"usage": 1, "reason": "  "}]), encoding="utf-8")
    assert agents.read_leftovers(f, ["use A"]) == {"use A": ""}


def test_blocking_problems_keep_their_route():
    broken = {**CLEAN, "build_ok": False, "problems": [{"kind": "build", "text": "x"}], "attempts": 0}
    assert routes.after_verify(broken) == "fix"


def test_goal_progress_counts_clean_verifies_only():
    first = nodes.goal_progress({}, 2, "a")
    assert first == {"goal_count": 2, "goal_prev": None, "goal_baseline": 2, "goal_sha": "a", "keep_goal_prev": False}
    second = nodes.goal_progress(first, 1, "b")
    assert (second["goal_count"], second["goal_prev"], second["goal_sha"]) == (1, 2, "b")
    # A resumed run re-verifying "b" (paused before the next attempt): 1 still compares with 2.
    again = nodes.goal_progress({**second, "keep_goal_prev": True}, 1, "b")
    assert (again["goal_count"], again["goal_prev"], again["keep_goal_prev"]) == (1, 2, False)


# ---------------------------------------------------------------- detect_target

@pytest.mark.parametrize("open_heads, handled", [
    (["compat-cleanup/263.7307.200"], True),
    (["compat/263.7000.1", "compat-cleanup/263.1.1"], False),  # a compat PR doesn't hold it back
])
def test_detect_target_cleanup_ignores_daily_bookkeeping(monkeypatch, plugin_cwd, open_heads, handled):
    monkeypatch.setattr(nodes, "_repo", lambda s: Path("."))
    monkeypatch.setattr(nodes, "remote_ref_exists", lambda *a: pytest.fail("the tag must not be checked"))
    monkeypatch.setattr(nodes, "branch_prs", lambda *a: pytest.fail("closed PRs must not count"))
    monkeypatch.setattr(nodes, "open_prs", lambda cwd, repo=None: [{"headRefName": h, "url": f"u/{h}"} for h in open_heads])
    out = nodes.detect_target({"repo_path": ".", "base_branch": "main", "target_build": "263.7307.200", "target_version": "2026.3",
                               "also_fix": ["deprecated"]})
    if handled:
        assert out["status"] == "already_handled" and "still open" in out["history"][0]
    else:
        assert out["status"] == "running" and out["branch"] == "compat-cleanup/263.7307.200"


# ---------------------------------------------------------------- the flow on a real repo

# Reports every line of usages.txt as a deprecated usage, for two IDEs (the same usage twice).
VERIFY = [sys.executable, "-c", "\n".join([
    "import pathlib",
    "u = pathlib.Path('usages.txt')",
    "for ide in ('IU-253.1', 'IU-263.1'):",
    "    d = pathlib.Path('build/reports/pluginVerifier', ide, 'plugins/p/1')",
    "    d.mkdir(parents=True, exist_ok=True)",
    "    (d / 'deprecated-usages.txt').write_text(u.read_text() if u.exists() else '')",
])]


@pytest.fixture
def cleanup_run(tmp_path: Path, monkeypatch, bare_github):
    remote, checkout = tmp_path / "remote.git", tmp_path / "plugin"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(checkout))
    git(checkout, "commit", "-q", "--allow-empty", "-m", "base")
    git(checkout, "push", "-q", "origin", "main")
    git(checkout, "config", "user.name", "t")
    git(checkout, "config", "user.email", "t@t")
    monkeypatch.setenv("FACTORY_REVIEWER", "none")
    pushed = []
    monkeypatch.setattr(publish, "_push_and_pr", lambda i, lease=None: pushed.append((i.title, i.body)) or "https://x/pull/3")

    def start(usages: str, agent):
        state = {"repo_path": str(checkout), "base_branch": "main", "branch": "compat-cleanup/263.1",
                 "target_build": "263.1", "target_version": "2026.3", "auto_gate": True,
                 "also_fix": ["deprecated"], "max_fix_attempts": 3, "attempts": 0, "verify_cmd": VERIFY}
        state.update(nodes.prepare_worktree(state))
        wt = Path(state["worktree"])
        (wt / "usages.txt").write_text(usages)
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "bump")  # commits ahead of base must not count as progress
        monkeypatch.setattr(nodes, "run_coding_agent", agent)
        nxt, calls, log = "verify", [], []

        def step(state, node):  # history is append-only in the graph
            update = getattr(nodes, node)(state)
            log.extend(update.get("history", []))
            return {**state, **update}

        while nxt in ("verify", "fix", "review"):
            calls.append(nxt)
            state = step(state, nxt)
            nxt = {"verify": routes.after_verify, "fix": routes.after_fix, "review": routes.after_review}[nxt](state)
        state = {**step(state, nxt), "history": log}
        return state, calls, pushed, remote

    return start


def msg_file_in(prompt: str) -> str:
    return re.search(re.escape(COMMIT_MSG_FILE) + r"-[0-9a-f]+", prompt).group(0)


def agent_removing(*per_attempt: list[str], leftovers=None):
    """Attempt i removes the usages in per_attempt[i]; later attempts change nothing. Each writes a
    commit message, also when it changed nothing."""
    removals = iter(per_attempt)

    def run(worktree, prompt, read_dirs=(), target_ide=None, wrap_up="", wrap_up_writes=(), spec=None, timeout=None, attempt=1):
        assert "Must address" in prompt
        remove = next(removals, [])
        u = Path(worktree, "usages.txt")
        if remove:
            u.write_text("".join(ln for ln in u.read_text().splitlines(keepends=True) if ln.strip() not in remove))
        Path(worktree, msg_file_in(prompt)).write_text(f"Remove {', '.join(remove) or 'nothing'}\n\nDeprecated in 2026.3.\n")
        if leftovers is not None:
            Path(worktree, LEFTOVERS_FILE).write_text(json.dumps(leftovers), encoding="utf-8")
        return agents.AgentRun(0, "done")
    return run


def test_an_explained_leftover_goes_to_review_without_another_attempt(cleanup_run):
    leftovers = [{"usage": 2, "reason": "No replacement in 253."}]  # 2 = use B, the one it keeps
    state, calls, pushed, _ = cleanup_run("use A\nuse B\n", agent_removing(["use A"], leftovers=leftovers))
    assert calls == ["verify", "fix", "verify", "review"]
    assert state["status"] == "pr_opened" and "- `use B`: No replacement in 253." in pushed[0][1]


def test_partial_progress_opens_a_pr_and_stops_when_stalled(cleanup_run):
    leftovers = [{"usage": 1, "reason": "No replacement in 253."}]
    state, calls, pushed, _ = cleanup_run("use A\nuse B\n", agent_removing(["use A"], leftovers=leftovers))
    assert calls == ["verify", "fix", "verify", "fix", "verify", "review"]  # attempt 2 removed nothing
    assert state["status"] == "pr_opened"
    assert Path(state["worktree"]).name == "plugin-cleanup-263.1"  # compat runs keep plugin-263.1
    title, body = pushed[0]
    assert title == "Remove deprecated API usages (verified on 2026.3)"
    assert "**Usages removed:** 1 of 2" in body and "- `use B`: No replacement in 253." in body
    wt = Path(state["worktree"])
    assert LEFTOVERS_FILE not in git(wt, "log", "--name-only", "--format=")
    assert COMMIT_MSG_FILE not in git(wt, "log", "--name-only", "--format=")
    assert git(wt, "log", "-1", "--format=%B", "HEAD").strip() == \
        "Remove use A\n\nDeprecated in 2026.3.\n\nFactory-Attempt: 1\nFactory-Trigger: cleanup"
    assert "Agent attempt 1: exit 0, committed: Remove use A (+0/-1)" in state["history"]
    assert "Agent attempt 2: exit 0, no changes" in state["history"]
    # The reviewer is shown the notices from before any fix, not what is left.
    assert sorted({p["text"] for p in state["start_problems"]}) == ["use A", "use B"]


def test_no_progress_ends_without_pr_or_tag(cleanup_run):
    state, calls, pushed, remote = cleanup_run("use A\n", agent_removing())  # writes only a message
    assert calls == ["verify", "fix", "verify"] and state["status"] == "goal_not_met"
    assert not pushed and not git(remote, "tag")
    wt = Path(state["worktree"])  # a message with no changes: no commit, and the file is gone
    assert git(wt, "log", "-1", "--format=%s").strip() == "bump"
    assert not list(wt.glob(COMMIT_MSG_FILE + "*"))


def test_nothing_to_fix_skips_the_agent(cleanup_run):
    state, calls, pushed, remote = cleanup_run("", lambda wt, p, read_dirs=(), target_ide=None, wrap_up="", wrap_up_writes=(): pytest.fail("agent must not run"))
    assert calls == ["verify"] and state["status"] == "nothing_to_fix"
    assert not pushed and not git(remote, "tag")


# ---------------------------------------------------------------- agent files and prompts

def test_read_leftovers(tmp_path):
    f = tmp_path / LEFTOVERS_FILE
    f.write_text(json.dumps([{"usage": 2, "reason": "r"}, {"usage": 9}, {"usage": "x"}, "junk"]))
    assert read_leftovers(f, ["a", "b"]) == {"b": "r"} and not f.exists()
    f.write_text("{not json")
    assert read_leftovers(f, ["a"]) == {} and not f.exists()


def test_fix_prompt_numbers_goal_usages_once():
    problems = [{"kind": "deprecated", "text": "use B", "source": "IU-263"},
                {"kind": "deprecated", "text": "use A", "source": "IU-253"},
                {"kind": "deprecated", "text": "use A", "source": "IU-263"},
                {"kind": "internal", "text": "internal X", "source": "IU-263"}]
    prompt = build_fix_prompt({"problems": problems, "also_fix": ["deprecated"]})
    assert "1. use A\n2. use B" in prompt and prompt.count("use A") == 1
    assert "internal X" not in prompt  # out of scope: only the also_fix kinds and blocking problems


def _old_usage_state(tmp_path, ides=("IU-233.1", "IU-263.1")):
    for ide in ides:
        (tmp_path / "build" / "reports" / "pluginVerifier" / ide).mkdir(parents=True)
    src = lambda ide: f"{ide}/plugins/p/1/deprecated-usages.txt"
    problems = [{"kind": "deprecated", "text": "old key", "source": src(ides[0])},
                {"kind": "deprecated", "text": "old key", "source": src(ides[-1])},
                {"kind": "deprecated", "text": "new read", "source": src(ides[-1])},
                {"kind": "experimental", "text": "untouched", "source": src(ides[0])}]
    return {"worktree": str(tmp_path), "target_build": "263.1", "also_fix": ["deprecated"],
            "problems": problems, "start_problems": problems}


def test_usages_also_reported_on_the_oldest_ide_are_marked(tmp_path):
    state = _old_usage_state(tmp_path)
    only_old = {"kind": "deprecated", "text": "gone on 263", "source": "IU-233.1\\plugins\\p\\1\\d.txt"}
    windows = {"kind": "deprecated", "text": "new read", "source": "IU-233.1\\plugins\\p\\1\\d.txt"}
    assert agents.oldest_ide_usages(state, state["problems"]) == ("IU-233.1", {"old key"})
    assert agents.oldest_ide_usages(state, [*state["problems"], only_old, windows]) == (
        "IU-233.1", {"old key", "new read"})  # either separator; on the newest IDE too
    prompt = build_fix_prompt(state)
    assert "1. new read\n2. old key (old)" in prompt and "reported on IU-233.1, the oldest" in prompt
    assert "[deprecated] old key (reported on IU-233.1, the oldest verified IDE, too)" in agents._notices(state)
    assert "[deprecated] new read\n" in agents._notices(state) + "\n"


@pytest.mark.parametrize("ides, worktree", [(("IU-263.0", "IU-263.1"), True), (("IU-233.1", "IU-263.1"), False)])
def test_no_old_mark_without_an_older_branch_or_reports(tmp_path, ides, worktree):
    state = _old_usage_state(tmp_path, ides)
    if not worktree:
        del state["worktree"]
    assert agents.oldest_ide_usages(state, state["problems"]) == ("", set())
    assert "(old)" not in build_fix_prompt(state) and "oldest verified IDE" not in build_fix_prompt(state)


def test_cleanup_retry_may_revert_a_replacement():
    concerns = {"review": {"concerns": [{"n": 1, "reviewer": "codex:x", "kind": "correctness",
                                         "text": "A.kt:3 reruns the processor"}]}}
    usages = [{"kind": "deprecated", "text": "use A", "source": "s"}]
    revert = "revert that call site and leave the usage"
    assert revert in build_fix_prompt({"problems": usages, "also_fix": ["deprecated"], **concerns})
    assert revert not in build_fix_prompt({"problems": [], **concerns})
    # Every usage replaced: the list still numbers them, so a reverted one can get a reason.
    state = {"problems": [], "start_problems": usages, "also_fix": ["deprecated"], **concerns}
    prompt = build_fix_prompt(state)
    assert revert in prompt and "1. use A (replaced)" in prompt and "Usages marked (replaced)" in prompt


def test_replaced_usages_follow_those_left_and_match_cut_texts():
    long = "Deprecated method " + "x" * 400
    start = [{"kind": "deprecated", "text": t, "source": "s"} for t in ("use A", "use C", long[:300])]
    state = {"also_fix": ["deprecated"], "start_problems": start,
             "problems": [{"kind": "deprecated", "text": t, "source": "s"} for t in ("use B", long)]}
    assert agents.goal_usages(state) == [long, "use B", "use A", "use C"]  # the cut one is still reported


def test_a_reason_given_for_a_cut_text_counts_for_the_full_one():
    from factory.repo_ops import reason_for
    long = "Deprecated method " + "x" * 400
    assert reason_for({long[:300]: "kept"}, long) == "kept"
    assert reason_for({"Deprecated": "short key"}, long) is None  # only a pause block's cut
    assert reason_for({long: ""}, long) == ""
    state = {"also_fix": ["deprecated"], "leftover_reasons": {long[:300]: "kept"},
             "problems": [{"kind": "deprecated", "text": long, "source": "s"}]}
    assert f"`{long}`: kept" in agents._leftovers(state)
    assert routes._after_clean_cleanup_verify({**state, "goal_baseline": 2, "goal_count": 1}) == "review"


@pytest.mark.parametrize("extra, asks", [
    ({}, True),
    ({"problems_extra": [{"kind": "compatibility", "text": "gone API", "source": "s"}]}, False),
    ({"also_fix": []}, False),
])
def test_cleanup_is_asked_only_on_a_clean_build(extra, asks):
    state = {"also_fix": ["deprecated"], "problems": [{"kind": "deprecated", "text": "use A", "source": "s"}]}
    state["problems"] += extra.pop("problems_extra", [])
    state.update(extra)
    assert asks_for_cleanup(state) is asks
    assert ("Must address" in build_fix_prompt(state)) is asks


def test_escalation_body_after_a_broken_build_reports_the_last_clean_count():
    state = {"also_fix": ["deprecated"], "goal_baseline": 5, "goal_count": 3, "build_ok": False,
             "problems": [{"kind": "build", "text": "compile error", "source": "gradle"}]}
    body = nodes._pr_body(state, "header")
    assert "unknown for the final commit" in body and "2 of 5 (deprecated) at the last clean verify" in body
    assert "5 of 5" not in body
    never_clean = {k: v for k, v in state.items() if k != "goal_baseline"}
    assert "Usages removed" not in nodes._pr_body(never_clean, "h")


def test_push_refuses_a_cleanup_pr_opened_meanwhile(monkeypatch):
    state = {"worktree": ".", "branch": "compat-cleanup/263.1", "also_fix": ["deprecated"]}
    monkeypatch.setattr(nodes, "head_sha", lambda wt: "ours")
    intent = nodes._new_pr(state, "t", "b", draft=False, done="")
    monkeypatch.setattr(publish, "sh", lambda *a, **k: pytest.fail("must not push"))
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd: [
        {"headRefName": "compat-cleanup/263.1", "headRefOid": "theirs", "url": "u/5"}])
    with pytest.raises(RuntimeError, match="u/5 from compat-cleanup/263.1 was opened while this run worked"):
        publish._push_and_pr(intent)
    # A PR at our own HEAD is this write's earlier attempt: reused on retry.
    monkeypatch.setattr(publish, "sh", lambda *a, **k: (0, ""))
    monkeypatch.setattr(publish, "head_prs", lambda branch, cwd: [
        {"headRefName": "compat-cleanup/263.1", "headRefOid": "ours", "url": "u/5"}])
    assert publish._push_and_pr(intent) == "u/5"


def test_start_refuses_a_used_thread(tmp_path):
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.graph import END, START, StateGraph
    sys.path.insert(0, str(ROOT))
    from run import thread_exists

    g = StateGraph(dict)
    g.add_node("n", lambda s: {})
    g.add_edge(START, "n")
    g.add_edge("n", END)
    with SqliteSaver.from_conn_string(str(tmp_path / "f.sqlite")) as saver:
        used, new = ({"configurable": {"thread_id": t}} for t in ("used", "new"))
        g.compile(checkpointer=saver).invoke({"x": 1}, used)
        assert thread_exists(saver, used) and not thread_exists(saver, new)
