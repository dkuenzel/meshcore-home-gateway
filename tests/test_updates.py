"""The daily update check (ADR 0039): which release to show, `release.json` checked against its
schema, and the files the check leaves in the state directory for the service."""

from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import threading
import tracemalloc
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from meshcore_home_gateway import updates
from meshcore_home_gateway.cli import update as cli_update
from meshcore_home_gateway.core.release import REPOSITORY, Release, as_document, parse_release
from meshcore_home_gateway.units import CHECK_SERVICE, CHECK_UNITS
from meshcore_home_gateway.updates import FetchError

RELEASE: dict[str, Any] = {
    "version": "2.3.0",
    "prerelease": False,
    "published": "2026-12-20",
    "settings": [
        {"key": "updates.check", "since": "2.3.0", "kind": "default", "effect": "widens"},
    ],
    "acl_since": ["2.2.0"],
    "dashboard": True,
    "home_assistant": "2026.10",
    "firmware_codes": [14],
    "security_since": ["2.2.1"],
}
BASE = "https://github.com/dkuenzel/meshcore-home-gateway/releases/download"


def listed(tag: str, *, prerelease: bool = False, draft: bool = False) -> dict[str, Any]:
    url = f"{BASE}/{tag}/release.json"
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "assets": [{"name": "release.json", "browser_download_url": url}],
    }


def test_release_json_is_taken_only_as_its_schema_says() -> None:
    assert parse_release(RELEASE) == Release(
        "2.3.0",
        False,
        "2026-12-20",
        (("updates.check", "2.3.0", "default", "widens"),),
        ("2.2.0",),
        True,
        "2026.10",
        (14,),
        ("2.2.1",),
    )
    bad = [
        {**RELEASE, "version": "2.3"},
        {**RELEASE, "version": "v2.3.0"},
        {**RELEASE, "prerelease": "no"},
        {**RELEASE, "published": "20.12.2026"},
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "key": "Updates.Check"}]},
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "since": "2.3"}]},
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "effect": "<b>widens</b>"}]},
        {**RELEASE, "settings": [{k: v for k, v in RELEASE["settings"][0].items() if k != "kind"}]},
        {**RELEASE, "settings": [RELEASE["settings"][0]] * 65},
        {**RELEASE, "acl_since": ["2.2"]},
        {**RELEASE, "home_assistant": "2026.10.1"},
        {**RELEASE, "firmware_codes": ["14"]},
        {**RELEASE, "firmware_codes": [True]},
        {**RELEASE, "firmware_codes": [256]},
        {**RELEASE, "firmware_codes": [14] * 65},
        {k: v for k, v in RELEASE.items() if k != "firmware_codes"},
        {**RELEASE, "security_since": ["2.2"]},
        {k: v for k, v in RELEASE.items() if k != "security_since"},
        {k: v for k, v in RELEASE.items() if k != "dashboard"},
        [RELEASE],
    ]
    for document in bad:
        assert parse_release(document) is None, document
    assert parse_release({**RELEASE, "version": "2.3.0rc1", "prerelease": True})


def test_a_later_release_json_may_add_keys_and_codes() -> None:
    """Within a major version, release.json only adds: a key the installed version does not
    know is passed over, and a kind or effect it does not know is kept, as a code that asks
    (ADR 0039, amended). Only a missing key or a value of another form is invalid."""
    later = {
        **RELEASE,
        "settings": [
            {
                "key": "contacts.heard_nodes",
                "since": "2.4.0",
                "kind": "deprecated",
                "effect": "moves",
                "replaced_by": "contacts.nodes",
            },
        ],
        "notes": ["new"],
    }
    found = parse_release(later)
    assert found is not None
    assert found.settings == (("contacts.heard_nodes", "2.4.0", "deprecated", "moves"),)
    assert parse_release(as_document(found)) == found


