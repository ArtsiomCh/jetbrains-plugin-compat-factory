import base64
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from factory import codex_login
from factory.codex_login import LoginError, check, probe, refresh, restore, save

NOW = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)


def jwt(exp: datetime) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": int(exp.timestamp())}).encode()).rstrip(b"=").decode()
    return f"eyJhbGciOiJSUzI1NiJ9.{payload}.c2ln"


def auth_json(exp: datetime = NOW + timedelta(days=9), refresh_token: str = "rt-1", mode: str = "chatgpt") -> str:
    return json.dumps({"auth_mode": mode, "OPENAI_API_KEY": None, "last_refresh": "2026-11-20T00:00:00Z",
                       "tokens": {"access_token": jwt(exp), "id_token": "x", "refresh_token": refresh_token}})


@pytest.mark.parametrize("days, due", [(9, False), (2.1, False), (2, True), (0.5, True), (-3, True)])
def test_restore_writes_login_and_says_when_refresh_is_due(tmp_path, days, due):
    secret = auth_json(NOW + timedelta(days=days))
    assert restore(secret, tmp_path / "home", NOW) is due
    assert (tmp_path / "home/auth.json").read_text(encoding="utf-8") == secret
    assert "cli_auth_credentials_store" in (tmp_path / "home/config.toml").read_text(encoding="utf-8")


@pytest.mark.parametrize("secret, message", [
    ("", "empty"), ("  \n", "empty"),
    (auth_json(mode="apikey"), "not a ChatGPT login"),
    (auth_json(refresh_token=""), "not a ChatGPT login"),
    ("{not json", "unreadable"),
    (json.dumps({"auth_mode": "chatgpt", "tokens": {"refresh_token": "r", "access_token": "opaque"}}), "unreadable"),
])
def test_restore_rejects_what_is_not_a_chatgpt_login(tmp_path, secret, message):
    with pytest.raises(LoginError, match=message):
        restore(secret, tmp_path, NOW)
    assert not (tmp_path / "auth.json").exists()


@pytest.mark.parametrize("data, error", [
    (b'{"tokens": "secret-value"', "JSONDecodeError"),
    (json.dumps({"auth_mode": "chatgpt", "tokens": {"refresh_token": "r", "access_token": "secret-value"}}).encode(),
     "IndexError"),
])
def test_unreadable_login_error_names_only_the_exception_type(data, error):
    with pytest.raises(LoginError) as e:
        check(data)
    assert str(e.value) == f"unreadable auth.json ({error})"


