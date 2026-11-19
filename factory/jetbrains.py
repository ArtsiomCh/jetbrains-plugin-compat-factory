"""Look up the latest IDE build from JetBrains' public release feed."""
from __future__ import annotations

import json
import urllib.request

RELEASES_URL = "https://data.services.jetbrains.com/products/releases?code={code}&latest=true&type={channel}"


def latest_release(product_code: str = "IIU", channel: str = "release") -> tuple[str, str]:
    """Return (version, build), e.g. ("2025.3", "253.28294.334")."""
    url = RELEASES_URL.format(code=product_code, channel=channel)
    with urllib.request.urlopen(url, timeout=30) as resp:
        data = json.load(resp)
    entry = data[product_code][0]
    return entry["version"], entry["build"]
