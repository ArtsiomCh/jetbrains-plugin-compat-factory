"""CI's own Codex ChatGPT login, kept in the CODEX_AUTH_JSON secret of the compat-factory environment.

Every refresh rotates the refresh token and spends the old one, so the refreshed auth.json has to go
back into the secret before the next run restores it; a lost write-back means a new `codex login`
(docs/operations.md). Why CI does it this way: docs/decisions.md, 2026-11-24.

    python -I -m factory.codex_login restore   # CODEX_AUTH_JSON -> $CODEX_HOME/auth.json; due=true|false
    python -I -m factory.codex_login probe     # prove GH_TOKEN can write the environment's secrets
    python -I -m factory.codex_login refresh   # force a refresh now (run when due)
    python -I -m factory.codex_login save      # changed auth.json -> the secret
    python -m factory.codex_login upload <auth.json> <owner/repo>   # locally, a new login -> the secret
"""
import base64
import codecs
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .repo_ops import run, tail

ENVIRONMENT = "compat-factory"
SECRET = "CODEX_AUTH_JSON"
PROBE = "CODEX_SAVE_PROBE"
# The daily run can start up to 8 h late, and a refresh gives a 10-day access token, so 2 days of
# margin keeps every run, including a 5-hour one, clear of an expiry mid-run.
REFRESH_MARGIN = timedelta(days=2)
SAVED_SHA = "saved.sha256"
BOM = codecs.BOM_UTF8.decode("utf-8")  # not a literal: an invisible character a tool could strip
REPO = re.compile(r"[\w.-]+/[\w.-]+")
RESEED = (f"Log Codex in again for CI and replace the {SECRET} secret of the {ENVIRONMENT} "
          "environment (docs/operations.md).")


class LoginError(Exception):
    pass


def _home() -> Path:
    return Path(os.environ["CODEX_HOME"])


def _jwt_claims(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def _with_exp(token: str, exp: int) -> str:
    head, payload, sig = token.split(".")
    claims = {**_jwt_claims(token), "exp": exp}
    payload = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).rstrip(b"=").decode()
    return f"{head}.{payload}.{sig}"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(auth: Path) -> bytes:
    try:
        return auth.read_bytes()
    except OSError as e:
        raise LoginError(f"No readable {auth.name} ({type(e).__name__}); codex may have logged out. {RESEED}") from None


def _tokens(data: bytes) -> dict:
    try:
        return json.loads(data).get("tokens") or {}
    except Exception as e:  # the message must not echo the content
        raise LoginError(f"unreadable auth.json ({type(e).__name__})") from None