def test_restore_masks_each_token_in_ci(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    secret = auth_json()
    restore(secret, tmp_path, NOW)
    masked = {l.removeprefix("::add-mask::") for l in capsys.readouterr().out.splitlines() if l.startswith("::add-mask::")}
    assert masked == {v for v in json.loads(secret)["tokens"].values()}


def test_restore_masks_every_secret_string_in_ci(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    data = json.loads(auth_json())
    data["OPENAI_API_KEY"] = "sk-exchanged"
    data["tokens"]["account_id"] = "acct-1"
    restore(json.dumps(data), tmp_path, NOW)
    masked = {l.removeprefix("::add-mask::") for l in capsys.readouterr().out.splitlines() if l.startswith("::add-mask::")}
    assert {"sk-exchanged", "acct-1", "rt-1"} <= masked
    assert not masked & {"chatgpt", data["last_refresh"]}


def test_restore_prints_no_tokens_outside_ci(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    restore(auth_json(), tmp_path, NOW)
    assert "rt-1" not in capsys.readouterr().out


def fake_codex(monkeypatch, rotate: bool, rc: int = 0, delete: bool = False):
    calls = []

    def run(cmd, cwd=None, timeout=3600, input=None, env=None):
        calls.append(cmd)
        auth = codex_login.Path(env["CODEX_HOME"]) / "auth.json"
        data = json.loads(auth.read_text(encoding="utf-8"))
        # The access token handed to codex must already be expired, or 0.166 wouldn't refresh.
        assert codex_login._jwt_claims(data["tokens"]["access_token"])["exp"] < time.time()
        if rotate:
            data["tokens"] = {"access_token": jwt(datetime.now(timezone.utc) + timedelta(days=10)),
                              "id_token": "y", "refresh_token": "rt-2"}
            auth.write_text(json.dumps(data), encoding="utf-8")
        if delete:
            auth.unlink()
        return rc, "OK", ""

    monkeypatch.setattr(codex_login, "run", run)
    return calls


@pytest.mark.parametrize("rc", [0, 1])
def test_refresh_succeeds_when_the_refresh_token_rotated(tmp_path, monkeypatch, rc):
    restore(auth_json(), tmp_path, NOW)
    calls = fake_codex(monkeypatch, rotate=True, rc=rc)
    refresh(tmp_path)
    assert calls[0][:2] == ["codex", "exec"]
    assert json.loads((tmp_path / "auth.json").read_text(encoding="utf-8"))["tokens"]["refresh_token"] == "rt-2"


@pytest.mark.parametrize("rc", [127, 1, 0])
def test_unrotated_refresh_fails_and_leaves_the_stored_login_for_the_save_step(tmp_path, monkeypatch, rc):
    secret = auth_json()
    restore(secret, tmp_path, NOW)
    fake_codex(monkeypatch, rotate=False, rc=rc)
    with pytest.raises(LoginError, match="kept unchanged.*If that run fails the same way"):
        refresh(tmp_path)
    assert (tmp_path / "auth.json").read_text(encoding="utf-8") == secret
    calls = fake_gh(monkeypatch, [])
    save(tmp_path, "o/r")  # the always() save after the failed refresh
    assert calls == []


def test_refresh_that_loses_the_login_says_it_may_be_spent(tmp_path, monkeypatch):
    restore(auth_json(), tmp_path, NOW)
    fake_codex(monkeypatch, rotate=False, rc=1, delete=True)
    with pytest.raises(LoginError, match="may be spent") as e:
        refresh(tmp_path)
    assert "OK" not in str(e.value)  # codex's output, which may hold tokens no file shows to mask
    with pytest.raises(LoginError, match="No readable auth.json"):
        save(tmp_path, "o/r")


def test_a_failed_refresh_masks_the_login_before_its_error_shows_codex_output(tmp_path, monkeypatch, capsys):
    restore(auth_json(), tmp_path, NOW)
    capsys.readouterr()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    fake_codex(monkeypatch, rotate=False, rc=1)
    with pytest.raises(LoginError):
        refresh(tmp_path)
    assert "::add-mask::rt-1" in capsys.readouterr().out.splitlines()


def test_refresh_masks_the_new_tokens_in_ci(tmp_path, monkeypatch, capsys):
    restore(auth_json(), tmp_path, NOW)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    fake_codex(monkeypatch, rotate=True)
    refresh(tmp_path)
    assert "::add-mask::rt-2" in capsys.readouterr().out.splitlines()


def fake_gh(monkeypatch, results):
    calls = []

    def run(cmd, cwd=None, timeout=3600, input=None, env=None):
        calls.append((cmd, input))
        return results.pop(0)

    monkeypatch.setattr(codex_login, "run", run)
    monkeypatch.setattr(codex_login.time, "sleep", lambda s: None)
    return calls


@pytest.mark.parametrize("secret", [
    auth_json(),
    auth_json().replace(", ", ",\r\n") + "\r\n",
    json.dumps(json.loads(auth_json()), separators=(",", ":")),  # as save and upload store it
    codex_login.BOM + auth_json(),
])
def test_save_skips_an_unchanged_login(tmp_path, monkeypatch, secret):
    restore(secret, tmp_path, NOW)
    calls = fake_gh(monkeypatch, [])
    save(tmp_path, "o/r")
    assert calls == []


def test_probe_writes_only_the_probe_secret(tmp_path, monkeypatch):
    restore(auth_json(), tmp_path, NOW)
    calls = fake_gh(monkeypatch, [(1, "", "HTTP 502"), (0, "", "")])
    probe("o/r", ["factory-github"])
    assert [c[0][3] for c in calls] == ["CODEX_SAVE_PROBE"] * 2
    assert all("rt-1" not in c[1] for c in calls)


def test_probe_failure_says_the_login_is_still_good(monkeypatch):
    fake_gh(monkeypatch, [(1, "", "HTTP 401")] * 3)
    with pytest.raises(LoginError, match="still good"):
        probe("o/r", ["factory-github"])


def test_probe_checks_every_environment_the_save_writes(monkeypatch):
    calls = fake_gh(monkeypatch, [(0, "", ""), (1, "", "HTTP 403"), (1, "", "x"), (1, "", "x")])
    with pytest.raises(LoginError, match="factory-ai environment"):
        probe("o/r", ["factory-github", "factory-ai"])
    assert [c[0][5] for c in calls] == ["factory-github"] + ["factory-ai"] * 3


def test_save_copies_the_login_on_every_run_and_writes_the_main_one_only_when_changed(tmp_path, monkeypatch):
    restore(auth_json(), tmp_path, NOW, "factory-github")
    calls = fake_gh(monkeypatch, [(0, "", "")])
    save(tmp_path, "o/r", "factory-github", ("factory-ai",))
    assert [c[0][5] for c in calls] == ["factory-ai"]
    (tmp_path / "auth.json").write_text(auth_json(refresh_token="rt-2"), encoding="utf-8")
    calls = fake_gh(monkeypatch, [(0, "", ""), (0, "", "")])
    save(tmp_path, "o/r", "factory-github", ("factory-ai",))
    assert [c[0][5] for c in calls] == ["factory-github", "factory-ai"]  # the one that matters first
    assert all("rt-2" in json.loads(c[1])["tokens"]["refresh_token"] for c in calls)


def test_a_failed_copy_fails_the_save_after_the_main_login_is_saved(tmp_path, monkeypatch):
    restore(auth_json(), tmp_path, NOW, "factory-github")
    (tmp_path / "auth.json").write_text(auth_json(refresh_token="rt-2"), encoding="utf-8")
    calls = fake_gh(monkeypatch, [(0, "", "")] + [(1, "", "HTTP 403")] * 3)
    with pytest.raises(LoginError, match="factory-github holds the current one"):
        save(tmp_path, "o/r", "factory-github", ("factory-ai",))
    assert calls[0][0][5] == "factory-github"


def test_main_passes_the_environments_to_save(tmp_path, monkeypatch):
    restore(auth_json(), tmp_path, NOW, "factory-github")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    calls = fake_gh(monkeypatch, [(0, "", "")])
    assert codex_login.main(["--env", "factory-github", "save", "--copy", "factory-ai"]) == 0
    assert [c[0][5] for c in calls] == ["factory-ai"]


@pytest.mark.parametrize("argv", [
    ["--env", "save"],                       # the value missing: "save" read as the name, no command left
    ["save", "--env"],
    ["save", "--copy", "a b"],
    ["save", "--env", "x", "--copy", "x"],   # a copy of the login over itself
])
def test_main_refuses_malformed_environment_options(monkeypatch, argv):
    calls = fake_gh(monkeypatch, [])
    assert codex_login.main(argv) == 2
    assert calls == []


def test_save_writes_a_changed_login_to_the_environment_secret_once(tmp_path, monkeypatch):
    restore(auth_json(), tmp_path, NOW)
    new = json.dumps(json.loads(auth_json(refresh_token="rt-2")), indent=2)  # codex writes it indented
    (tmp_path / "auth.json").write_text(new, encoding="utf-8")
    calls = fake_gh(monkeypatch, [(1, "", "HTTP 502"), (0, "", "")])
    save(tmp_path, "o/r")
    cmd, uploaded = calls[-1]
    assert cmd == ["gh", "secret", "set", "CODEX_AUTH_JSON", "--env", "factory-github", "-R", "o/r"]
    assert "\n" not in uploaded and json.loads(uploaded) == json.loads(new)
    assert len(calls) == 2
    save(tmp_path, "o/r")  # the second save step of the same job has nothing left to write
    assert len(calls) == 2


def test_upload_writes_a_new_login_as_one_line(tmp_path, monkeypatch):
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps(json.loads(auth_json()), indent=2), encoding="utf-8")
    calls = fake_gh(monkeypatch, [(0, "", "")])
    assert codex_login.main(["upload", str(auth), "o/r"]) == 0
    (cmd, uploaded), = calls
    assert cmd[3] == "CODEX_AUTH_JSON" and cmd[-1] == "o/r"
    assert "\n" not in uploaded and json.loads(uploaded) == json.loads(auth_json())


def test_upload_refuses_a_broken_login(tmp_path, monkeypatch):
    auth = tmp_path / "auth.json"
    auth.write_text(auth_json(mode="apikey"), encoding="utf-8")
    calls = fake_gh(monkeypatch, [])
    assert codex_login.main(["upload", str(auth), "o/r"]) == 1
    assert calls == []


def test_restore_drops_a_byte_order_mark(tmp_path):
    restore(codex_login.BOM + auth_json(), tmp_path, NOW)
    assert (tmp_path / "auth.json").read_bytes() == auth_json().encode()


def test_upload_failure_names_no_path_or_content(tmp_path, monkeypatch, capsys):
    auth = tmp_path / "auth.json"
    auth.write_text(auth_json(), encoding="utf-8")
    fake_gh(monkeypatch, [(1, "", "HTTP 403")] * 3)
    assert codex_login.main(["upload", str(auth), "o/r"]) == 1
    out = capsys.readouterr()
    assert "HTTP 403" in out.err and "rt-1" not in out.out + out.err


@pytest.mark.parametrize("args", [
    [auth_json(), "o/r"],  # the login pasted in place of its path
    ["auth.json", ""],     # an unset shell variable for the repo
])
def test_upload_rejects_bad_operands_without_echoing_them(monkeypatch, capsys, args):
    calls = fake_gh(monkeypatch, [])
    assert codex_login.main(["upload", *args]) == 1
    out = capsys.readouterr()
    assert calls == [] and "rt-1" not in out.out + out.err


def test_save_fails_loudly_when_every_attempt_fails(tmp_path, monkeypatch):
    restore(auth_json(), tmp_path, NOW)
    (tmp_path / "auth.json").write_text(auth_json(refresh_token="rt-2"), encoding="utf-8")
    fake_gh(monkeypatch, [(1, "", "403")] * 3)
    with pytest.raises(LoginError, match="now spent"):
        save(tmp_path, "o/r")


def test_save_never_writes_back_a_broken_login(tmp_path, monkeypatch):
    restore(auth_json(), tmp_path, NOW)
    (tmp_path / "auth.json").write_text(auth_json(mode="apikey"), encoding="utf-8")
    calls = fake_gh(monkeypatch, [])
    with pytest.raises(LoginError):
        save(tmp_path, "o/r")
    assert calls == []


def test_main_restore_writes_due_to_github_output(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("CODEX_AUTH_JSON", auth_json(datetime.now(timezone.utc) + timedelta(hours=1)))
    assert codex_login.main(["restore"]) == 0
    assert out.read_text(encoding="utf-8") == "due=true\n"


def test_main_reports_a_login_error_as_a_workflow_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_AUTH_JSON", "")
    assert codex_login.main(["restore"]) == 1
    assert capsys.readouterr().out.startswith("::error::The CODEX_AUTH_JSON secret is empty.")
