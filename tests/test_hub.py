import json

import pytest

from factory import hub
from factory.hub import HubError, matrix, notify, plugins

LIST = "plugins:\n  - repo: some-owner/plugin.one\n  - repo: some-owner/plugin_two\n"


def test_plugins_gives_each_repo_an_artifact_key():
    assert plugins(LIST) == [
        {"repo": "some-owner/plugin.one", "owner": "some-owner", "name": "plugin.one", "key": "some-owner__plugin.one"},
        {"repo": "some-owner/plugin_two", "owner": "some-owner", "name": "plugin_two", "key": "some-owner__plugin_two"},
    ]


@pytest.mark.parametrize("text, message", [
    ("", "one key, plugins"),
    ("plugins: []\n", "non-empty"),
    ("plugins:\n  - repo: o/r\nother: 1\n", "one key, plugins"),
    ("plugins:\n  - repo: o/r\n    branch: x\n", "only `repo"),
    ("plugins:\n  - o/r\n", "only `repo"),
    ("plugins:\n  - repo: 12\n", "only `repo"),
    ("plugins:\n  - repo: o/r/x\n", "not an owner/name"),
    ("plugins:\n  - repo: -o/r\n", "not an owner/name"),
    ("plugins:\n  - repo: o/..\n", "not an owner/name"),
    ("plugins:\n  - repo: 'o/r x'\n", "not an owner/name"),
    ("plugins:\n  - repo: o/r\n  - repo: O/R\n", "listed twice"),
    ("plugins: [", "valid YAML"),
])
def test_plugins_refuses_anything_but_a_list_of_repos(text, message):
    with pytest.raises(HubError, match=message):
        plugins(text)


def test_matrix_runs_one_plugin_when_asked():
    assert [e["repo"] for e in matrix(LIST, "Some-Owner/Plugin.One")["include"]] == ["some-owner/plugin.one"]
    with pytest.raises(HubError, match="names no repository"):
        matrix(LIST, "some-owner/other")


def test_main_writes_the_matrix_to_github_output(tmp_path, monkeypatch):
    (tmp_path / "plugins.yml").write_text(LIST, encoding="utf-8")
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert hub.main(["matrix", str(tmp_path / "plugins.yml")]) == 0
    key, value = out.read_text(encoding="utf-8").rstrip("\n").split("=", 1)
    assert key == "matrix" and len(json.loads(value)["include"]) == 2


def test_main_reports_a_bad_list_as_a_workflow_error(tmp_path, capsys):
    (tmp_path / "plugins.yml").write_text("plugins: []\n", encoding="utf-8")
    assert hub.main(["matrix", str(tmp_path / "plugins.yml")]) == 1
    assert capsys.readouterr().out.startswith("::error::")


def fake_gh(monkeypatch, rc=0):
    calls = []
    monkeypatch.setattr(hub, "run", lambda cmd, timeout=3600: calls.append(cmd) or (rc, "", "boom"))
    return calls


def test_notify_mentions_the_owner_on_the_pr(monkeypatch):
    calls = fake_gh(monkeypatch)
    notify("o/r", "pr_opened", "https://github.com/o/r/pull/12")
    assert calls == [["gh", "api", "repos/o/r/issues/12/comments", "-f",
                      "body=@o the factory opened this PR for your review.", "--silent"]]


def test_notify_takes_the_pr_url_in_the_repositorys_own_case(monkeypatch):
    calls = fake_gh(monkeypatch)
    notify("o/plugin", "paused", "https://github.com/O/Plugin/pull/3")
    assert calls[0][2] == "repos/o/plugin/issues/3/comments"


def test_notify_stays_quiet_on_a_second_pause(monkeypatch):
    calls = fake_gh(monkeypatch)
    notify("o/r", "still_paused", "https://github.com/o/r/pull/12")
    assert calls == []


@pytest.mark.parametrize("repo, status, url", [
    ("o/r", "pr_opened", "https://github.com/o/other/pull/12"),   # another repo's PR
    ("o/r", "pr_opened", "https://github.com/o/r/pull/12/files"),
    ("o/r", "pr_opened", "https://github.com/o/r/pull/12\n"),
    ("o/r", "publish_refused", "https://github.com/o/r/pull/12"),
    ("", "pr_opened", "https://github.com//pull/12"),
])
def test_notify_refuses_unexpected_values(monkeypatch, repo, status, url):
    calls = fake_gh(monkeypatch)
    with pytest.raises(HubError):
        notify(repo, status, url)
    assert calls == []


def test_notify_failure_is_an_error(monkeypatch):
    fake_gh(monkeypatch, rc=1)
    with pytest.raises(HubError, match="couldn't comment"):
        notify("o/r", "paused", "https://github.com/o/r/pull/3")
