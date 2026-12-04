"""`release.json` (ADR 0039): what a release says of itself to the versions before it, codes
and numbers only, and what it means for the installed version. The daily check fetches it
(`updates`); the service reads what the check wrote and shows it (`update_notice`). Both check
it against the schema here, so the service never imports the module that reaches the internet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final

from meshcore_home_gateway.core.settings import ASKS_AGAIN, Effect, prerelease, version

REPOSITORY: Final = "dkuenzel/meshcore-home-gateway"
ASSET: Final = "release.json"
MAX_ENTRIES: Final = 64
KINDS: Final = frozenset({"default", "recommendation"})

_VERSION = re.compile(r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:(a|b|rc)(\d{1,4}))?")
_KEY = re.compile(r"[a-z_]{1,40}(?:\.[a-z_]{1,40}){1,3}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SERIES = re.compile(r"\d{4}\.\d{1,2}")
_STAGES: Final = {"a": 0, "b": 1, "rc": 2, None: 3}  # a release after its pre-releases


@dataclass(frozen=True, slots=True)
class Release:
    """`release.json` as its schema allows it (ADR 0039): codes and numbers only."""

    version: str
    prerelease: bool
    published: str
    settings: tuple[tuple[str, str, str, str], ...]  # key, since, kind, effect
    acl_since: tuple[str, ...]
    dashboard: bool
    home_assistant: str
    firmware_tested: tuple[str, ...]


def version_key(text: str) -> tuple[int, int, int, int, int] | None:
    """X.Y.Z with an optional aN, bN or rcN, ordered as releases follow each other."""
    match = _VERSION.fullmatch(text)
    if match is None:
        return None
    major, minor, patch, stage, number = match.groups()
    return int(major), int(minor), int(patch), _STAGES[stage], int(number or 0)


def _versions(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list) or len(value) > MAX_ENTRIES:
        return None
    if not all(isinstance(v, str) and version_key(v) is not None for v in value):
        return None
    return tuple(value)


def _setting(entry: object) -> tuple[str, str, str, str] | None:
    if not isinstance(entry, dict) or set(entry) != {"key", "since", "kind", "effect"}:
        return None
    key, since, kind, effect = (entry[k] for k in ("key", "since", "kind", "effect"))
    if not (isinstance(key, str) and _KEY.fullmatch(key)):
        return None
    if not (isinstance(since, str) and version_key(since) is not None):
        return None
    if not (isinstance(kind, str) and isinstance(effect, str)):
        return None
    if kind not in KINDS or effect not in {e.value for e in Effect}:
        return None
    return key, since, kind, effect


def _text(value: object, pattern: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def parse_release(document: object) -> Release | None:
    """The release of a `release.json`, or None for anything its schema does not allow."""
    fields = {"version", "prerelease", "published", "settings", "acl_since", "dashboard"}
    if not isinstance(document, dict) or not fields | {"home_assistant", "firmware_tested"} <= set(
        document
    ):
        return None
    raw = document["settings"]
    settings = (
        [_setting(entry) for entry in raw]
        if isinstance(raw, list) and len(raw) <= MAX_ENTRIES
        else [None]
    )
    release = Release(
        _text(document["version"], _VERSION) or "",
        document["prerelease"],
        _text(document["published"], _DATE) or "",
        tuple(s for s in settings if s is not None),
        _versions(document["acl_since"]) or (),
        document["dashboard"],
        _text(document["home_assistant"], _SERIES) or "",
        _versions(document["firmware_tested"]) or (),
    )
    valid = (
        all((release.version, release.published, release.home_assistant))
        and isinstance(release.prerelease, bool)
        and isinstance(release.dashboard, bool)
        and None not in settings
        and _versions(document["acl_since"]) is not None
        and _versions(document["firmware_tested"]) is not None
    )
    return release if valid else None


def as_document(release: Release) -> dict[str, Any]:
    """The release as `release.json` writes it."""
    return {
        "version": release.version,
        "prerelease": release.prerelease,
        "published": release.published,
        "settings": [
            {"key": k, "since": s, "kind": kind, "effect": e} for k, s, kind, e in release.settings
        ],
        "acl_since": list(release.acl_since),
        "dashboard": release.dashboard,
        "home_assistant": release.home_assistant,
        "firmware_tested": list(release.firmware_tested),
    }


def testing(installed: str) -> bool:
    """Whether a pre-release is installed: only then is a pre-release offered."""
    return (version_key(installed) or (0, 0, 0, _STAGES[None], 0))[3] < _STAGES[None]


def is_update(release: Release, installed: str) -> bool:
    """Whether the release comes after the installed version and is offered to it."""
    new, old = version_key(release.version), version_key(installed)
    if new is None or old is None or new <= old:
        return False
    return not release.prerelease or testing(installed)


def _later(since: str, installed: str, effect: str) -> bool:
    """As the review counts it (`settings.changed_after`): after the installed version, and
    from an installed pre-release of that release again when the change grants or widens."""
    after, entry = version(installed), version(since)
    return entry > after or (prerelease(installed) and entry == after and effect in ASKS_AGAIN)


def questions(release: Release, installed: str) -> int:
    """How many new settings the update's review may ask about (ADR 0036): each key with a
    changed default that is not neutral or a recommendation after the installed version. A
    recommendation the configuration already follows, or one kept before, is not asked; and the
    review may also ask again about an earlier recommendation the configuration differs from,
    which release.json cannot know: so this counts the new settings, not every question."""
    return len(
        {
            key
            for key, since, kind, effect in release.settings
            if _later(since, installed, effect)
            and (kind == "recommendation" or effect != Effect.NEUTRAL.value)
        }
    )


def needs_acl(release: Release, installed: str) -> bool:
    """Whether Home Assistant's broker user needs lines that came after the installed version."""
    old = version_key(installed)
    return old is not None and any(
        (new := version_key(first)) is not None and new > old for first in release.acl_since
    )
