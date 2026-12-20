"""Evaluation of the factory's PRs after they were merged or closed (docs/design.md, "Evaluating closed PRs"),
in the three jobs of .github/workflows/compat-evaluate.yml, each with one kind of access:

    python -I -m factory.pr_eval gather <out dir>              # PLUGIN_REPO; GH_TOKEN (read), HUB_TOKEN, APP_SLUG
    python -I -m factory.pr_eval evaluate <gathered.json> <factory tree> <out dir>          # AI login, no GitHub
    python -I -m factory.pr_eval comment <gathered.json> <evaluate's dir> <factory tree> <plugin checkout>
                                                               # PLUGIN_REPO; GH_TOKEN (write), no AI login

gather's record is trusted: it alone names the PRs. evaluate's output is untrusted (a model read text anyone
could write on the PR), so comment takes only explanations from it and checks them as publish does.
"""
from __future__ import annotations

import html
import json
import os
import re
import stat
import sys
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import get_args
from urllib.parse import parse_qs

from . import publish, quota, selfeval, transcripts
from .agents import _prompt
from .hub import REPO, REPORT_FORM
from .repo_ops import run, tail

LABEL = "compat-factory-evaluated"
LABEL_TEXT = "The factory has evaluated how this PR ended"
GATHERED = "gathered.json"
EVALUATED = "pr-evaluations.json"
WINDOW = timedelta(days=14)
MAX_PRS = 3
# GitHub lists at most 250 of a PR's commits; a longer list can't be compared.
MAX_LISTED_COMMITS = 250
MAX_COMMITS, MAX_COMMIT_TEXT = 20, 2000
MAX_COMMENTS, MAX_COMMENT_TEXT = 30, 1000
MAX_HUMAN_TEXT = 16_000
MAX_EVALUATED_BYTES = 128_000
HUB_WORKFLOW = ".github/workflows/compat-factory.yml"
MARKER = "<!-- compat-factory-evaluated -->"
# GitHub names a called workflow's matrix job "<caller job> (<matrix values>) / <called job>"; the hub's run
# job's first value is the plugin repo (factory/hub.py plugins).
_PUBLISH_JOB = re.compile(r"run \((?P<values>[^()]*)\) / publish")
_REASONS = {
    "listed": "the pull request has more commits than GitHub lists",
    "final": "its final head isn't among its listed commits",
    "rewritten": "the factory's last push is no longer in its history, which was rewritten",
}


class EvalError(Exception):
    pass


class ApiError(EvalError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class PrEvaluation(selfeval.Evaluation):
    explanation: str  # public, checked by selfeval.Guard like a finding's public fields


def _api(path: str, *, token: str = "GH_TOKEN", method: str = "GET", payload: dict | None = None):
    """GitHub's REST API through gh. token: the variable holding the token for this call."""
    env = {**os.environ, "GH_TOKEN": os.environ.get(token, ""), "GH_HOST": "github.com"}
    env.pop("GH_REPO", None)
    env.pop("GITHUB_TOKEN", None)
    cmd = ["gh", "api", "-X", method, path] + (["--input", "-"] if payload is not None else [])
    rc, out, err = run(cmd, timeout=120, input=json.dumps(payload) if payload is not None else None, env=env)
    if rc:
        status = re.search(r"\(HTTP ([0-9]{3})\)", out + err)
        # The status goes on line 1: comment() logs only that line.
        code = f", HTTP {status[1]}" if status else ""
        raise ApiError(f"GitHub {method} {path.split('?')[0]} failed ({rc}{code})\n{tail(out + err, 20)}",
                       int(status[1]) if status else 0)
    return json.loads(out) if out.strip() else None


def _pages(path: str, limit: int, *, key: str = "", token: str = "GH_TOKEN") -> list:
    items, page = [], 1
    while len(items) < limit:
        sep = "&" if "?" in path else "?"
        data = _api(f"{path}{sep}per_page=100&page={page}", token=token)
        batch = ((data or {}).get(key) or []) if key else (data or [])
        items += batch
        if len(batch) < 100:
            break
        page += 1
    return items[:limit]


def _time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _clean(text, limit: int, secrets: list[str]) -> str:
    """Human text for the evaluator: known secrets out, control characters out, then cut."""
    text = transcripts.redact(str(text or ""), secrets)
    return re.sub(r"[^\S\n]+", " ", re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)).strip()[:limit]


