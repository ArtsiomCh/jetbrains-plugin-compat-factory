"""Look up IDE builds in JetBrains' public release feed."""
from __future__ import annotations

import json
import urllib.request

RELEASES_URL = "https://data.services.jetbrains.com/products/releases?code={code}&type={channel}"


def _releases(product_code: str, channel: str, latest: bool) -> list[dict]:
    url = RELEASES_URL.format(code=product_code, channel=channel) + ("&latest=true" if latest else "")
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.load(resp)[product_code]


def latest_release(product_code: str = "IIU", channel: str = "release") -> tuple[str, str]:
    """Return (version, build), e.g. ("2025.3", "253.28294.334")."""
    entry = _releases(product_code, channel, latest=True)[0]
    return entry["version"], entry["build"]


def release_version(product_code: str, build: str) -> str | None:
    """The version of a release build ("263.7307.353" -> "2026.3.0.1"), or None if the feed doesn't list it."""
    return next((e["version"] for e in _releases(product_code, "release", latest=False) if e["build"] == build), None)