def test_the_newest_release_is_shown_and_a_pre_release_only_to_who_runs_one() -> None:
    releases = [
        listed("v2.4.0a1", prerelease=True),
        listed("v2.3.1"),
        listed("v2.5.0", draft=True),
        listed("v2.3.0"),
    ]

    def tag(found: list[dict[str, Any]], installed: str) -> object:
        return (updates.newest(found, installed) or {}).get("tag_name")

    assert tag(releases, "2.3.0") == "v2.3.1"
    assert tag(releases, "2.3.0a2") == "v2.4.0a1"
    pre = [listed("v2.3.0rc1", prerelease=True), listed("v2.3.0")]
    assert tag(pre, "2.3.0a2") == "v2.3.0"  # a release comes after its pre-releases
    assert updates.newest([listed("not-a-version"), listed("v2.5.0", draft=True)], "2.3.0") is None


class Fetcher:
    def __init__(self, answers: dict[str, bytes | FetchError]) -> None:
        self.answers, self.asked = answers, list[tuple[str, int]]()

    def __call__(self, url: str, limit: int) -> bytes:
        self.asked.append((url, limit))
        answer = self.answers[url]
        if isinstance(answer, FetchError):
            raise answer
        return answer


def checked(state: Path) -> dict[str, Any]:
    result: dict[str, Any] = json.loads((state / "update" / "checked.json").read_text())
    return result


def test_a_check_keeps_the_release_and_says_when_and_how_it_went(tmp_path: Path) -> None:
    fetch = Fetcher(
        {
            updates.RELEASES_URL: json.dumps([listed("v2.3.0")]).encode(),
            f"{BASE}/v2.3.0/release.json": json.dumps(RELEASE).encode(),
        }
    )
    assert updates.check(tmp_path, "2.3.0a2", fetch, now=1_765_000_000.0) == parse_release(RELEASE)
    assert fetch.asked == [
        (updates.RELEASES_URL, updates.LIST_LIMIT),
        (f"{BASE}/v2.3.0/release.json", updates.RELEASE_LIMIT),
    ]
    kept = json.loads((tmp_path / "update" / "release.json").read_text())
    assert parse_release(kept) == parse_release(RELEASE)
    assert checked(tmp_path) == {
        "checked_at": "2025-12-06T05:46:40+00:00",
        "succeeded_at": "2025-12-06T05:46:40+00:00",
        "error": None,
    }
    assert (tmp_path / "update" / "release.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("answers", "error"),
    [
        ({updates.RELEASES_URL: FetchError("network")}, "network"),
        ({updates.RELEASES_URL: FetchError("http_403")}, "http_403"),
        ({updates.RELEASES_URL: FetchError("too_large")}, "too_large"),
        ({updates.RELEASES_URL: b"not json"}, "invalid"),
        ({updates.RELEASES_URL: json.dumps([listed("v2.5.0", draft=True)]).encode()}, "no_release"),
        (
            {updates.RELEASES_URL: json.dumps([{**listed("v2.3.0"), "assets": []}]).encode()},
            "no_asset",
        ),
        (
            {
                updates.RELEASES_URL: json.dumps(
                    [
                        {
                            **listed("v2.3.0"),
                            "assets": [
                                {
                                    "name": "release.json",
                                    "browser_download_url": "https://example.com/release.json",
                                }
                            ],
                        }
                    ]
                ).encode()
            },
            "no_asset",  # only from this repository's releases
        ),
        (
            {
                updates.RELEASES_URL: json.dumps([listed("v2.3.0")]).encode(),
                f"{BASE}/v2.3.0/release.json": json.dumps({**RELEASE, "version": "2.3.1"}).encode(),
            },
            "invalid",  # not the release it is attached to
        ),
    ],
)
def test_a_failed_check_keeps_the_last_good_release(
    tmp_path: Path, answers: dict[str, bytes | FetchError], error: str
) -> None:
    good = Fetcher(
        {
            updates.RELEASES_URL: json.dumps([listed("v2.3.0")]).encode(),
            f"{BASE}/v2.3.0/release.json": json.dumps(RELEASE).encode(),
        }
    )
    updates.check(tmp_path, "2.3.0a2", good, now=1_765_000_000.0)
    before = (tmp_path / "update" / "release.json").read_bytes()
    assert updates.check(tmp_path, "2.3.0a2", Fetcher(answers), now=1_765_086_400.0) == error
    assert (tmp_path / "update" / "release.json").read_bytes() == before
    assert checked(tmp_path) == {  # the last success stays, for the finding (ADR 0039, amended)
        "checked_at": "2025-12-07T05:46:40+00:00",
        "succeeded_at": "2025-12-06T05:46:40+00:00",
        "error": error,
    }