# ---------------------------------------------------------------- gather

def compare(factory_head: str, final_head: str, commits: list[dict], complete: bool = True) -> dict:
    """The factory's last push against the PR's final head, not the merge commit, so a squash or rebase merge
    doesn't matter. Commits that only merge the base in are left out."""
    result = {"status": "unknown", "reason": "", "commits": [], "base_merges": 0}
    if factory_head == final_head:
        return {**result, "status": "unchanged"}
    if not complete:
        return {**result, "reason": "listed"}
    parents = {c["sha"]: [p["sha"] for p in c.get("parents") or []] for c in commits}
    if final_head not in parents:
        return {**result, "reason": "final"}

    def ancestors(start: str) -> set[str]:
        seen, todo = set(), [start]
        while todo:
            if (sha := todo.pop()) in parents and sha not in seen:
                seen.add(sha)
                todo += parents[sha]
        return seen

    after = ancestors(final_head)
    if factory_head not in after:
        return {**result, "reason": "rewritten"}
    new = after - ancestors(factory_head)
    ordered = [c for c in commits if c["sha"] in new]
    # A merge with one parent on the branch and the rest outside the PR: the base merged in ("Update branch").
    merges = [c for c in ordered if len(parents[c["sha"]]) > 1 and sum(p in parents for p in parents[c["sha"]]) == 1]
    human = [c for c in ordered if c not in merges]
    return {**result, "status": "changed" if human else "unchanged", "commits": human, "base_merges": len(merges)}


def _by_app(item: dict, bot: str) -> bool:
    user = item.get("user") or {}
    return bool(bot) and user.get("type") == "Bot" and str(user.get("login") or "").lower() == bot.lower()


def _is_evaluation(item: dict, bot: str) -> bool:
    """The factory's own evaluation comment: by its App, with body()'s marker on a line of its own. Another
    bot posting or quoting the marker must not suppress the evaluation."""
    return _by_app(item, bot) and MARKER in str(item.get("body") or "").splitlines()


_REPORT_LINK = re.compile(re.escape(REPORT_FORM) + r"&([^\s()<>\[\]]{1,8000})")
_RUN_OUTCOMES = frozenset(get_args(selfeval.Outcome))


def _run_report(body: str) -> dict:
    """review_rounds and outcome from the report link in the App's run-end comment (hub.notify), each checked;
    nothing else of the comment."""
    link = _REPORT_LINK.search(body)
    query = parse_qs(link[1]) if link else {}
    rounds, outcome = (query.get(key, [""])[0] for key in ("review_rounds", "outcome"))
    return ({"review_rounds": int(rounds)} if re.fullmatch(r"[0-9]{1,4}", rounds) else {}) | (
        {"outcome": outcome} if outcome in _RUN_OUTCOMES else {})


