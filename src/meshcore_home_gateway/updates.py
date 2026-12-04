"""The daily update check (ADR 0039): the newest release of the gateway and its `release.json`.

Run by its own timer unit as `update check`, never by the service: the service that faces the
mesh gets no reach into the internet, and imports nothing of this module. The check asks GitHub's
API for the latest release, or while a pre-release is installed for the newest releases, and
fetches the chosen release's `release.json` asset, over HTTPS with the system's certificates,
each bounded in size and time, and sends nothing but a `User-Agent`.
The file is shown, never executed: it is checked against its schema (`core.release`), and the
service words it in the household's language. The result goes to `update/` in the state
directory, each file replaced atomically: the last good `release.json`, and `checked.json` with
when the check ran and how it failed.
"""

from __future__ import annotations

import json
import os
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from meshcore_home_gateway import __version__
from meshcore_home_gateway.core.release import (
    ASSET,
    REPOSITORY,
    Release,
    as_document,
    parse_release,
    testing,
    version_key,
)
from meshcore_home_gateway.units import DIRECTORY

API: Final = f"https://api.github.com/repos/{REPOSITORY}/releases"
PER_PAGE: Final = 10  # the newest releases, which an installed pre-release asks for
LATEST_URL: Final = f"{API}/latest"  # the newest full release, never a pre-release or a draft
RELEASES_URL: Final = f"{API}?per_page={PER_PAGE}"
ASSET_PREFIX: Final = f"https://github.com/{REPOSITORY}/releases/download/"
# GitHub describes each release with its notes and every asset with its uploader: about 24 KB a
# release, the largest 57 KB, the newest ten 236 KB on 2026-12-04 (ADR 0039, amended). Each bound
# is four times that; Python reads GitHub's answers within the unit's MemoryMax=64M
LATEST_LIMIT: Final = 256 * 1024
LIST_LIMIT: Final = 1024 * 1024
RELEASE_LIMIT: Final = 64 * 1024
TIMEOUT_S: Final = 30.0

Fetch = Callable[[str, int], bytes]  # a URL and the most bytes taken; FetchError on failure


class FetchError(Exception):
    """A fetch that failed; its message is the error's code for `checked.json`."""


def newest(releases: object, installed: str) -> Mapping[str, Any] | None:
    """The newest release that is not a draft; a pre-release only while a pre-release is
    installed, so that only those who test pre-releases hear of the next one."""
    offered = testing(installed)
    best: tuple[tuple[int, int, int, int, int], Mapping[str, Any]] | None = None
    for entry in releases if isinstance(releases, list) else []:
        if not isinstance(entry, dict) or entry.get("draft") is not False:
            continue
        tag = entry.get("tag_name")
        key = version_key(tag[1:]) if isinstance(tag, str) and tag.startswith("v") else None
        if key is None or (entry.get("prerelease") is not False and not offered):
            continue
        if best is None or key > best[0]:
            best = (key, entry)
    return best[1] if best else None


def _asset_url(entry: Mapping[str, Any]) -> str | None:
    """The release's `release.json`, only from this repository's own downloads."""
    tag, assets = entry["tag_name"], entry.get("assets")
    for asset in assets if isinstance(assets, list) else []:
        if not isinstance(asset, dict):
            continue
        url = asset.get("browser_download_url")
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


def _json(data: bytes) -> object:
    """An answer's JSON; FetchError("invalid") for none, or for one nested deeper than Python
    reads (RecursionError), which fits in each bound."""
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise FetchError("invalid") from exc


def _releases(installed: str, fetch: Fetch) -> object:
    """What GitHub's API lists for the installed version: for a release, the latest release,
    which GitHub never makes a pre-release or a draft; for a pre-release, whose next one may be
    a pre-release, the newest releases, a page of `PER_PAGE`."""
    if testing(installed):
        return _json(fetch(RELEASES_URL, LIST_LIMIT))
    return [_json(fetch(LATEST_URL, LATEST_LIMIT))]


def _fetch_release(installed: str, fetch: Fetch) -> Release:
    entry = newest(_releases(installed, fetch), installed)
    if entry is None:
        raise FetchError("no_release")
    url = _asset_url(entry)
    if url is None:
        raise FetchError("no_asset")
    release = parse_release(_json(fetch(url, RELEASE_LIMIT)))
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