def test_a_stable_installation_fetches_the_latest_releases_file_and_a_pre_release_a_page(
    tmp_path: Path,
) -> None:
    """A stable installation fetches `release.json` of GitHub's latest release, the newest full
    release (docs/platform-notes.md), in one request without the API: the same latest that the
    documented update command installs. Only a pre-release asks the API for the newest ten,
    then fetches the newest one's file."""
    stable = Fetcher({updates.LATEST_URL: json.dumps(RELEASE).encode()})
    assert updates.check(tmp_path, "2.2.0", stable, now=1_765_000_000.0) == parse_release(RELEASE)
    assert stable.asked == [(updates.LATEST_URL, updates.RELEASE_LIMIT)]
    pre = Fetcher(
        {
            updates.RELEASES_URL: json.dumps([listed("v2.3.0")]).encode(),
            f"{BASE}/v2.3.0/release.json": json.dumps(RELEASE).encode(),
        }
    )
    assert updates.check(tmp_path, "2.3.0a2", pre, now=1_765_000_000.0) == parse_release(RELEASE)
    assert pre.asked == [
        (updates.RELEASES_URL, updates.LIST_LIMIT),
        (f"{BASE}/v2.3.0/release.json", updates.RELEASE_LIMIT),
    ]
    assert f"https://github.com/{REPOSITORY}/releases/latest/download/release.json" == (
        updates.LATEST_URL
    )
    assert f"{API}?per_page=10" == updates.RELEASES_URL


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (FetchError("http_404"), "http_404"),  # the latest release has no release.json yet
        (b"not json", "invalid"),
        (json.dumps({**RELEASE, "version": "2.3"}).encode(), "invalid"),
        (json.dumps([RELEASE]).encode(), "invalid"),
    ],
)
def test_what_a_stable_installation_may_get(
    tmp_path: Path, answer: bytes | FetchError, error: str
) -> None:
    fetch = Fetcher({updates.LATEST_URL: answer})
    assert updates.check(tmp_path, "2.3.0", fetch, now=1_765_000_000.0) == error
    assert fetch.asked == [(updates.LATEST_URL, updates.RELEASE_LIMIT)]


# --- GitHub's answers as large as they are --------------------------------------------------------

REPO = "https://api.github.com/repos/dkuenzel/meshcore-home-gateway"
API = f"{REPO}/releases"
LATEST = "https://github.com/dkuenzel/meshcore-home-gateway/releases/latest/download/release.json"
_ACCOUNT = "https://api.github.com/users/release-bot"


def _account() -> dict[str, Any]:
    """An account as GitHub's API describes the author of a release and the uploader of each
    of its assets (an invented one)."""
    return {
        "login": "release-bot",
        "id": 1_000_001,
        "node_id": "MDQ6VXNlcjEwMDAwMDE=",
        "avatar_url": "https://avatars.githubusercontent.com/u/1000001?v=4",
        "gravatar_id": "",
        "url": _ACCOUNT,
        "html_url": "https://github.com/release-bot",
        "followers_url": f"{_ACCOUNT}/followers",
        "following_url": f"{_ACCOUNT}/following{{/other_user}}",
        "gists_url": f"{_ACCOUNT}/gists{{/gist_id}}",
        "starred_url": f"{_ACCOUNT}/starred{{/owner}}{{/repo}}",
        "subscriptions_url": f"{_ACCOUNT}/subscriptions",
        "organizations_url": f"{_ACCOUNT}/orgs",
        "repos_url": f"{_ACCOUNT}/repos",
        "events_url": f"{_ACCOUNT}/events{{/privacy}}",
        "received_events_url": f"{_ACCOUNT}/received_events",
        "type": "User",
        "user_view_type": "public",
        "site_admin": False,
    }


