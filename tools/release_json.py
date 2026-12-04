"""`release.json`, an asset of each release (ADR 0039): what the update to this version will ask,
for the update check of the versions before it. Codes and numbers only, from the settings
registry, the broker ACL table, the dashboard's Home Assistant, the firmware codes the gateway
takes contact requests from and the changelog's links to this repository's security advisories.
`python3 tools/release_json.py X.Y.Z` prints it; `make release` writes it before SHA256SUMS."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from meshcore_home_gateway.core import settings  # noqa: E402
from meshcore_home_gateway.core.profile import TESTED_FIRMWARE  # noqa: E402
from meshcore_home_gateway.core.release import (  # noqa: E402
    HOME_ASSISTANT,
    REPOSITORY,
    parse_release,
    version_key,
)
from meshcore_home_gateway.core.settings import FIRST, SAME, Effect  # noqa: E402
from meshcore_home_gateway.mqtt.topics import Topics, home_assistant_acl  # noqa: E402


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


CHANGELOG = ROOT / "CHANGELOG.md"
SECTION = re.compile(r"^## \[([^\]]+)\]", re.MULTILINE)  # ## [2.2.1] - 2026-12-01
# the link of one of this repository's advisories, never another project's, which a section may
# cite: https://github.com/OWNER/REPO/security/advisories/GHSA-xxxx-xxxx-xxxx
ADVISORY = re.compile(
    rf"https://github\.com/{re.escape(REPOSITORY)}/security/advisories/"
    r"GHSA(?:-[23456789cfghjmpqrvwx]{4}){3}\b"
)


def security_since(changelog: str, version: str) -> list[str]:
    """The versions up to `version` whose changelog section links a security advisory of this
    repository, as SECURITY.md has the release that ships a fix do; *Unreleased* is no
    version."""
    parts = SECTION.split(changelog)[1:]  # name, section, name, section, …
    up_to = version_key(version)
    found = [
        name
        for name, section in zip(parts[::2], parts[1::2], strict=True)
        if (key := version_key(name)) is not None
        and up_to is not None
        and key <= up_to
        and ADVISORY.search(section)
    ]
    return sorted(found, key=lambda name: version_key(name) or (0, 0, 0, 0, 0))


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
        "firmware_codes": sorted(TESTED_FIRMWARE),
        "security_since": security_since(CHANGELOG.read_text(encoding="utf-8"), version),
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