def _comments(repo: str, number: int, secrets: list[str], bot: str) -> tuple[list[dict], int, bool, dict]:
    """People's comments, review comments and review bodies, the latest that fit; how many there are in all;
    whether the factory's evaluation comment is already there (a run that died before labelling); and the
    latest run-end comment's _run_report."""
    found, commented, reports = [], False, []
    sources = ((f"repos/{repo}/issues/{number}/comments", "comment"),
               (f"repos/{repo}/pulls/{number}/comments", "review comment"),
               (f"repos/{repo}/pulls/{number}/reviews", "review"))
    for path, kind in sources:
        for item in _pages(path, 300):
            body, user = item.get("body") or "", item.get("user") or {}
            if user.get("type") == "Bot":
                if kind == "comment" and _by_app(item, bot):
                    commented |= _is_evaluation(item, bot)
                    # Kept even without counts: an earlier run's must not stand in for the latest one's.
                    if selfeval.REPORT_FORM in str(body):
                        reports.append((str(item.get("created_at") or ""), str(body)))
                continue
            if not body.strip():
                continue
            found.append({"kind": kind, "author": str(item.get("author_association") or "NONE")[:24],
                          "state": str(item.get("state") or "")[:24] if kind == "review" else "",
                          "at": str(item.get("submitted_at") or item.get("created_at") or ""),
                          "text": _clean(body, MAX_COMMENT_TEXT, secrets)})
    found.sort(key=lambda c: c["at"])
    kept, total = [], 0
    for comment in reversed(found[-MAX_COMMENTS:]):
        total += len(comment["text"])
        if total > MAX_HUMAN_TEXT // 2:
            break
        kept.insert(0, comment)
    return kept, len(found), commented, _run_report(max(reports, key=lambda r: r[0])[1]) if reports else {}


def verify_run(prov: publish.Provenance, repo: str, hub: str, closed_at: str) -> str:
    """Why the hub run the marker names isn't the one that published this PR; "" when it is. Anyone who can
    edit the PR body can edit the marker, but not the private hub's runs."""
    if not prov.github_run_id:
        return "its marker names no hub run"
    try:
        hub_run = _api(f"repos/{hub}/actions/runs/{prov.github_run_id}", token="HUB_TOKEN") or {}
    except ApiError as error:
        if error.status == 404:
            return "the hub run its marker names doesn't exist"
        raise
    if (hub_run.get("repository") or {}).get("full_name", "").lower() != hub.lower():
        return "the run its marker names isn't the hub's"
    if str(hub_run.get("path") or "").split("@")[0] != HUB_WORKFLOW:
        return "the run its marker names isn't a hub run"
    started, closed = _time(hub_run.get("created_at")), _time(closed_at)
    if not started or not closed or started > closed:
        return "the hub run its marker names started after the PR closed"
    attempt = prov.github_run_attempt or "1"
    try:
        jobs = _pages(f"repos/{hub}/actions/runs/{prov.github_run_id}/attempts/{attempt}/jobs", 1000, key="jobs",
                      token="HUB_TOKEN")
    except ApiError as error:
        if error.status == 404:
            return "the hub run attempt its marker names doesn't exist"
        raise
    for job in jobs:
        m = _PUBLISH_JOB.fullmatch(str(job.get("name") or ""))
        if m and m["values"].split(", ")[0].lower() == repo.lower() and job.get("conclusion") == "success":
            return ""
    return "the hub run its marker names didn't publish to this repository"


def _candidate(pr: dict, repo: str, bot: str, cutoff: datetime) -> bool:
    closed = _time(pr.get("closed_at"))
    head, base = pr.get("head") or {}, pr.get("base") or {}
    return (bool(closed) and closed >= cutoff
            and ((pr.get("user") or {}).get("login") or "").lower() == bot.lower()
            and (pr.get("user") or {}).get("type") == "Bot"
            and ((head.get("repo") or {}).get("full_name") or "").lower() == repo.lower()
            and ((base.get("repo") or {}).get("full_name") or "").lower() == repo.lower()
            and bool(publish._BRANCH.fullmatch(head.get("ref") or ""))
            and not any(label.get("name") == LABEL for label in pr.get("labels") or []))