def github_release(number: int, tag: str, *, notes: int) -> dict[str, Any]:
    """A release as GitHub's REST API lists it: its notes (`body`, `notes` bytes of Markdown)
    and its nine assets, each with its uploader."""
    rid = 400_000_000 + number
    names = [
        "release.json",
        "SHA256SUMS",
        f"meshcore-home-gateway-{tag[1:]}.pyz",
        f"meshcore_home_gateway-{tag[1:]}-py3-none-any.whl",
        f"meshcore_home_gateway-{tag[1:]}.tar.gz",
        "meshcore-home-gateway-lxc.sh",
        "meshcore-home-gateway-lxc.sh.sha256",
        "meshcore-home-gateway.service",
        "mqtt-api.asyncapi.yaml",
    ]
    assets = [
        {
            "url": f"{API}/assets/{rid}{n}",
            "id": rid * 10 + n,
            "node_id": f"RA_kwDOQExampleZM4{rid:010d}{n}",
            "name": name,
            "label": "",
            "uploader": _account(),
            "content_type": "application/octet-stream",
            "state": "uploaded",
            "size": 123_456 + n,
            "digest": "sha256:" + f"{rid:x}{n}".rjust(64, "0"),
            "download_count": 12,
            "created_at": "2026-12-03T09:00:00Z",
            "updated_at": "2026-12-03T09:00:01Z",
            "browser_download_url": f"{BASE}/{tag}/{name}",
        }
        for n, name in enumerate(names)
    ]
    line = "- A change of the release, as the changelog describes it, in a sentence or two.\n"
    uploads = "https://uploads.github.com/repos/dkuenzel/meshcore-home-gateway/releases"
    return {
        "url": f"{API}/{rid}",
        "assets_url": f"{API}/{rid}/assets",
        "upload_url": f"{uploads}/{rid}/assets{{?name,label}}",
        "html_url": f"https://github.com/dkuenzel/meshcore-home-gateway/releases/tag/{tag}",
        "id": rid,
        "author": _account(),
        "node_id": f"RE_kwDOQExampleM4{rid:010d}",
        "tag_name": tag,
        "target_commitish": "main",
        "name": tag,
        "draft": False,
        "immutable": True,
        "prerelease": "a" in tag or "rc" in tag,
        "created_at": "2026-12-03T09:00:00Z",
        "updated_at": "2026-12-03T09:00:02Z",
        "published_at": "2026-12-03T09:00:02Z",
        "assets": assets,
        "tarball_url": f"{REPO}/tarball/{tag}",
        "zipball_url": f"{REPO}/zipball/{tag}",
        "body": (line * (notes // len(line) + 1))[:notes],
    }


def github_releases() -> list[dict[str, Any]]:
    """A repository's releases, the newest first, as large as this one's were on 2026-12-04:
    about 24 KB a release with its notes and assets, the largest 57 KB."""
    tags = [
        f"v{minor}{stage}"
        for minor in ("3.0.0", "2.9.0", "2.8.0", "2.7.0", "2.6.0", "2.5.0", "2.4.0", "2.3.0")
        for stage in ("", "rc1", "a2", "a1")
    ][2:32]  # the newest is a pre-release: 3.0.0a2
    notes = [40_500 if n == 13 else 2_000 + 1_500 * (n % 7) for n in range(len(tags))]
    return [github_release(n, tag, notes=notes[n]) for n, tag in enumerate(tags)]


class GitHub:
    """GitHub's REST answers about the releases, and the downloads of their `release.json`:
    a list holds 30 releases unless `per_page` asks for others, the newest first;
    `releases/latest/download/` serves the files of the newest full release. An answer above
    the limit fails as `https_fetch` fails it."""

    def __init__(self, releases: list[dict[str, Any]]) -> None:
        self.releases, self.asked = releases, list[str]()

    def __call__(self, url: str, limit: int) -> bytes:
        self.asked.append(url)
        address = urlsplit(url)
        path = f"{address.scheme}://{address.netloc}{address.path}"
        answer: object
        if path == LATEST:
            latest = next(r for r in self.releases if not r["prerelease"] and not r["draft"])
            answer = {**RELEASE, "version": latest["tag_name"][1:], "prerelease": False}
        elif path == API:
            query = {name: values[0] for name, values in parse_qs(address.query).items()}
            answer = self.releases[: int(query.get("per_page", 30))]
        else:
            tag = path.removeprefix(f"{BASE}/").removesuffix("/release.json")
            answer = {**RELEASE, "version": tag[1:], "prerelease": "a" in tag or "rc" in tag}
        body = json.dumps(answer, separators=(",", ":")).encode()
        if len(body) > limit:
            raise FetchError("too_large")
        return body


def test_the_github_answers_are_as_large_as_this_repositorys() -> None:
    sizes = [len(json.dumps(r, separators=(",", ":")).encode()) for r in github_releases()]
    assert 20_000 <= sum(sizes) / len(sizes) <= 30_000
    assert 56_000 <= max(sizes) <= 60_000
    assert sum(sizes) > 256 * 1024  # a whole page, as GitHub sends it without per_page


def test_the_lists_bound_holds_githubs_ten_four_times_and_fits_in_the_units_memory() -> None:
    """ADR 0039, amended: the bound of the newest ten is four times what GitHub sends for them,
    and the longest list within it, of objects as short as JSON writes them, takes at most half
    of the unit's memory; the program itself takes about a third. Lists nested in lists take
    more, which the amendment names."""
    ten = len(json.dumps(github_releases()[: updates.PER_PAGE], separators=(",", ":")).encode())
    assert 4 * ten <= updates.LIST_LIMIT
    assert "\nMemoryMax=64M\n" in CHECK_UNITS[CHECK_SERVICE]
    answer = b"[" + b"{}," * ((updates.LIST_LIMIT - 2) // 3 - 1) + b"{}]"
    assert len(answer) <= updates.LIST_LIMIT
    tracemalloc.start()
    try:
        json.loads(answer)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak <= 32 * 1024 * 1024


@pytest.mark.parametrize(
    ("installed", "shown"),
    [("2.8.0", "2.9.0"), ("2.9.0rc1", "3.0.0a2"), ("2.4.0a1", "3.0.0a2")],
)
def test_a_check_takes_the_answers_github_gives(tmp_path: Path, installed: str, shown: str) -> None:
    """The check passes with answers of the size GitHub sends: the newest release is found,
    from a stable installation the latest full one in one request, from a pre-release the
    newest of all in two."""
    github = GitHub(github_releases())
    found = updates.check(tmp_path, installed, github, now=1_765_000_000.0)
    kept = parse_release(json.loads((tmp_path / "update" / "release.json").read_text()))
    assert kept is not None
    assert kept.version == shown
    assert found == kept
    assert len(github.asked) == (2 if "a" in installed or "rc" in installed else 1)


@pytest.mark.parametrize(
    "document",
    [
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "kind": []}]},
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "effect": {"widens": 1}}]},
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "kind": ["default"]}]},
    ],
)
def test_a_setting_of_another_type_is_not_in_the_schema(document: dict[str, Any]) -> None:
    assert parse_release(document) is None