def _secret_strings(value, key: str = ""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _secret_strings(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from _secret_strings(v, key)
    # Not secret, and masking a word like "chatgpt" would blank it all over the log.
    elif isinstance(value, str) and value and key not in ("auth_mode", "last_refresh"):
        yield value


def _mask(data: bytes) -> None:
    """GitHub masks the whole secret, not the values inside it, nor tokens a refresh creates. Every
    string, not only `tokens`: a login can also hold an OPENAI_API_KEY."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        try:
            parsed = json.loads(data)
        except Exception as e:  # the message must not echo the content
            raise LoginError(f"unreadable auth.json ({type(e).__name__})") from None
        for value in _secret_strings(parsed):
            print(f"::add-mask::{value}")


def check(data: bytes) -> datetime:
    """Access token expiry of a ChatGPT login; LoginError for anything else (an API key, no refresh token)."""
    try:
        auth = json.loads(data)
        tokens = auth.get("tokens") or {}
        if auth.get("auth_mode") != "chatgpt" or not tokens.get("refresh_token"):
            raise LoginError("not a ChatGPT login with a refresh token")
        return datetime.fromtimestamp(_jwt_claims(tokens["access_token"])["exp"], timezone.utc)
    except LoginError:
        raise
    except Exception as e:  # malformed JSON or JWT; the message must not echo the content
        raise LoginError(f"unreadable auth.json ({type(e).__name__})") from None


def restore(secret: str, home: Path, now: datetime) -> bool:
    """Writes the login and a file-store config; returns whether a refresh is due."""
    if not secret.strip():
        raise LoginError(f"The {SECRET} secret is empty. {RESEED}")
    # Python's JSON parser accepts a byte order mark (one piped from PowerShell), codex's may not.
    data = secret.removeprefix(BOM).encode("utf-8")
    expires = check(data)
    _mask(data)
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    auth = home / "auth.json"
    # Bytes, not text: save compares hashes to skip writing back an unchanged login, and text mode
    # would turn a CRLF in the secret into LF and rewrite it on every run.
    auth.write_bytes(data)
    os.chmod(auth, 0o600)
    (home / SAVED_SHA).write_text(_sha(data), encoding="utf-8")
    # Without it codex may keep credentials in an OS keyring that the next run doesn't have.
    (home / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
    due = expires - now <= REFRESH_MARGIN
    print(f"Codex access token expires {expires:%Y-%m-%d %H:%M} UTC; refresh due: {due}")
    return due


def refresh(home: Path) -> None:
    """Forces a refresh. codex-cli 0.166 refreshes only within 5 minutes of the access token's exp
    (codex-rs/login/src/auth/manager.rs, proactive_refresh_reason), so a run a day earlier would do
    nothing; an exp in the past makes the next request refresh first. The workflow pins 0.166.0."""
    auth = home / "auth.json"
    original = _read(auth)
    old_refresh = _tokens(original)["refresh_token"]
    data = json.loads(original)
    data["tokens"]["access_token"] = _with_exp(data["tokens"]["access_token"], int(time.time()) - 3600)
    auth.write_text(json.dumps(data, indent=2), encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        rc, out, err = run(["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only",
                            "-c", "model_reasoning_effort=low", "Reply with the single word OK."],
                           cwd=tmp, timeout=600, env={**os.environ, "CODEX_HOME": str(home)})
    after = auth.read_bytes() if auth.exists() else b""
    new_refresh = _tokens(after).get("refresh_token") if after else None
    if new_refresh == old_refresh:
        # Unrotated here, but not proven unspent: the server may have rotated it and the response got
        # lost, or a timeout killed only the npm shim. Keep the real access token, so the save step
        # doesn't upload the doctored one, and let the next run tell.
        auth.write_bytes(original)
        raise LoginError(f"Codex didn't refresh its login (exit {rc}); the stored one is kept unchanged and "
                         f"the next run retries. If that run fails the same way, the stored login is spent: "
                         f"{RESEED}\n{tail(out + err, 30)}")
    if not new_refresh:
        raise LoginError(f"Codex lost its login while refreshing (exit {rc}); the stored one may be spent. "
                         f"{RESEED}\n{tail(out + err, 30)}")
    _mask(after)
    # A rotated token is what counts: a failed prompt after the refresh still leaves a login to save.
    if rc != 0:
        print(f"::warning::codex exec exited {rc} after refreshing the login:\n{tail(out + err, 20)}")
    print(f"Codex login refreshed; access token expires {check(after):%Y-%m-%d %H:%M} UTC")


def _set_secret(name: str, repo: str, value: str, attempts: int) -> tuple[int, str]:
    """(returncode, output tail) of `gh secret set`, retried; the value goes on stdin, never argv."""
    for attempt in range(1, attempts + 1):
        rc, out, err = run(["gh", "secret", "set", name, "--env", ENVIRONMENT, "-R", repo],
                           input=value, timeout=120)
        if rc == 0 or attempt == attempts:
            return rc, tail(out + err, 20)
        time.sleep(10 * attempt)


def probe(repo: str, attempts: int = 3) -> None:
    """Before anything can spend the stored login, proves GH_TOKEN can write this environment's
    secrets: an expired or under-permitted PAT fails here, with the login still good. A separate
    secret, because rewriting the login itself would put back this job's copy, which a stale restore
    could make older than the stored one."""
    rc, out = _set_secret(PROBE, repo, datetime.now(timezone.utc).isoformat(), attempts)
    if rc != 0:
        raise LoginError(f"Can't write the secrets of the {ENVIRONMENT} environment, so the Codex login "
                         "wasn't refreshed and is still good. Check CODEX_SECRET_WRITER_TOKEN (expiry, "
                         f"Environments read/write).\n{out}")
    print(f"CODEX_SECRET_WRITER_TOKEN can write the {ENVIRONMENT} secrets")


def save(home: Path, repo: str, attempts: int = 3) -> None:
    """Writes a changed login back; an unchanged one stays as stored."""
    data = _read(home / "auth.json")
    if _sha(data) == (home / SAVED_SHA).read_text(encoding="utf-8"):
        print("Codex login unchanged; nothing to save")
        return
    rc, out = _upload(data, repo, attempts)
    if rc != 0:
        raise LoginError(f"Couldn't save the refreshed Codex login; the stored one is now spent. {RESEED}\n{out}")
    (home / SAVED_SHA).write_text(_sha(data), encoding="utf-8")
    print(f"Saved the Codex login to {SECRET} ({ENVIRONMENT})")


def _upload(data: bytes, repo: str, attempts: int) -> tuple[int, str]:
    check(data)  # never overwrite the secret with a logged-out or broken file
    # One line: GitHub masks a multi-line secret line by line, so codex's indented file turned every
    # "{" and "}" in the job's log into *** (TerminaLinker, 2026-11-25).
    return _set_secret(SECRET, repo, json.dumps(json.loads(data), separators=(",", ":")), attempts)


def upload(auth: Path, repo: str, attempts: int = 3) -> None:
    """The first upload of a login made with `codex login` (docs/operations.md). Here, not a shell
    pipe: Windows PowerShell 5.1 puts a byte order mark in front of what it pipes to gh."""
    # gh -R "" (an unset shell variable) would fall back to GH_REPO or the current checkout's repo.
    if not REPO.fullmatch(repo):
        raise LoginError("The repository must be given as owner/name")
    try:
        data = auth.read_bytes()
    except OSError as e:
        # Never the operand itself: the login's content pasted in place of its path would be printed.
        raise LoginError(f"Can't read the login file ({type(e).__name__})") from None
    rc, out = _upload(data, repo, attempts)
    if rc != 0:
        raise LoginError(f"Couldn't write the {SECRET} secret; the login file is unchanged.\n{out}")
    print(f"Uploaded the Codex login to {SECRET} ({ENVIRONMENT}) of {repo}")


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    try:
        if cmd == "restore":
            due = restore(os.environ.get(SECRET, ""), _home(), datetime.now(timezone.utc))
            if out := os.environ.get("GITHUB_OUTPUT"):
                with open(out, "a", encoding="utf-8") as f:
                    f.write(f"due={str(due).lower()}\n")
        elif cmd == "refresh":
            refresh(_home())
        elif cmd == "upload" and len(argv) == 3:
            upload(Path(argv[1]), argv[2])
        elif cmd == "probe":
            probe(os.environ["GITHUB_REPOSITORY"])
        elif cmd == "save":
            save(_home(), os.environ["GITHUB_REPOSITORY"])
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except LoginError as e:
        print(f"::error::{str(e).splitlines()[0]}")
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
