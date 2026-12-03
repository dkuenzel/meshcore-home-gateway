"""`release.json`, an asset of each release (ADR 0039): what the update to this version will ask,
for the update check of the versions before it. Codes and numbers only, from the settings
registry, the broker ACL table, the dashboard's Home Assistant and the firmware the tests build.
`python3 tools/release_json.py X.Y.Z` prints it; `make release` writes it before SHA256SUMS."""

from __future__ import annotations

import json
import os
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from meshcore_home_gateway.core import settings  # noqa: E402
from meshcore_home_gateway.core.release import parse_release  # noqa: E402
from meshcore_home_gateway.core.settings import FIRST, SAME, Effect  # noqa: E402
from meshcore_home_gateway.dashboard import HOME_ASSISTANT  # noqa: E402
from meshcore_home_gateway.mqtt.topics import Topics, home_assistant_acl  # noqa: E402

FIRMWARE = ROOT / "tests" / "firmware" / "sources.toml"
COMPANION = "companion-v"  # MeshCore's tag of the companion firmware


def _settings() -> list[dict[str, str]]:
    """Each changed default and each recommendation since 2.0.0, with its effect: a
    recommendation's effect as it is for an installation that kept the default before it."""
    entries = []
    for key in settings.REGISTRY:
        for i, entry in enumerate(key.defaults):
            if i > 0 or entry.before is not SAME:
                entries.append((key.key, entry.since, "default", entry.effect))
        rec = key.recommended
        if rec is not None and rec.since != FIRST:
            before = [d.value for d in key.defaults if settings.newer(rec.since, d.since)]
            effect = rec.effect_from(before[-1] if before else key.defaults[0].value)
            entries.append((key.key, rec.since, "recommendation", effect))
    return [
        {"key": k, "since": since, "kind": kind, "effect": Effect(effect).value}
        for k, since, kind, effect in entries
    ]


def _firmware() -> list[str]:
    tags = tomllib.loads(FIRMWARE.read_text(encoding="utf-8"))["meshcore"]["tags"]
    return sorted(t.removeprefix(COMPANION) for t in tags if t.startswith(COMPANION))


def release(version: str, published: float) -> dict[str, Any]:
    acl = {first for _, _, first in home_assistant_acl(Topics("base", "node"), "homeassistant")}
    document = {
        "version": version,
        "prerelease": settings.prerelease(version),
        "published": time.strftime("%Y-%m-%d", time.gmtime(published)),
        "settings": _settings(),
        "acl_since": sorted(acl, key=settings.version),
        "dashboard": True,  # made again after every release, until #169
        "home_assistant": HOME_ASSISTANT,
        "firmware_tested": _firmware(),
    }
    if parse_release(document) is None:
        raise SystemExit(f"release.json of {version} is not what its schema allows")
    return document


def main() -> None:
    version = sys.argv[1]
    published = float(os.environ.get("SOURCE_DATE_EPOCH") or time.time())
    print(json.dumps(release(version, published), indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