# deeper than Python parses, each within its bound: the list's 1 MiB, release.json's 64 KiB;
# Python 3.14 parses 30,000 levels that are closed again, but none of them opens 65,000
DEEP_LIST = b"[" * 200_000 + b"]" * 200_000
DEEP_RELEASE = b"[" * 65_000


@pytest.mark.parametrize(
    ("answers", "error"),
    [
        ({updates.RELEASES_URL: DEEP_LIST}, "invalid"),
        (
            {
                updates.RELEASES_URL: json.dumps([listed("v2.3.0")]).encode(),
                f"{BASE}/v2.3.0/release.json": DEEP_RELEASE,
            },
            "invalid",
        ),
        (
            {
                updates.RELEASES_URL: json.dumps([listed("v2.3.0")]).encode(),
                f"{BASE}/v2.3.0/release.json": json.dumps(
                    {**RELEASE, "settings": [{**RELEASE["settings"][0], "kind": []}]}
                ).encode(),
            },
            "invalid",
        ),
        (
            {updates.RELEASES_URL: json.dumps([{**listed("v2.3.0"), "assets": 7}]).encode()},
            "no_asset",
        ),
        (
            {
                updates.RELEASES_URL: json.dumps(
                    [{**listed("v2.3.0"), "assets": ["release.json"]}]
                ).encode()
            },
            "no_asset",
        ),
        (
            {
                updates.RELEASES_URL: json.dumps(
                    [{**listed("v2.3.0"), "assets": {"release.json": {}}}]
                ).encode()
            },
            "no_asset",
        ),
    ],
    ids=["deep-list", "deep-release", "kind-a-list", "assets-number", "asset-text", "assets-map"],
)
def test_a_malformed_answer_is_an_error_of_the_check_not_a_crash(
    tmp_path: Path, answers: dict[str, bytes | FetchError], error: str
) -> None:
    """ADR 0039: anything the schema does not allow is `invalid`, and `checked.json` says so;
    the check does not end with a traceback, which would leave the last check's time."""
    assert updates.check(tmp_path, "2.3.0a2", Fetcher(answers), now=1_765_086_400.0) == error
    assert checked(tmp_path) == {
        "checked_at": "2025-12-07T05:46:40+00:00",
        "succeeded_at": None,  # no check succeeded yet
        "error": error,
    }


