import pytest


@pytest.fixture(autouse=True)
def no_platform_sources(monkeypatch):
    """Graph tests must not download ~190 MB sources jars; tests of the download set their own value."""
    monkeypatch.setenv("FACTORY_PLATFORM_SOURCES", "none")
