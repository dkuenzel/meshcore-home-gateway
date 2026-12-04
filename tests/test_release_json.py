"""`release.json` of a release (ADR 0039), as `make release` writes it (tools/release_json.py)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

from meshcore_home_gateway.core.profile import TESTED_FIRMWARE
from meshcore_home_gateway.core.release import HOME_ASSISTANT, parse_release
from meshcore_home_gateway.mqtt.topics import Topics, home_assistant_acl

ROOT = Path(__file__).resolve().parent.parent


def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "release_json", ROOT / "tools" / "release_json.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_json_says_what_the_update_asks_in_codes_and_numbers() -> None:
    document = tool().release("2.3.0", 1_766_188_800.0)
    release = parse_release(document)
    assert release is not None
    assert (release.version, release.prerelease, release.published) == (
        "2.3.0",
        False,
        "2025-12-20",
    )
    assert ("updates.check", "2.3.0", "default", "widens") in release.settings
    assert ("updates.check", "2.3.0", "recommendation", "widens") in release.settings
    assert ("homeassistant.radio_controls", "2.2.0", "default", "grants") in release.settings
    assert all(since != "2.0.0" for _, since, _, _ in release.settings)  # what no update asks
    firsts = {first for _, _, first in home_assistant_acl(Topics("b", "n"), "homeassistant")}
    assert set(release.acl_since) == firsts
    assert release.firmware_codes == tuple(sorted(TESTED_FIRMWARE))  # the gate's own codes
    assert release.home_assistant == HOME_ASSISTANT
    assert parse_release(tool().release("2.4.0rc1", 0.0)).prerelease  # type: ignore[union-attr]


OURS = "https://github.com/dkuenzel/meshcore-home-gateway/security/advisories"
CHANGELOG = f"""# Changelog

## [Unreleased]

### Security

- A fix not released yet ([GHSA-2222-3333-4444]({OURS}/GHSA-2222-3333-4444)).

## [2.4.0] - 2027-02-01

### Security

- A fix after the release ([GHSA-cfgh-jmpq-rvwx]({OURS}/GHSA-cfgh-jmpq-rvwx)).

## [2.3.0] - 2027-01-01

### Fixed

- No advisory; the word GHSA alone, or GHSA-abcd-efgh-ijkl, is none.
- The firmware it is tested with fixed another project's advisory, GHSA-3456-789c-fghj
  ([link](https://github.com/example/firmware/security/advisories/GHSA-3456-789c-fghj)).

## [2.2.1] - 2026-12-01

### Security

- A fix ([GHSA-2345-6789-cfgh]({OURS}/GHSA-2345-6789-cfgh)).

## [2.2.0] - 2026-11-16
"""


def test_security_since_lists_the_versions_whose_section_links_an_advisory_of_ours() -> None:
    """SECURITY.md: the release that ships a fix links its GitHub advisory in its changelog
    section; release.json lists each such version up to its own (ADR 0039, amended). Another
    project's advisory, which a section may cite, fixed nothing of ours."""
    assert tool().security_since(CHANGELOG, "2.3.0") == ["2.2.1"]
    assert tool().security_since(CHANGELOG, "2.4.0") == ["2.2.1", "2.4.0"]
    assert tool().security_since(CHANGELOG, "2.2.0") == []
    release = parse_release(tool().release("2.3.0", 0.0))
    assert release is not None
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert release.security_since == tuple(tool().security_since(changelog, "2.3.0"))


def test_the_release_writes_it_before_the_checksums() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    written = makefile.index("tools/release_json.py")
    assert written < makefile.index("sha256sum -- * >SHA256SUMS")


GOLDEN = ROOT / "tests" / "release_json.golden.json"
WRITE = (
    "SOURCE_DATE_EPOCH=1766188800 .venv/bin/python tools/release_json.py 2.3.0"
    " >tests/release_json.golden.json"
)


def test_release_json_is_the_golden_file() -> None:
    """ADR 0039: the whole document, for a fixed version and day, as `make release` writes it. A
    change of `_settings()` that alters or drops an entry the test above does not name fails here,
    and a change of the settings registry, the broker ACL table, the dashboard's Home Assistant or
    the firmware tested shows in the file's diff, which is reviewed like code."""
    written = json.dumps(tool().release("2.3.0", 1_766_188_800.0), indent=1, sort_keys=True)
    assert GOLDEN.exists(), f"no golden file: {WRITE}"
    assert written + "\n" == GOLDEN.read_text(encoding="utf-8"), (
        f"release.json changed: after a deliberate change, {WRITE}"
    )
