"""The daily update check (ADR 0039): the newest release of the gateway and its `release.json`.

Run by its own timer unit as `update check`, never by the service: the service that faces the
mesh gets no reach into the internet, and imports nothing of this module. A release installed
fetches the `release.json` asset of GitHub's latest release, the newest full one; a pre-release
installed asks GitHub's API for the newest releases and fetches the newest one's. Over HTTPS
with the system's certificates, each bounded in size and time; of the installation it sends
nothing, its version neither (`headers`).
The file is shown, never executed: it is checked against its schema (`core.release`), and the
service words it in the household's language. The result goes to `update/` in the state
directory, each file replaced atomically: the last good `release.json`, and `checked.json` with
when the check ran, when one last succeeded and how it failed.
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
from meshcore_home_gateway.update_notice import CHECKED, read_checked

API: Final = f"https://api.github.com/repos/{REPOSITORY}/releases"
PER_PAGE: Final = 10  # the newest releases, which an installed pre-release asks for
RELEASES_URL: Final = f"{API}?per_page={PER_PAGE}"
# the file of the newest full release, never a pre-release or a draft: one request, no API
LATEST_URL: Final = f"https://github.com/{REPOSITORY}/releases/latest/download/{ASSET}"
ASSET_PREFIX: Final = f"https://github.com/{REPOSITORY}/releases/download/"
# GitHub's API describes each release with its notes and every asset with its uploader: the
# newest ten took 236 KB on 2026-12-04 (ADR 0039, amended); the bound is four times that, and
# Python reads GitHub's answers within the unit's MemoryMax=64M
LIST_LIMIT: Final = 1024 * 1024
RELEASE_LIMIT: Final = 64 * 1024
TIMEOUT_S: Final = 30.0
AGENT: Final = "meshcore-home-gateway"  # GitHub requires a User-Agent; it names no version
API_VERSION: Final = "2022-11-28"  # of GitHub's REST API, as the check reads its answers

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


def headers(url: str) -> dict[str, str]:
    """All the check sends besides the address: the program, without its version, and what it
    takes, from the API its JSON in a fixed version of the interface (ADR 0039, amended)."""
    if url.startswith(API):
        accepted = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION}
    else:
        accepted = {"Accept": "application/json"}
    return {"User-Agent": AGENT, **accepted}


def https_fetch(*, context: ssl.SSLContext | None = None, timeout_s: float = TIMEOUT_S) -> Fetch:
    """GET over HTTPS with the system's certificates (or `context`), at most `limit` bytes."""
    tls = context or ssl.create_default_context()
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls))

    def fetch(url: str, limit: int) -> bytes:
        if not url.startswith("https://"):
            raise FetchError("invalid")
        request = urllib.request.Request(url, headers=headers(url))  # noqa: S310 - https only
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


def _fetch_release(installed: str, fetch: Fetch) -> Release:
    """For a release installed, the file of GitHub's latest release, which is the same latest
    that the documented update command installs; for a pre-release, whose next version may be a
    pre-release, the file of the newest of a page of `PER_PAGE` releases, checked to be its."""
    if not testing(installed):
        latest = parse_release(_json(fetch(LATEST_URL, RELEASE_LIMIT)))
        if latest is None:
            raise FetchError("invalid")
        return latest
    entry = newest(_json(fetch(RELEASES_URL, LIST_LIMIT)), installed)
    if entry is None:
        raise FetchError("no_release")
    url = _asset_url(entry)
    if url is None:
        raise FetchError("no_asset")
    release = parse_release(_json(fetch(url, RELEASE_LIMIT)))
    if release is None or f"v{release.version}" != entry["tag_name"]:
        raise FetchError("invalid")
    return release


def check(
    state_dir: Path, installed: str, fetch: Fetch, *, now: float | None = None
) -> Release | str:
    """Fetch the newest release's `release.json` into `update/`: the release, or the error's
    code. A failed check keeps the last good file; `checked.json` says when the check ran, when
    one last succeeded and how this one failed."""
    directory = state_dir / DIRECTORY
    directory.mkdir(mode=0o700, exist_ok=True)
    found: Release | str
    try:
        found = _fetch_release(installed, fetch)
        _write(directory / ASSET, as_document(found))
    except FetchError as exc:
        found = str(exc)
    error = found if isinstance(found, str) else None
    at = datetime.fromtimestamp(time.time() if now is None else now, UTC).isoformat()
    succeeded_at = at if error is None else read_checked(state_dir)[0]
    _write(directory / CHECKED, {"checked_at": at, "succeeded_at": succeeded_at, "error": error})
    return found
