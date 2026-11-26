import pytest


@pytest.fixture(autouse=True)
def no_release_feed(monkeypatch):
    """detect_target checks a given release build against the feed; tests of that set their own."""
    from factory import nodes
    monkeypatch.setattr(nodes, "release_version", lambda product, build: None)


@pytest.fixture(autouse=True)
def no_platform_sources(monkeypatch):
    """Graph tests must not download ~190 MB sources jars; tests of the download set their own value."""
    monkeypatch.setenv("FACTORY_PLATFORM_SOURCES", "none")
