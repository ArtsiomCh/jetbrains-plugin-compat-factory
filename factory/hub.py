"""The hub workflow's helpers (.github/workflows/compat-factory.yml): which plugin repos to run, and the
maintainer's ping on a PR the run wrote. Runs in trusted jobs only.

    python -I -m factory.hub matrix plugins.yml [owner/name]   # $GITHUB_OUTPUT: matrix=<json>
    python -I -m factory.hub notify [<run's output> <factory tree>]
                                      # STATUS, PR_URL, PLUGIN_REPO; comments with GH_TOKEN
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import yaml

from .repo_ops import run, tail

# Here, not in selfeval: notify falls back to it when selfeval can't load.
REPORT_FORM = "https://github.com/ArtsiomCh/jetbrains-plugin-compat-factory/issues/new?template=run-report.yml"

# GitHub's own rules: owners are alphanumerics and hyphens, names also dots and underscores. Strict, as
# the names go into artifact names, App token scopes and gh's -R.
REPO = re.compile(r"(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)/(?P<name>[A-Za-z0-9._-]+)")
MESSAGES = {
    "pr_opened": "the factory opened this PR for your review.",
    "held_as_draft": "the factory finished this one as a draft; its first lines say what to check before you mark "
                     "it ready.",
    "escalated": "the factory couldn't finish this one; it needs you.",
    "paused": "the work waits here (its first line says why); a nightly run continues it. Remove the "
              "compat-factory-paused label to take it over.",
    "handed_over": "the factory won't continue this paused PR (see its last comment); it's yours.",
    "still_paused": None,  # the first pause already said so
}


class HubError(Exception):
    pass


def plugins(text: str) -> list[dict[str, str]]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise HubError(f"plugins.yml isn't valid YAML ({type(e).__name__})") from None
    entries = data.get("plugins") if isinstance(data, dict) and set(data) == {"plugins"} else None
    if not isinstance(entries, list) or not entries:
        raise HubError("plugins.yml needs one key, plugins, with a non-empty list")
    out, seen = [], set()
    for i, entry in enumerate(entries, 1):
        if (not isinstance(entry, dict) or set(entry) - {"repo", "exceptions"}
                or not isinstance(entry.get("repo"), str)):
            raise HubError(f"plugins.yml entry {i}: only `repo: owner/name` is allowed")
        if "exceptions" in entry:
            config = entry["exceptions"]
            if (not isinstance(config, dict) or set(config) != {"marketplace_id"}
                    or type(config["marketplace_id"]) is not int or not 0 < config["marketplace_id"] < 2**31):
                raise HubError(f"plugins.yml entry {i}: exceptions needs a positive integer marketplace_id")
        m = REPO.fullmatch(entry["repo"])
        if not m or m["name"] in (".", ".."):
            raise HubError(f"plugins.yml entry {i}: not an owner/name repository")
        if entry["repo"].lower() in seen:
            raise HubError(f"plugins.yml entry {i}: {entry['repo']} is listed twice")
        seen.add(entry["repo"].lower())
        # Artifact names can't hold "/"; "__" can't occur in an owner, so keys don't collide.
        out.append({"repo": entry["repo"], "owner": m["owner"], "name": m["name"],
                    "key": f"{m['owner']}__{m['name']}"})
        if "exceptions" in entry:
            out[-1]["marketplace_id"] = str(entry["exceptions"]["marketplace_id"])
    return out


def matrix(text: str, only: str = "", *, exceptions=False) -> dict:
    entries = plugins(text)
    if only:
        entries = [e for e in entries if e["repo"].lower() == only.lower()]
        if not entries:
            raise HubError("the plugin input names no repository in plugins.yml")
    if exceptions:
        return {"include": [e for e in entries if "marketplace_id" in e]}
    return {"include": [{k: v for k, v in e.items() if k != "marketplace_id"} for e in entries]}


def notify(repo: str, status: str, pr_url: str, *, retro_root: Path | None = None,
           factory_tree: Path | None = None) -> None:
    """Pings the plugin repo's owner on the PR: a mention notifies even without watching the repo. A
    personal account is assumed; an organisation's name pings nobody."""
    m = REPO.fullmatch(repo)
    # GitHub's names are case-insensitive, and its URLs carry the repository's own case, not plugins.yml's.
    pr = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/pull/([0-9]+)", pr_url, re.IGNORECASE) if m else None
    if not pr:
        raise HubError(f"unexpected PR URL for {repo}")
    if status not in MESSAGES:
        raise HubError(f"unexpected status: {status[:40]!r}")
    if not (message := MESSAGES[status]):
        return
    if retro_root is not None and factory_tree is not None and os.environ.get("FACTORY_SELF_EVAL") != "off":
        # The link is optional; the notification isn't.
        try:
            from .selfeval import comment_url
            link = comment_url(retro_root, factory_tree, repo)
        except Exception:  # noqa: BLE001
            link = REPORT_FORM
        message += f" [Report a factory run]({link})."
        if link != REPORT_FORM:
            message += (" Opening the link sends the run's facts and explanations it carries to GitHub; nothing is "
                        "published until you submit the form.")
    rc, out, err = run(["gh", "api", f"repos/{repo}/issues/{pr[1]}/comments", "-f",
                        f"body=@{m['owner']} {message}", "--silent"], timeout=120)
    if rc != 0:
        raise HubError(f"couldn't comment on {pr_url}\n{tail(out + err, 20)}")
    print(f"Notified @{m['owner']} on {pr_url}")


def main(argv: list[str]) -> int:
    try:
        if argv[:1] in (["matrix"], ["exceptions"]) and len(argv) in (2, 3):
            result = matrix(Path(argv[1]).read_text(encoding="utf-8"), argv[2] if len(argv) == 3 else "",
                            exceptions=argv[0] == "exceptions")
            if not result["include"]:
                return 0
            line = json.dumps(result, separators=(",", ":"))
            print(f"matrix={line}")
            if out := os.environ.get("GITHUB_OUTPUT"):
                with open(out, "a", encoding="utf-8") as f:
                    f.write(f"matrix={line}\n")
        elif argv[:1] == ["notify"] and len(argv) in (1, 3):
            retro = dict(zip(("retro_root", "factory_tree"), map(Path, argv[1:])))
            notify(os.environ.get("PLUGIN_REPO", ""), os.environ.get("STATUS", ""), os.environ.get("PR_URL", ""),
                   **retro)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (HubError, OSError) as e:
        print(f"::error::{str(e).splitlines()[0]}")
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