# GitHub's answer to `LATEST_URL`: the latest release's own download, then the host of its
# files (another host name here, as there)
REDIRECTS = {
    "/releases/latest/download/release.json": "/releases/download/v2.3.0/release.json",
    "/releases/download/v2.3.0/release.json": "https://127.0.0.1:{port}/assets/release.json",
}


@pytest.fixture
def https(tmp_path: Path) -> Iterator[tuple[str, ssl.SSLContext, list[dict[str, str]]]]:
    """A local HTTPS server with a certificate of its own, for `localhost` and `127.0.0.1`, a
    context that trusts only it, and the headers of each request it got, their names in lower
    case. It answers GitHub's latest file with GitHub's two redirects (`REDIRECTS`)."""
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("no openssl to make the stub's certificate")
    subprocess.run(  # noqa: S603 - fixed arguments
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            sent = {name.lower(): value for name, value in self.headers.items()}
            self.server.sent.append(sent)  # type: ignore[attr-defined]
            if self.path in REDIRECTS:
                self.send_response(302)
                self.send_header("Location", REDIRECTS[self.path].format(port=server.server_port))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"x" * 2048 if self.path == "/big" else b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("localhost", 0), Handler)
    server.sent = []  # type: ignore[attr-defined]
    served = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    served.minimum_version = ssl.TLSVersion.TLSv1_2
    served.load_cert_chain(cert, key)
    server.socket = served.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    trusting = ssl.create_default_context(cafile=str(cert))
    try:
        yield f"https://localhost:{server.server_address[1]}", trusting, server.sent  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()


def test_the_fetch_speaks_https_and_holds_to_its_limit(
    https: tuple[str, ssl.SSLContext, list[dict[str, str]]],
) -> None:
    base, context, _ = https
    fetch = updates.https_fetch(context=context, timeout_s=5.0)
    assert fetch(f"{base}/small", 1024) == b'{"ok": true}'
    with pytest.raises(FetchError, match="too_large"):
        fetch(f"{base}/big", 1024)
    with pytest.raises(FetchError, match="network"):
        updates.https_fetch(timeout_s=5.0)(f"{base}/small", 1024)  # the system's CAs: not trusted


