"""The daily update check (ADR 0039): which release to show, `release.json` checked against its
schema, and the files the check leaves in the state directory for the service."""

from __future__ import annotations

import json
import shutil
import ssl
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway import updates
from meshcore_home_gateway.core.release import Release, parse_release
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
    "firmware_tested": ["1.18.0"],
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
        ("1.18.0",),
    )
    bad = [
        {**RELEASE, "version": "2.3"},
        {**RELEASE, "version": "v2.3.0"},
        {**RELEASE, "prerelease": "no"},
        {**RELEASE, "published": "20.12.2026"},
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "key": "Updates.Check"}]},
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "effect": "installs"}]},
        {**RELEASE, "settings": [{**RELEASE["settings"][0], "kind": "rewrite"}]},
        {**RELEASE, "settings": [RELEASE["settings"][0]] * 65},
        {**RELEASE, "acl_since": ["2.2"]},
        {**RELEASE, "home_assistant": "2026.10.1"},
        {**RELEASE, "firmware_tested": ["<b>1.18</b>"]},
        {k: v for k, v in RELEASE.items() if k != "dashboard"},
        [RELEASE],
    ]
    for document in bad:
        assert parse_release(document) is None, document
    assert parse_release({**RELEASE, "version": "2.3.0rc1", "prerelease": True})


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
    assert updates.check(tmp_path, "2.3.0a2", fetch, now=1_765_000_000.0) is None
    assert fetch.asked == [
        (updates.RELEASES_URL, updates.LIST_LIMIT),
        (f"{BASE}/v2.3.0/release.json", updates.RELEASE_LIMIT),
    ]
    kept = json.loads((tmp_path / "update" / "release.json").read_text())
    assert parse_release(kept) == parse_release(RELEASE)
    assert checked(tmp_path) == {"checked_at": "2025-12-06T05:46:40+00:00", "error": None}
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
    assert checked(tmp_path) == {"checked_at": "2025-12-07T05:46:40+00:00", "error": error}


@pytest.fixture
def https(tmp_path: Path) -> Iterator[tuple[str, ssl.SSLContext]]:
    """A local HTTPS server with a certificate of its own, and a context that trusts only it."""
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
            "subjectAltName=DNS:localhost",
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
            body = b"x" * 2048 if self.path == "/big" else b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.server.agents.append(self.headers["User-Agent"])  # type: ignore[attr-defined]

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("localhost", 0), Handler)
    server.agents = []  # type: ignore[attr-defined]
    served = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    served.minimum_version = ssl.TLSVersion.TLSv1_2
    served.load_cert_chain(cert, key)
    server.socket = served.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    trusting = ssl.create_default_context(cafile=str(cert))
    try:
        yield f"https://localhost:{server.server_address[1]}", trusting
    finally:
        server.shutdown()
        server.server_close()


def test_the_fetch_speaks_https_and_holds_to_its_limit(https: tuple[str, ssl.SSLContext]) -> None:
    base, context = https
    fetch = updates.https_fetch(context=context, timeout_s=5.0)
    assert fetch(f"{base}/small", 1024) == b'{"ok": true}'
    with pytest.raises(FetchError, match="too_large"):
        fetch(f"{base}/big", 1024)
    with pytest.raises(FetchError, match="network"):
        updates.https_fetch(timeout_s=5.0)(f"{base}/small", 1024)  # the system's CAs: not trusted
