import pytest


@pytest.fixture
def bare_github(tmp_path, monkeypatch):
    """Only this fixture's bare repository stands in for GitHub."""
    from pathlib import Path
    from factory import repo_ops
    parse = repo_ops.github_repo
    remote = tmp_path / "remote.git"
    monkeypatch.setattr(repo_ops, "github_repo",
                        lambda url: "example/plugin" if Path(url) == remote else parse(url))


@pytest.fixture
def plugin_cwd(tmp_path, monkeypatch):
    """Tests passing --repo . must not depend on the factory checkout's remotes."""
    from factory.repo_ops import sh
    monkeypatch.chdir(tmp_path)
    sh(["git", "init", "-q"], check=True)
    sh(["git", "remote", "add", "origin", "https://github.com/example/plugin.git"], check=True)


@pytest.fixture(autouse=True)
def no_release_feed(monkeypatch):
    """detect_target checks a given release build against the feed; tests of that set their own."""
    from factory import nodes
    monkeypatch.setattr(nodes, "release_version", lambda product, build: None)


@pytest.fixture(autouse=True)
def no_gh_target(monkeypatch):
    """An exported GH_REPO or GH_HOST would interfere with tests that don't set their own."""
    monkeypatch.delenv("GH_REPO", raising=False)
    monkeypatch.delenv("GH_HOST", raising=False)


@pytest.fixture(autouse=True)
def no_ci_run(monkeypatch):
    """GitHub sets these on CI, and a PR's provenance records them; tests of that set their own."""
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)


@pytest.fixture(autouse=True)
def no_real_agents(monkeypatch, tmp_path_factory):
    """A test that misses a patch must not start the real claude or codex: one left on the old
    agents.sh patch ran `claude -p` on the maintainer's login until killed (2026-11-27). The stub's
    failure alone can read as "no changes", so reaching it fails the test."""
    import os
    from factory import providers, selfeval
    # run.main installs resolved settings in the process for the graph. Undo them
    # even when a variable was absent before the test.
    for key in (*providers.ROLES, providers.ORCHESTRATOR, selfeval.SETTING):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
    monkeypatch.setenv("FACTORY_CLAUDE_AVAILABLE", "true")
    stubs = tmp_path_factory.getbasetemp() / "agent-stubs"
    if not stubs.exists():
        stubs.mkdir()
        for name in ("claude", "codex"):
            (stubs / f"{name}.cmd").write_text(f'@echo {name}> "%AGENT_STUB_MARKER%"\r\n@exit /b 97\r\n')
            posix = stubs / name
            posix.write_text(f'#!/bin/sh\necho {name} > "$AGENT_STUB_MARKER"\nexit 97\n')
            posix.chmod(0o755)
    marker = tmp_path_factory.mktemp("agent-stub") / "reached"
    monkeypatch.setenv("AGENT_STUB_MARKER", str(marker))
    monkeypatch.setenv("PATH", f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.delenv("FACTORY_AGENT_RETRY", raising=False)  # a developer's would change fix's spec
    yield
    if marker.exists():
        pytest.fail(f"the test started the {marker.read_text().strip()} CLI stub; patch the agent call")


@pytest.fixture(autouse=True)
def no_quota_probes(monkeypatch):
    """fix and review read the quota first, which would start claude or codex: unknown here.
    test_quota tests the probes through their module-level functions, saved before this patch."""
    from factory import quota
    monkeypatch.setattr(quota, "claude_quota", lambda: quota.Quota())
    monkeypatch.setattr(quota, "codex_quota", lambda *a: quota.Quota())


@pytest.fixture(autouse=True)
def no_real_transcripts(monkeypatch, tmp_path_factory):
    """fix looks up the coder's session transcripts: never the maintainer's ~/.claude or ~/.codex, and
    never a copy into a CI artifact directory the test run inherited."""
    home = tmp_path_factory.mktemp("agent-home")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / "codex"))
    monkeypatch.delenv("FACTORY_TRANSCRIPTS", raising=False)
    monkeypatch.delenv("FACTORY_JOB_DEADLINE", raising=False)  # a CI job's clock would limit the tests


@pytest.fixture(autouse=True)
def no_platform_sources(monkeypatch):
    """Graph tests must not download ~190 MB sources jars; tests of the download set their own value."""
    monkeypatch.setenv("FACTORY_PLATFORM_SOURCES", "none")
