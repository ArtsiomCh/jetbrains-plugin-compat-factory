"""A run split after prepare_worktree (docs/design.md, "Prepared runs"). `run.py prepare` does the part that
needs GitHub (detect, fetch, the resumed PR's checks and base merge) and leaves a record and a git bundle;
`run.py start --from-prep` rebuilds the repository from the bundle and continues the graph from there,
with nothing that reaches GitHub."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

from .repo_ops import SetupError, check_remote, public_url, require_github_repo, rev, sh, sh_stdout

VERSION = 1
RECORD, BUNDLE = "prep.json", "work.bundle"
_KEYS = ("origin", "base", "base_sha", "branch", "head", "branch_sha", "verify_only", "bundle_sha256", "state")
# Bound to the preparing runner, or set by the run that continues: never carried over.
LOCAL_KEYS = frozenset({"remote", "remote_identity", "repo_path", "repo_url", "worktree", "intent_file",
                        "verify_cmd", "max_fix_attempts", "auto_gate", "platform_version"})


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_full_history(repo: Path) -> None:
    """Before the graph runs: a shallow base can't be merged into a resumed PR, which would hand it over."""
    if sh_stdout(["git", "rev-parse", "--is-shallow-repository"], cwd=repo).strip() == "true":
        raise SetupError(f"{repo} is a shallow clone; a prepared run needs the whole history (fetch-depth: 0).")


def write(values: dict, out: Path, verify_only: bool = False) -> dict:
    """The record of a graph stopped before bump_versions. `branch_sha` (the branch's tip as fetched, ""
    when it didn't exist) is the lease a later push needs; `head` may be a merge commit of the base
    into a resumed PR, whose own pre-merge head stays `resume.head`."""
    repo, wt, out = Path(values["repo_path"]), Path(values["worktree"]), out.resolve()
    base, branch = values.get("base_branch") or "main", values["branch"]
    remote = values.get("remote") or "origin"
    check_remote(repo, remote, values.get("remote_identity") or "", values.get("repo_url"))
    check_full_history(repo)
    head, base_sha = rev(wt, "HEAD"), rev(repo, f"refs/remotes/{remote}/{base}")
    if rev(repo, f"refs/heads/{branch}") != head:
        raise RuntimeError(f"the worktree's HEAD isn't {branch}")
    if sh(["git", "merge-base", "--is-ancestor", base_sha, head], cwd=repo)[0] != 0:
        raise RuntimeError(f"{branch} doesn't contain {remote}/{base}")
    branch_sha = rev(repo, f"refs/remotes/{remote}/{branch}")
    out.mkdir(parents=True, exist_ok=True)
    bundle = out / BUNDLE
    refs = [f"refs/heads/{branch}", f"refs/remotes/{remote}/{base}"]
    if branch_sha:
        refs.append(f"refs/remotes/{remote}/{branch}")
    # --tags: a plugin build may read them (git describe for its version).
    sh(["git", "bundle", "create", str(bundle), *refs, "--tags"], cwd=repo, check=True, timeout=1800)
    record = {"version": VERSION, "origin": public_url(sh_stdout(["git", "remote", "get-url", remote], cwd=repo)),
              "bundle_remote": remote,
              "base": base, "base_sha": base_sha, "branch": branch, "head": head, "branch_sha": branch_sha,
              "verify_only": verify_only, "bundle_sha256": _sha256(bundle),
              "state": {k: v for k, v in values.items() if k not in LOCAL_KEYS}}
    tmp = out / (RECORD + ".tmp")
    tmp.write_text(json.dumps(record), encoding="utf-8")
    os.replace(tmp, out / RECORD)
    return record


def read(prep_dir: Path) -> dict:
    """SetupError (exit 2), not a traceback's exit 1, which CI would read as a run's result."""
    try:
        record = json.loads((prep_dir / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SetupError(f"No prepared run in {prep_dir}: {e}") from e
    if not isinstance(record, dict) or record.get("version") != VERSION or any(k not in record for k in _KEYS):
        raise SetupError(f"{prep_dir / RECORD} isn't a version {VERSION} prepared run")
    return record


def materialize(record: dict, prep_dir: Path, repo: Path, wt: Path | None) -> None:
    """A fresh repository at `repo` with exactly the prepared refs and the branch checked out at `wt`
    (None: no checkout, for publishing).
    origin is the plugin's own URL: the run doesn't fetch, holds no token to push with, and `run.py
    publish` then pushes there. A failed rebuild removes what it made, so a retry can start again."""
    bundle = (prep_dir / BUNDLE).resolve()
    if _sha256(bundle) != record["bundle_sha256"]:
        raise SetupError(f"{bundle} isn't the bundle {prep_dir / RECORD} was written with")
    paths = [p for p in (wt, repo) if p]
    for path in paths:
        if path.exists() and any(path.iterdir()):
            raise SetupError(f"{path} isn't empty; the repository is rebuilt in a new directory each time "
                             f"(--repo, and for a run the worktree next to it)")
    try:
        _rebuild(record, prep_dir, bundle, repo, wt)
    except BaseException:
        for path in paths:
            _remove(path)
        raise


def _remove(path: Path) -> None:
    """Best effort, after a failure it mustn't hide. Git's object files are read-only, which Windows
    refuses to delete."""
    def writable(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    try:
        shutil.rmtree(path, onexc=writable)
    except OSError:
        pass


def _rebuild(record: dict, prep_dir: Path, bundle: Path, repo: Path, wt: Path | None) -> None:
    branch, base = record["branch"], record["base"]
    repo.mkdir(parents=True, exist_ok=True)
    sh(["git", "init", "-q", str(repo)], check=True)
    sh(["git", "bundle", "verify", "-q", str(bundle)], cwd=repo, check=True)
    sh(["git", "fetch", "-q", "--no-tags", str(bundle), f"+refs/heads/{branch}:refs/heads/{branch}",
        f"+refs/remotes/{record.get('bundle_remote') or 'origin'}/*:refs/remotes/origin/*", "+refs/tags/*:refs/tags/*"],
       cwd=repo, check=True, timeout=1800)
    expected = {f"refs/heads/{branch}": record["head"], f"refs/remotes/origin/{base}": record["base_sha"],
                f"refs/remotes/origin/{branch}": record["branch_sha"]}
    if wrong := [ref for ref, sha in expected.items() if rev(repo, ref) != sha]:
        raise SetupError(f"the bundle's {', '.join(wrong)} don't match {prep_dir / RECORD}")
    identity = require_github_repo(record["origin"], "prepared origin").lower()
    sh(["git", "remote", "add", "origin", record["origin"]], cwd=repo, check=True)
    if wt:
        sh(["git", "worktree", "add", str(wt), branch], cwd=repo, check=True)
    else:
        check_remote(repo, "origin", identity)