def _case(repo: str, pr: dict, prov: publish.Provenance, secrets: list[str], bot: str) -> dict:
    number = pr["number"]
    commits = _pages(f"repos/{repo}/pulls/{number}/commits", MAX_LISTED_COMMITS)
    complete = len(commits) < MAX_LISTED_COMMITS
    if not complete and prov.head_sha != pr["head"]["sha"]:
        # A full list is whole or cut off; only the PR's own count tells which.
        count = (_api(f"repos/{repo}/pulls/{number}") or {}).get("commits")
        complete = type(count) is int and count <= MAX_LISTED_COMMITS
    comparison = compare(prov.head_sha, pr["head"]["sha"], commits, complete)
    comparison["commits"] = [{"sha": c["sha"][:12], "message": _clean((c.get("commit") or {}).get("message"),
                                                                      MAX_COMMIT_TEXT, secrets)}
                             for c in comparison["commits"]]
    total = 0
    for i, commit in enumerate(comparison["commits"]):
        total += len(commit["message"])
        if i == MAX_COMMITS or total > MAX_HUMAN_TEXT // 2:
            comparison["omitted"] = len(comparison["commits"]) - i
            comparison["commits"] = comparison["commits"][:i]
            break
    comments, total_comments, commented, report = _comments(repo, number, secrets, bot)
    merged = bool(pr.get("merged_at"))
    # Merged as the factory left it: nothing to explain. Closed unchanged without a word: nothing to read.
    quiet = comparison["status"] == "unchanged" and (merged or not comments)
    return {"number": number, "merged": merged, "closed_at": pr["closed_at"], "base_sha": pr["base"]["sha"],
            "final_head": pr["head"]["sha"], "provenance": asdict(prov), "comparison": comparison,
            "comments": comments, "comments_total": total_comments,
            # Only for a marker from before it recorded review rounds.
            "run_report": report if prov.review_rounds is None else {},
            "action": "label" if quiet or commented else "evaluate"}