def test_the_fetch_follows_githubs_redirects_and_says_the_same_to_each_host(
    https: tuple[str, ssl.SSLContext, list[dict[str, str]]],
) -> None:
    """Every installed release fetches `LATEST_URL`, which GitHub answers with two redirects,
    the second to another host. The file arrives, and each request carries the same headers
    (ADR 0039, amended)."""
    base, context, sent = https
    fetch = updates.https_fetch(context=context, timeout_s=5.0)
    assert fetch(f"{base}/releases/latest/download/release.json", 1024) == b'{"ok": true}'
    port = base.rsplit(":", 1)[1]
    assert [request["host"] for request in sent] == [
        f"localhost:{port}",
        f"localhost:{port}",
        f"127.0.0.1:{port}",
    ]
    assert {(request["user-agent"], request["accept"]) for request in sent} == {
        ("meshcore-home-gateway", "application/json")
    }


def test_the_check_names_the_program_without_its_version(
    https: tuple[str, ssl.SSLContext, list[dict[str, str]]],
) -> None:
    """GitHub requires a `User-Agent`: it names the program, not its version, the one fact of
    the installation that would leave the container (ADR 0039, amended). The API is asked for
    its JSON in the version of its interface the check was written for; a file, for JSON."""
    base, context, sent = https
    updates.https_fetch(context=context, timeout_s=5.0)(f"{base}/small", 1024)
    transport = {"host": base.removeprefix("https://"), "accept-encoding": "identity"}
    assert sent == [
        {
            **transport,
            "connection": "close",
            "user-agent": "meshcore-home-gateway",
            "accept": "application/json",
        }
    ]
    assert updates.headers(updates.LATEST_URL) == {
        "User-Agent": "meshcore-home-gateway",
        "Accept": "application/json",
    }
    assert updates.headers(updates.RELEASES_URL) == {
        "User-Agent": "meshcore-home-gateway",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def test_the_command_runs_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`update check`, as the timer unit runs it: the module that fetches is loaded only here."""
    from meshcore_home_gateway.cli import main

    failing: dict[str, bytes | FetchError] = {
        url: FetchError("network") for url in (updates.LATEST_URL, updates.RELEASES_URL)
    }
    monkeypatch.setattr(updates, "https_fetch", lambda: Fetcher(failing))
    monkeypatch.setattr(os, "geteuid", lambda: 999)  # the gateway's user
    assert main(["update", "check", "--state-dir", str(tmp_path)]) == 1
    assert capsys.readouterr().out == "update check failed: network\n"
    assert checked(tmp_path)["error"] == "network"


def test_the_command_says_what_it_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Run by hand, a check that succeeded names both versions; the entity shows the rest."""
    from meshcore_home_gateway.cli import main

    answers: dict[str, bytes | FetchError] = {updates.LATEST_URL: json.dumps(RELEASE).encode()}
    monkeypatch.setattr(updates, "https_fetch", lambda: Fetcher(answers))
    monkeypatch.setattr(cli_update, "__version__", "2.2.1")
    monkeypatch.setattr(os, "geteuid", lambda: 999)
    assert main(["update", "check", "--state-dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "the newest release is 2.3.0, the installed version 2.2.1\n"


def test_the_command_refuses_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """As root it would leave files in `update/` that the gateway's user cannot read, and it
    would not be the sandbox the check runs in: it names the unit instead and fetches nothing."""
    from meshcore_home_gateway.cli import main

    monkeypatch.setattr(updates, "https_fetch", lambda: Fetcher({}))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert main(["update", "check", "--state-dir", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "systemctl start meshcore-home-gateway-update-check" in err
    assert not (tmp_path / "update").exists()
