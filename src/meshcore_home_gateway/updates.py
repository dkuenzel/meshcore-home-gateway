"""The daily update check (ADR 0039): the newest release of the gateway and its `release.json`.

Run by its own timer unit as `update check`, never by the service: the service that faces the
mesh gets no reach into the internet. The check fetches the list of releases from GitHub's API
and the chosen release's `release.json` asset, over HTTPS with the system's certificates, each
bounded in size and time, and sends nothing but a `User-Agent`. The file is shown, never
executed: it is checked against its schema here, and the service words it in the household's
language. The result goes to `update/` in the state directory, each file replaced atomically: the
last good `release.json`, and `checked.json` with when the check ran and how it failed.
"""

from __future__ import annotations

import json
import os
import re
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from meshcore_home_gateway import __version__
from meshcore_home_gateway.core.settings import Effect
from meshcore_home_gateway.units import DIRECTORY

REPOSITORY: Final = "dkuenzel/meshcore-home-gateway"
RELEASES_URL: Final = f"https://api.github.com/repos/{REPOSITORY}/releases"
ASSET: Final = "release.json"
ASSET_PREFIX: Final = f"https://github.com/{REPOSITORY}/releases/download/"
LIST_LIMIT: Final = 256 * 1024
RELEASE_LIMIT: Final = 64 * 1024
TIMEOUT_S: Final = 30.0
MAX_ENTRIES: Final = 64
KINDS: Final = frozenset({"default", "recommendation"})

_VERSION = re.compile(r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:(a|b|rc)(\d{1,4}))?")
_KEY = re.compile(r"[a-z_]{1,40}(?:\.[a-z_]{1,40}){1,3}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SERIES = re.compile(r"\d{4}\.\d{1,2}")
_STAGES: Final = {"a": 0, "b": 1, "rc": 2, None: 3}  # a release after its pre-releases

Fetch = Callable[[str, int], bytes]  # a URL and the most bytes taken; FetchError on failure


class FetchError(Exception):
    """A fetch that failed; its message is the error's code for `checked.json`."""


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


def newest(releases: object, installed: str) -> Mapping[str, Any] | None:
    """The newest release that is not a draft; a pre-release only while a pre-release is
    installed, so that only those who test pre-releases hear of the next one."""
    testing = (version_key(installed) or (0, 0, 0, 3, 0))[3] < _STAGES[None]
    best: tuple[tuple[int, int, int, int, int], Mapping[str, Any]] | None = None
    for entry in releases if isinstance(releases, list) else []:
        if not isinstance(entry, dict) or entry.get("draft") is not False:
            continue
        tag = entry.get("tag_name")
        key = version_key(tag[1:]) if isinstance(tag, str) and tag.startswith("v") else None
        if key is None or (entry.get("prerelease") is not False and not testing):
            continue
        if best is None or key > best[0]:
            best = (key, entry)
    return best[1] if best else None


def _asset_url(entry: Mapping[str, Any]) -> str | None:
    """The release's `release.json`, only from this repository's own downloads."""
    tag = entry["tag_name"]
    for asset in entry.get("assets") or []:
        url = asset.get("browser_download_url") if isinstance(asset, dict) else None
        if asset.get("name") == ASSET and url == f"{ASSET_PREFIX}{tag}/{ASSET}":
            return str(url)
    return None


def https_fetch(*, context: ssl.SSLContext | None = None, timeout_s: float = TIMEOUT_S) -> Fetch:
    """GET over HTTPS with the system's certificates (or `context`), at most `limit` bytes."""
    tls = context or ssl.create_default_context()
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls))

    def fetch(url: str, limit: int) -> bytes:
        if not url.startswith("https://"):
            raise FetchError("invalid")
        request = urllib.request.Request(  # noqa: S310 - https only, checked above
            url,
            headers={
                "User-Agent": f"meshcore-home-gateway/{__version__}",
                "Accept": "application/vnd.github+json, application/json",
            },
        )
        try:
            with opener.open(request, timeout=timeout_s) as answer:
                body: bytes = answer.read(limit + 1)
        except urllib.error.HTTPError as exc:
            raise FetchError(f"http_{exc.code}") from exc
        except (OSError, ValueError) as exc:  # URLError, a timeout, TLS
            raise FetchError("network") from exc
        if len(body) > limit:
            raise FetchError("too_large")
        return body

    return fetch


def _write(path: Path, document: object) -> None:
    """Replace `path` atomically: a file of its own beside it, synced, then renamed over it."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(document, file, sort_keys=True)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _fetch_release(installed: str, fetch: Fetch) -> Release:
    try:
        releases = json.loads(fetch(RELEASES_URL, LIST_LIMIT))
    except ValueError as exc:
        raise FetchError("invalid") from exc
    entry = newest(releases, installed)
    if entry is None:
        raise FetchError("no_release")
    url = _asset_url(entry)
    if url is None:
        raise FetchError("no_asset")
    try:
        release = parse_release(json.loads(fetch(url, RELEASE_LIMIT)))
    except ValueError as exc:
        raise FetchError("invalid") from exc
    if release is None or f"v{release.version}" != entry["tag_name"]:
        raise FetchError("invalid")
    return release


def check(state_dir: Path, installed: str, fetch: Fetch, *, now: float | None = None) -> str | None:
    """Fetch the newest release's `release.json` into `update/`; the error's code, or None. A
    failed check keeps the last good file; `checked.json` says when and how it went."""
    directory = state_dir / DIRECTORY
    directory.mkdir(mode=0o700, exist_ok=True)
    error = None
    try:
        _write(directory / ASSET, as_document(_fetch_release(installed, fetch)))
    except FetchError as exc:
        error = str(exc)
    at = datetime.fromtimestamp(time.time() if now is None else now, UTC)
    _write(directory / "checked.json", {"checked_at": at.isoformat(), "error": error})
    return error