def gather(repo: str, hub: str, app_slug: str, now: datetime | None = None) -> dict:
    if not REPO.fullmatch(repo) or not REPO.fullmatch(hub) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", app_slug):
        raise EvalError("expected owner/name repositories and the App's slug")
    cutoff = (now or datetime.now(timezone.utc)) - WINDOW
    bot, secrets = f"{app_slug}[bot]", transcripts.secret_values()
    prs = []
    for page in range(1, 6):
        batch = _api(f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100&page={page}") or []
        prs += [pr for pr in batch if _candidate(pr, repo, bot, cutoff)]
        # Sorted by update, which is never before the close.
        if len(batch) < 100 or (_time(batch[-1].get("updated_at")) or cutoff) < cutoff:
            break
    else:
        print(f"::warning::closed PR listing hit the 500-PR cap before reaching the {WINDOW.days}-day cutoff; "
              "older closed PRs weren't considered")
    cases = []
    # Oldest first: none ages out of the window behind newer ones.
    for pr in sorted(prs, key=lambda p: p["closed_at"]):
        if len(cases) == MAX_PRS:
            break
        try:
            prov = publish.parse_provenance(pr.get("body") or "")
        except ValueError as error:
            print(f"PR #{pr['number']} skipped: {error}")
            continue
        if problem := verify_run(prov, repo, hub, pr["closed_at"]):
            print(f"PR #{pr['number']} skipped: {problem}")
            continue
        cases.append(_case(repo, pr, prov, secrets, bot))
        print(f"PR #{pr['number']}: {cases[-1]['comparison']['status']}, {cases[-1]['action']}")
    return {"version": 1, "repo": repo, "hub": hub, "bot": bot, "cases": cases}


# ---------------------------------------------------------------- facts

def facts(case: dict) -> list[str]:
    """Sentences written by code from fixed words and counts: safe for the public report as they are."""
    c, prov = case["comparison"], case["provenance"]
    out = ["The maintainer merged the factory's pull request." if case["merged"]
           else "The maintainer closed the factory's pull request without merging it."]
    merges = f", and the base branch was merged in {selfeval._count(c['base_merges'], 'time')}" if c["base_merges"] else ""
    if c["status"] == "unknown":
        out.append(f"Its changes after the factory's last push can't be compared: {_REASONS[c['reason']]}.")
    elif c["status"] == "changed":
        n = len(c["commits"]) + c.get("omitted", 0)
        out.append(f"After the factory's last push, people added {selfeval._count(n, 'commit')}{merges}.")
    else:
        out.append(f"It ended at the factory's last push{merges}.")
    shown, total = len(case["comments"]), case["comments_total"]
    examined = f"; {shown} of {total} were examined" if shown < total else ""
    out.append(f"The pull request has {selfeval._count(total, 'comment')} from people{examined}.")
    rounds = _review_rounds(case)
    reviewed = f" and {selfeval._count(rounds, 'review round')}" if rounds is not None else ""
    out.append(f"The factory used {selfeval._count(prov['attempts'], 'fix attempt')}{reviewed} on it.")
    if stop := selfeval._STOP_TEXT.get(prov.get("stop") or ""):
        out.append(f"How its last run ended: {stop[0].lower()}{stop[1:]}")
    return out


def _review_rounds(case: dict) -> int | None:
    """The provenance's, else the run-end comment's (gather checked both); None when neither has it."""
    rounds = case["provenance"].get("review_rounds")
    return rounds if rounds is not None else (case.get("run_report") or {}).get("review_rounds")


def _outcome(case: dict) -> str:
    if not case["merged"]:
        return "pr_closed_unmerged"
    return {"changed": "pr_merged_with_changes", "unknown": "pr_merged_unknown"}.get(case["comparison"]["status"],
                                                                                     "pr_merged_unchanged")


# ---------------------------------------------------------------- evaluate

def _evidence(case: dict) -> dict[str, str]:
    prov = case["provenance"]
    private = [f"Mode: {prov['mode']}. Target build: {prov['target_build']}."]
    if outcome := (case.get("run_report") or {}).get("outcome"):
        private.append(f"Outcome of the run that published it last: {outcome}.")
    entries = {"facts:1": "\n".join(facts(case) + private)}
    entries |= {f"commit:{i}": f"{c['sha']}\n{c['message']}" for i, c in enumerate(case["comparison"]["commits"], 1)}
    for i, c in enumerate(case["comments"], 1):
        state = f" ({c['state']})" if c["state"] else ""
        entries[f"comment:{i}"] = f"{c['kind']} by {c['author']}{state}\n{c['text']}"
    return entries


def _evaluate_case(case: dict, tree: Path, value: str, secrets: list[str]) -> dict:
    if value == "off":
        return {"note": "Self-evaluation is off."}
    spec = selfeval.resolve(value)
    reading = quota.read(spec, "evaluator")
    if reading.limited or quota.reviewer_tier(reading)[0] == "fallback":
        return {"note": "Skipped because the evaluator is near its quota."}
    pointers, rules = selfeval._rules(tree)
    evidence = _evidence(case)
    prompt = _prompt("pr_evaluator", "rules", "facts", "evidence", "max_findings", "max_text",
                     "max_field").substitute(
        rules=rules[:24_000], facts=evidence["facts:1"], evidence=json.dumps(evidence, ensure_ascii=False),
        max_findings=selfeval.MAX_FINDINGS, max_text=selfeval.PUBLIC_TEXT_TARGET,
        max_field=selfeval.PUBLIC_FIELD_TARGET)
    try:
        result = selfeval._evaluate(spec, prompt, selfeval.TIMEOUT, PrEvaluation)
    except selfeval.RetroError as error:
        return {"note": f"Evaluation skipped: {error}."}
    findings = [f for f in result.findings if f.rule_pointer in pointers and f.evidence_pointer in evidence]
    note = "Evaluated."
    if dropped := len(result.findings) - len(findings):
        note += f" Omitted {selfeval._count(dropped, 'finding')} with an unknown rule or evidence pointer."
        result = result.model_copy(update={"findings": findings, "no_actionable_finding": not findings})
    # All of the model's text: it goes into the artifact and the run summary.
    return {"note": note, "evaluation": transcripts.redact_data(result.model_dump(), secrets)}


def evaluate(gathered: dict, tree: Path, value: str) -> dict:
    value, secrets, results = selfeval.setting(value or "auto"), transcripts.secret_values(), {}
    for case in gathered["cases"]:
        if case["action"] == "evaluate":
            try:
                results[str(case["number"])] = _evaluate_case(case, tree, value, secrets)
            except (OSError, ValueError) as error:  # e.g. a Codex setting without a Codex login
                results[str(case["number"])] = {"note": f"Evaluation skipped: {error}."}
    return {"version": 1, "results": results}


def _summary(gathered: dict, evaluated: dict) -> str:
    """Private: the hub's run summary."""
    text = ["## Closed PR evaluation", ""]
    for case in gathered["cases"]:
        result = evaluated["results"].get(str(case["number"]), {})
        text += [f"### PR #{case['number']}", "", *facts(case), "", result.get("note", "Label only."), ""]
        if evaluation := result.get("evaluation"):
            text += [f"<pre>{html.escape(evaluation['explanation'])}</pre>", ""]
            for f in evaluation["findings"]:
                public = "\n".join(f"{key}: {f[key]}" for key in selfeval.PUBLIC_FIELDS if f.get(key))
                text += [f"- **{f['stage']} / {f['kind']}** ({f['confidence']}) `{f['rule_pointer']}` · "
                         f"`{f['evidence_pointer']}`", "", f"<pre>{html.escape(f['counterfactual'])}</pre>", "",
                         *([f"<pre>{html.escape(public)}</pre>", ""] if public else [])]
    return "\n".join(text)


# ---------------------------------------------------------------- comment

def _load_evaluated(root: Path | None) -> dict:
    """evaluate's results, untrusted: {} when missing, ambiguous or oversized."""
    try:
        files = [p for p in root.rglob(EVALUATED)] if root is not None and root.is_dir() else []
        if len(files) != 1:
            return {}
        info = files[0].lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_EVALUATED_BYTES or info.st_nlink != 1:
            return {}
        data = json.loads(files[0].read_bytes()[:MAX_EVALUATED_BYTES + 1])
        results = data.get("results") if isinstance(data, dict) and data.get("version") == 1 else None
        return results if isinstance(results, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _has(checkout: Path, sha: str) -> bool:
    return not run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=checkout, timeout=30)[0]


def _fetch(checkout: Path, number: int, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
    """EvalError when the PR's head or a required commit can't be fetched. An optional one may be gone for
    good (force-pushed away, then collected)."""
    def fetch(ref: str) -> None:
        rc, out, err = run(["git", "fetch", "-q", "--no-tags", "origin", ref], cwd=checkout, timeout=300)
        if rc:
            raise EvalError(f"couldn't fetch {ref} ({rc}): {' '.join(tail(out + err, 3).split())}")

    # refs/pull/<n>/head is advertised on GitHub even after a merged or closed PR's branch is deleted.
    fetch(f"refs/pull/{number}/head")
    for sha in dict.fromkeys((*required, *optional)):
        if _has(checkout, sha):
            continue
        try:
            fetch(sha)
        except EvalError:
            if sha in required:
                raise
        if sha in required and not _has(checkout, sha):
            raise EvalError(f"couldn't read {sha} after fetching it")


def _guard(tree: Path, repo: str, checkout: Path, case: dict, secrets: list[str], hub: str = "") -> selfeval.Guard:
    """Names from the PR's whole change, from the factory's part when its commits can still be read, and the
    private hub's. EvalError when listing fails, so a later run retries; too many names stays a Guard that
    passes no text."""
    prov = case["provenance"]
    final, pushed = (case["base_sha"], case["final_head"]), (prov["base_sha"], prov["head_sha"])
    _fetch(checkout, case["number"], final, pushed)

    def listed(base: str, head: str) -> selfeval.Guard:
        guard = selfeval._guard(tree, repo, checkout, base, head, secrets)
        if guard.names is None and not guard.overflow:
            raise EvalError("couldn't list the plugin's names")
        return guard

    guard = listed(*final)
    if guard.names is not None and all(_has(checkout, sha) for sha in pushed):
        extra = listed(*pushed)
        if extra.names is None:
            return extra
        guard = replace(guard, names=guard.names | extra.names, exact_names=guard.exact_names | extra.exact_names)
    if guard.names is None:
        return guard
    hub_names = {"".join(selfeval._name_parts(part)) for part in hub.split("/")} - {""}
    return replace(guard, names=guard.names | hub_names)


def body(case: dict, raw, guard: selfeval.Guard, tree: Path) -> tuple[str | None, str]:
    """The comment (\"\" for nothing to say, None when there is no usable evaluation) and a note."""
    try:
        result = PrEvaluation.model_validate(raw["evaluation"])
    except (TypeError, KeyError, ValueError):
        return None, "no usable evaluation"
    pointers, _ = selfeval._rules(tree)
    checked = [selfeval.check_finding(selfeval.PublicFinding.model_validate(
        f.model_dump(exclude={"evidence_pointer", "counterfactual"})), guard)
        for f in result.findings if f.rule_pointer in pointers]
    findings = [f for f, _ in checked]
    dropped = "".join(f" (finding {i} {key} left out: {why})"
                      for i, (_, reasons) in enumerate(checked, 1) for key, why in reasons.items())
    why = guard.problem(result.explanation) if result.explanation else "it is empty"
    explanation = "" if why else result.explanation
    generic = "; the change has too many names to list, so no model text can be posted" if guard.overflow else ""
    if not explanation and not findings:
        return "", f"nothing to say (explanation left out: {why}){generic}"
    prov = case["provenance"]
    fields = {"factory_sha": prov["factory_sha"], "mode": prov["mode"], "outcome": _outcome(case),
              "attempts": prov["attempts"]}
    if (rounds := _review_rounds(case)) is not None:
        fields["review_rounds"] = rounds
    if prov.get("target_build"):
        fields["builds"] = f"target {prov['target_build']}"
    # The explanation leads the comment; in the report it would repeat Finding 1, so only without finding texts.
    texts = any(getattr(f, k) for f in findings for k in selfeval.PUBLIC_FIELDS)
    url, _ = selfeval.fit_link(fields, findings, "\n".join(facts(case)), "" if texts else explanation)
    lead = explanation or (f"The factory's evaluation of how this PR ended found "
                           f"{selfeval._count(len(findings), 'possible factory problem')}.")
    text = [lead, "", f"[Report a factory problem]({url})."]
    if url != selfeval.REPORT_FORM:
        text[-1] += (" Opening the link sends the facts and explanations it carries to GitHub; nothing is "
                     "published until you submit the form.")
    note = "commented" + (f" (explanation left out: {why})" if why else "") + dropped + generic
    return "\n".join([*text, "", MARKER]), note


def _label(repo: str, number: int) -> None:
    try:
        _api(f"repos/{repo}/labels", method="POST",
             payload={"name": LABEL, "color": "c5def5", "description": LABEL_TEXT})
    except ApiError as error:
        if "already_exists" not in str(error):  # 422: created by an earlier run
            raise
    _api(f"repos/{repo}/issues/{number}/labels", method="POST", payload={"labels": [LABEL]})


def _stale(repo: str, case: dict) -> str:
    """Why the PR is no longer the one gather saw, checked right before writing to it: a rerun of this job
    reuses the old record, and the PR may have been reopened since. "" when it is."""
    pr = _api(f"repos/{repo}/pulls/{case['number']}") or {}
    if pr.get("state") != "closed":
        return "it is no longer closed"
    if (pr.get("head") or {}).get("sha") != case["final_head"] or pr.get("closed_at") != case["closed_at"]:
        return "it changed since it was gathered"
    if any(label.get("name") == LABEL for label in pr.get("labels") or []):
        return "it is already labelled"
    return ""


def comment(gathered: dict, untrusted: Path | None, tree: Path, checkout: Path, repo: str) -> list[str]:
    """Comments and labels the PRs gather found. Returns the PRs that failed; an unlabelled PR is tried
    again on the next run while it is in the window."""
    if gathered.get("repo", "").lower() != repo.lower() or not REPO.fullmatch(repo):
        raise EvalError("the gathered record is for another repository")
    # Without the App's login an earlier comment can't be recognised, and it would be posted again.
    if not (bot := gathered.get("bot")):
        raise EvalError("the gathered record names no App bot")
    hub = gathered.get("hub") or os.environ.get("GITHUB_REPOSITORY", "")
    results, secrets, failed = _load_evaluated(untrusted), transcripts.secret_values(), []
    for case in gathered["cases"]:
        number = case["number"]
        try:
            text, note = "", ""
            if case["action"] == "evaluate":
                guard = _guard(tree, repo, checkout, case, secrets, hub)
                text, note = body(case, results.get(str(number)), guard, tree)
                if text is None:
                    print(f"PR #{number}: left for a later run, {note}")
                    continue
            # A run that posted and then failed to label leaves the comment behind.
            if text and any(_is_evaluation(item, bot)
                            for item in _pages(f"repos/{repo}/issues/{number}/comments", 3000)):
                text, note = "", "already commented"
            # After the slow listing above: as close to the writes as it can be.
            if why := _stale(repo, case):
                print(f"PR #{number}: skipped, {why}")
                continue
            if text:
                _api(f"repos/{repo}/issues/{number}/comments", method="POST", payload={"body": text})
            if note:
                print(f"PR #{number}: {note}")
            _label(repo, number)
        except EvalError as error:
            print(f"PR #{number}: {str(error).splitlines()[0]}")
            failed.append(str(number))
    return failed


# ---------------------------------------------------------------- CLI

def _read_gathered(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data.get("cases") if isinstance(data, dict) and data.get("version") == 1 else None
    if not isinstance(cases, list) or not all(type(c.get("number")) is int and c["number"] > 0 for c in cases):
        raise EvalError(f"{path.name} isn't a gathered record")
    return data


def _output(**values) -> None:
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.writelines(f"{key}={value}\n" for key, value in values.items())


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["gather"] and len(argv) == 2:
            data = gather(os.environ.get("PLUGIN_REPO", ""), os.environ.get("GITHUB_REPOSITORY", ""),
                          os.environ.get("APP_SLUG", ""))
            out = Path(argv[1])
            out.mkdir(parents=True, exist_ok=True)
            (out / GATHERED).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            _output(cases=len(data["cases"]), evaluate=sum(c["action"] == "evaluate" for c in data["cases"]))
        elif argv[:1] == ["evaluate"] and len(argv) == 4:
            gathered = _read_gathered(Path(argv[1]))
            evaluated = evaluate(gathered, Path(argv[2]).resolve(), os.environ.get(selfeval.SETTING, ""))
            out = Path(argv[3])
            out.mkdir(parents=True, exist_ok=True)
            (out / EVALUATED).write_text(json.dumps(evaluated, ensure_ascii=False), encoding="utf-8")
            markdown = _summary(gathered, evaluated)
            if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
                with Path(summary).open("a", encoding="utf-8") as file:
                    file.write(markdown)
            else:
                print(markdown)
        elif argv[:1] == ["comment"] and len(argv) == 5:
            if os.environ.get(selfeval.SETTING) == "off":
                print("Self-evaluation is off.")
                return 0
            failed = comment(_read_gathered(Path(argv[1])), Path(argv[2]), Path(argv[3]).resolve(),
                             Path(argv[4]).resolve(), os.environ.get("PLUGIN_REPO", ""))
            if failed:
                print(f"::error::couldn't finish PR(s) {', '.join(failed)}")
                return 1
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (EvalError, OSError, ValueError) as e:
        print(f"::error::{str(e).splitlines()[0] if str(e) else type(e).__name__}")
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
