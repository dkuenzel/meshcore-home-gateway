"""The update entity (ADR 0039): what the service makes of the files the update check wrote,
and the retained `update` document that Home Assistant's update entity reads."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway import i18n
from meshcore_home_gateway.core.release import Release, as_document, questions
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.update_notice import (
    READ_INTERVAL_S,
    SUMMARY_LIMIT,
    UpdateNotice,
    document,
    read_found,
    summary,
)
from tests.bridge_harness import (
    FakeBus,
    fast_timers,  # noqa: F401 - autouse
    make_config,
    running,
    scenario,
)
from tests.radio_emulator import EmulatedRadio

ENGLISH = i18n.ENGLISH
CHECKED = "2026-12-21T04:12:09+00:00"
LATER = "2026-12-22T04:12:09+00:00"
SUCCEEDED = {"checked_at": CHECKED, "succeeded_at": CHECKED, "error": None}


def release(**changes: Any) -> Release:
    fields: dict[str, Any] = {
        "version": "2.3.0",
        "prerelease": False,
        "published": "2026-12-20",
        "settings": (("telemetry.last_known_days", "2.3.0", "default", "widens"),),
        "acl_since": ("2.2.0",),
        "dashboard": True,
        "home_assistant": "2026.10",
        "firmware_codes": (14,),
        "security_since": (),
    }
    return Release(**(fields | changes))


def write(state_dir: Path, found: Release | None, checked: object = None) -> None:
    directory = state_dir / "update"
    directory.mkdir(exist_ok=True)
    if found is not None:
        (directory / "release.json").write_text(json.dumps(as_document(found)), encoding="utf-8")
    if checked is not None:
        (directory / "checked.json").write_text(json.dumps(checked), encoding="utf-8")


# --- what the files say -------------------------------------------------------------------------


def test_the_files_the_check_wrote_are_read_as_their_schema_allows(tmp_path: Path) -> None:
    assert read_found(tmp_path) == (None, None)  # no check yet
    write(tmp_path, release(), SUCCEEDED)
    assert read_found(tmp_path) == (release(), CHECKED)
    write(tmp_path, None, {"checked_at": LATER, "succeeded_at": CHECKED, "error": "network"})
    assert read_found(tmp_path) == (release(), CHECKED)  # when what it shows was learned
    write(tmp_path, None, {"checked_at": LATER, "succeeded_at": "2026-12-21T04:12:09"})
    assert read_found(tmp_path) == (release(), None)  # a time without its offset is none
    (tmp_path / "update" / "release.json").write_text('{"version": "2.3.0"}', encoding="utf-8")
    assert read_found(tmp_path)[0] is None
    (tmp_path / "update" / "release.json").write_text("not json", encoding="utf-8")
    assert read_found(tmp_path)[0] is None
    (tmp_path / "update" / "release.json").write_text(" " * 70_000 + "{}", encoding="utf-8")
    assert read_found(tmp_path)[0] is None  # larger than the check ever takes
    deep = "[" * 65_000  # within the bound, deeper than Python parses, also Python 3.14
    (tmp_path / "update" / "release.json").write_text(deep, encoding="utf-8")
    (tmp_path / "update" / "checked.json").write_text(deep, encoding="utf-8")
    assert read_found(tmp_path) == (None, None)


# --- the questions --------------------------------------------------------------------------------


def test_the_questions_are_counted_as_the_review_asks_them() -> None:
    """ADR 0036: a changed default asks unless it is neutral, a recommendation may ask; each
    key once; only what came after the installed version."""
    settings = (
        ("telemetry.last_known_days", "2.3.0", "default", "widens"),
        ("telemetry.last_known_days", "2.3.0", "recommendation", "neutral"),
        ("messages.ascii_only", "2.3.0", "default", "neutral"),
        ("contacts.heard_nodes", "2.3.0", "recommendation", "neutral"),
        ("history.messages_days", "2.2.0", "default", "deletes"),
    )
    found = release(settings=settings)
    assert questions(found, "2.2.0") == 2
    assert questions(found, "2.1.0") == 3  # the deleting default of 2.2.0 too
    assert questions(found, "2.3.0") == 0


def test_a_code_the_installed_version_does_not_know_counts_as_asking() -> None:
    """ADR 0036 plans a kind `deprecated`; a release that brings it, or an effect not known
    yet, must not blind the versions before it, nor be left out of the count: such an entry
    counts as one that asks, also again from a pre-release of its version (ADR 0039, amended)."""
    found = release(
        settings=(
            ("contacts.heard_nodes", "2.3.0", "deprecated", "neutral"),
            ("history.messages_days", "2.3.0", "default", "moves"),
            ("messages.ascii_only", "2.3.0", "default", "neutral"),
        )
    )
    assert questions(found, "2.2.0") == 2
    assert questions(found, "2.3.0a2") == 1  # an unknown effect asks again, a neutral one not


def test_from_a_pre_release_a_default_that_widens_is_asked_again() -> None:
    """#186: an installed pre-release counts as its release, but as the one before it for a
    default that grants or widens."""
    found = release(
        settings=(
            ("updates.check", "2.3.0", "default", "widens"),
            ("history.messages_days", "2.3.0", "default", "deletes"),
        )
    )
    assert questions(found, "2.3.0a2") == 1


# --- the document -----------------------------------------------------------------------------


def test_a_newer_release_is_the_latest_version_with_its_page_and_summary() -> None:
    shown = document("2.2.0", (release(), CHECKED), 14, ENGLISH)
    assert shown == {
        "installed_version": "2.2.0",
        "latest_version": "2.3.0",
        "title": "meshcore-home-gateway",
        "release_url": "https://github.com/dkuenzel/meshcore-home-gateway/releases/tag/v2.3.0",
        "release_summary": (
            "The update may ask about 1 new setting. Make the dashboard again after it."
        ),
        "checked_at": CHECKED,
    }


@pytest.mark.parametrize(
    ("installed", "found"),
    [
        ("2.3.0", release()),  # installed already
        ("2.4.0", release()),  # older than the installed version
        ("2.2.0", release(version="2.3.0rc1", prerelease=True)),  # a release is installed
        ("2.2.0", None),  # no check yet, or [updates] check off
    ],
)
def test_without_an_update_the_latest_version_is_the_installed_one(
    installed: str, found: Release | None
) -> None:
    shown = document(installed, (found, None), None, ENGLISH)
    assert shown["latest_version"] == installed
    assert shown["release_summary"] is None
    assert shown["release_url"].endswith(f"/tag/v{installed}")


def test_a_pre_release_is_shown_while_a_pre_release_is_installed() -> None:
    found = release(version="2.3.0rc1", prerelease=True)
    assert document("2.3.0a2", (found, None), None, ENGLISH)["latest_version"] == "2.3.0rc1"


def test_the_summary_names_the_broker_lines_and_firmware_the_release_is_not_tested_with() -> None:
    """The radio's firmware by its code, as the gateway's own gate takes it (core/profile.py):
    a radio of a tested code with another patch version is tested (ADR 0039, amended)."""
    found = release(acl_since=("2.2.0", "2.3.0"), dashboard=False)
    assert summary(found, "2.2.0", 13, ENGLISH) == (
        "The update may ask about 1 new setting. With a topic ACL on the broker, give it the new "
        "lines first: meshcore-home-gateway broker acl. It is not tested with the radio's "
        "firmware: it takes no contact requests."
    )
    plain = release(dashboard=False)  # its broker lines are those of 2.2.0, installed already
    assert summary(plain, "2.2.0", 14, ENGLISH) == "The update may ask about 1 new setting."
    assert summary(plain, "2.2.0", None, ENGLISH) == "The update may ask about 1 new setting."


def test_the_summary_opens_with_a_security_fix_after_the_installed_version() -> None:
    """release.json's `security_since` (ADR 0039, amended): the versions whose changelog names
    a GitHub advisory. A household on a version before one learns it first."""
    found = release(security_since=("2.2.1",), settings=(), dashboard=False)
    assert summary(found, "2.2.0", None, ENGLISH) == (
        "It fixes a security problem. The update asks about no new setting."
    )
    assert summary(found, "2.2.1", None, ENGLISH) == "The update asks about no new setting."
    assert summary(found, "2.2.1rc1", None, ENGLISH).startswith("It fixes a security problem.")


def test_the_summary_counts_the_new_settings_only() -> None:
    """release.json knows what a release brings, not the household's values: the review may
    also ask again about an earlier recommendation the configuration differs from without a
    kept mark (core/review.py). So the summary counts the new settings only, and without one
    it does not say that the update asks about nothing."""
    assert summary(release(settings=()), "2.2.0", None, ENGLISH) == (
        "The update asks about no new setting. Make the dashboard again after it."
    )


def test_the_summary_names_the_home_assistant_the_new_dashboard_needs() -> None:
    """release.json's `home_assistant` against the installed version's own (ADR 0039,
    amended): the household learns before the update that the dashboard it makes again after it
    needs a newer Home Assistant, which it would not render in otherwise."""
    from meshcore_home_gateway.core import release as release_module

    newer = release(home_assistant="2026.12", settings=())
    assert summary(newer, "2.2.0", None, ENGLISH) == (
        "The update asks about no new setting. Make the dashboard again after it; it needs "
        "Home Assistant 2026.12 or later."
    )
    for same in (
        release(home_assistant=release_module.HOME_ASSISTANT),
        release(home_assistant="2025.12"),
        release(home_assistant="2026.12", dashboard=False),  # no dashboard to make again
    ):
        assert "Home Assistant" not in summary(same, "2.2.0", None, ENGLISH)


@pytest.mark.parametrize("language", sorted(i18n.LANGUAGES))
def test_the_longest_summary_fits_home_assistants_limit(language: str) -> None:
    """Home Assistant takes at most 255 characters of `release_summary`: the longest summary
    a valid release.json can give fits in every shipped language, its first sentences whole;
    one that does not fit is left out whole, with those after it, never cut (ADR 0039,
    amended)."""
    keys = [f"key_{chr(97 + n // 26)}{chr(97 + n % 26)}.value" for n in range(64)]
    found = release(
        version="9999.9999.9999",
        settings=tuple((key, "9999.9999.9999", "default", "widens") for key in keys),
        acl_since=("9999.9999.9999",),
        home_assistant="9999.99",
        security_since=("9999.9999.9999",),
    )
    t = i18n.translator(language)
    text = summary(found, "2.2.0", 255, t)
    assert text.startswith(t.text("It fixes a security problem."))
    count = t.plural(
        "The update may ask about {count} new setting.",
        "The update may ask about {count} new settings.",
        64,
        count=64,
    )
    assert count in text
    acl = "With a topic ACL on the broker, give it the new lines first: meshcore-home-gateway "
    assert t.text(acl + "broker acl.") in text
    assert len(text) <= SUMMARY_LIMIT
    assert not text.endswith("…")


# --- reading at the start and each hour -------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def shown(notice: UpdateNotice) -> dict[str, Any]:
    """The document of a notice whose check is on."""
    update = notice()
    assert update is not None
    return update


def test_the_files_are_read_at_the_start_and_then_each_hour(tmp_path: Path) -> None:
    clock, firmware = Clock(), [14]
    notice = UpdateNotice(
        tmp_path,
        "en",
        check=True,
        firmware=lambda: firmware[0],
        installed="2.2.0",
        monotonic=clock,
    )
    assert shown(notice)["latest_version"] == "2.2.0"
    write(tmp_path, release(), SUCCEEDED)
    clock.now += READ_INTERVAL_S - 1
    assert shown(notice)["latest_version"] == "2.2.0"
    clock.now += 1
    assert shown(notice)["latest_version"] == "2.3.0"
    firmware[0] = 13  # the radio, as it reports itself now
    assert "radio's firmware" in shown(notice)["release_summary"]


def test_the_update_says_when_a_check_last_succeeded(tmp_path: Path) -> None:
    """`checked_at` is when what the entity shows was learned: a check that failed since does
    not move it, so that Home Assistant does not show an old answer as a fresh one (ADR 0039,
    amended)."""
    notice = UpdateNotice(tmp_path, "en", check=True, firmware=lambda: None, installed="2.2.0")
    write(tmp_path, release(), {"checked_at": LATER, "succeeded_at": CHECKED, "error": "network"})
    assert shown(notice)["checked_at"] == CHECKED


def test_with_the_check_off_nothing_is_read_and_no_update_shown(tmp_path: Path) -> None:
    write(tmp_path, release(), SUCCEEDED)
    notice = UpdateNotice(tmp_path, "en", check=False, firmware=lambda: None, installed="2.2.0")
    assert notice() is None  # the observer clears the topic (test_discovery)


def test_the_observer_publishes_the_document_retained_when_it_changes(tmp_path: Path) -> None:
    bus, topics = FakeBus(), Topics("meshcore", "radio1")
    observer = Observer(bus, topics)
    clock = Clock()
    observer.update_notice = UpdateNotice(
        tmp_path, "en", check=True, firmware=lambda: None, installed="2.2.0", monotonic=clock
    )
    observer.tick()
    observer.tick()
    write(tmp_path, release(), SUCCEEDED)
    clock.now += READ_INTERVAL_S
    observer.tick()
    sent = [(json.loads(p), keep) for t, p, keep in bus.published if t == topics.update]
    assert [(d["latest_version"], keep) for d, keep in sent] == [("2.2.0", True), ("2.3.0", True)]


TCP_RADIO = 'transport = "tcp"\ntcp_unauthenticated = true\nhost = "192.0.2.10"'


@pytest.mark.parametrize(
    ("radio", "extra", "named"),
    [
        (TCP_RADIO, "", True),
        # the gateway takes contact requests on any firmware (contact_manager.py)
        (f'{TCP_RADIO}\n[radio.profile]\nmanage = "always"', "", False),
        (TCP_RADIO, "[contacts]\nmanage = false", False),  # it takes none on any firmware
    ],
    ids=["tested_firmware_only", "profile_always", "contacts_off"],
)
def test_the_service_names_its_radios_firmware_only_where_it_gates_contact_requests(
    tmp_path: Path, radio: str, extra: str, *, named: bool
) -> None:
    """Through the bridge: the radio's firmware code as it reported itself at the connect, the
    emulator's 14 of companion 1.18. The sentence says that the release takes no contact
    requests, which holds only where the firmware decides it (ADR 0039, amended)."""
    write(tmp_path, release(version="99.0.0", firmware_codes=(13,)), SUCCEEDED)

    async def run() -> None:
        config = make_config(extra, radio=radio)
        async with running(config, EmulatedRadio(), tmp_path, state_dir=tmp_path) as (
            bridge,
            bus,
            _,
        ):
            bridge.observer.tick()
            (*_, (_, payload, keep)) = [p for p in bus.published if p[0].endswith("/update")]
            shown = json.loads(payload)
            assert keep
            assert shown["latest_version"] == "99.0.0"
            assert ("radio's firmware" in shown["release_summary"]) is named

    scenario(run)
