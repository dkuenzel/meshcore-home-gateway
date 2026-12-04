"""The generated dashboard's pages for whoever looks after the gateway, against the real Home
Assistant: Gateway (health, the radio, its settings, the newest events), Settings and the map's
hints (docs/home-assistant.md, Dashboard).

The household and the helpers are those of test_dashboard.py. Also checked: the radio's own
permissions as they act, the Health row "Messages on their way", which counts as the status line
does, and Settings from the configuration the gateway announces, and without it.
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import TrackTemplate, async_track_template_result
from homeassistant.helpers.template import Template
from test_contract import RADIO, fire, make_config, problems, state_document
from test_overview import health
from visibility import household_viewer

from meshcore_home_gateway import dashboard, i18n
from meshcore_home_gateway.config_view import review_section, shown_settings, target_settings
from meshcore_home_gateway.core.commands import REFUSALS_KEPT, Refusal
from meshcore_home_gateway.core.contacts import Contact
from meshcore_home_gateway.core.mesh import Node
from meshcore_home_gateway.core.model import InboundMessage, MessageKind, Position
from meshcore_home_gateway.core.release import Release
from meshcore_home_gateway.findings import CLOCK_OFF_S, CODES
from meshcore_home_gateway.findings_board import FindingsBoard
from meshcore_home_gateway.mqtt.payloads import received_payload
from meshcore_home_gateway.update_notice import document as update_document
from meshcore_home_gateway.views import config_document, contact_event, iso, refused_document
from test_contact_devices import ALICE, ALICE_NODE, COMPANION, Broker
from test_dashboard import (
    BOB,
    CONFIGURATION,
    NONE,
    PENDING,
    SHOWS_NOTHING,
    ZED,
    card,
    cards,
    contacts_of,
    deliver,
    documented,
    gateway,
    household,
    load,
    made,
    page,
    render,
    shown_by_content,
    shows_nothing,
    speaking,
)
from test_dashboard import said as text_in

HEALTH = "set ns = namespace(waiting=0, look=[])"
FINDINGS = "macro finding(x)"
FACTS = "set transport = cfg.get('transport')"
PROFILE = "set rank = {'deny': 0, 'contacts': 1, 'all': 2}"
LATEST = "macro setting(v)"
WHO = "Why can't I change this here?"  # the first card of Settings, by its help
HINT = "set listed"
WHERE = "Why someone is missing or not current"  # Where everyone is, by its help
HOME = Position(52.37, 9.73)
# the findings the parts of Health show, which the findings card leaves out (ADR 0040, amended)
SHOWN_BY_THE_PARTS = {"radio_clock_ahead", "radio_clock_behind", "radio_link_contested", "disk_low"}
# what a card that shows the gateway's reports says while it is offline: Home Assistant drops
# the attributes of an unavailable entity, so its values would read as never reported
GONE = "<div>The gateway is offline: this shows again when it is back.</div>"


def row(output: str, label: str) -> str:
    """The cell after a label of a table, without the explanation under it, or the value after
    or under a label of a list (#195)."""
    if f"<td>{label}</td><td>" in output:
        cell = output.split(f"<td>{label}</td><td>", 1)[1].split("</td>", 1)[0]
        return cell.split("<br><small>", 1)[0]
    if f"<li>{label}: " in output:
        return output.split(f"<li>{label}: ", 1)[1].split("</li>", 1)[0]
    return output.split(f"<li><small>{label}</small><br>", 1)[1].split("</li>", 1)[0]


def cell(output: str, label: str) -> str:
    """The whole cell after a label of a table, with the explanation and the marks under it."""
    return output.split(f"<td>{label}</td><td>", 1)[1].split("</td>", 1)[0]


def queued(seconds: float, step: str = "queued") -> dict[str, Any]:
    """A message on its way, accepted `seconds` ago."""
    return {
        "id": f"p{seconds:g}",
        "queued_at": iso(time.time() - seconds),
        "target": "alerts",
        "kind": "channel",
        "contact_key": None,
        "channel_index": 1,
        "name": "alerts",
        "text": "Gate open",
        "step": step,
        "attempt": int(step == "sent"),
        "max_attempts": 3,
    }


# --- Health ------------------------------------------------------------------------------------


async def test_health_names_the_parts_that_need_a_look_and_counts_as_the_status_line(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every part with its state; "All parts working." or the
    parts that need a look, by their names; "Messages on their way" counts every pending
    message and those queued over a minute ago, as the status line does, none with a gateway
    before 2.1; airtime left of the budget; offline, a line says so."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    health_card = card(cards(loaded, "gateway"), HEALTH)
    await fire(hass, topics.state, health() | {"radio_clock_offset_s": 0})
    documented(hass, PENDING, [])
    said = render(hass, health_card)
    assert said.startswith("<div>All parts working.</div>\n<table><tr><th>Part</th>")
    assert row(said, "Radio link") == "connected"
    assert row(said, "Message history") == "working"
    assert row(said, "Free disk") == "5120 MB"
    assert row(said, "Radio clock") == "on time"
    assert row(said, "Messages on their way") == "0 (0 waiting over a minute)"
    assert row(said, "Airtime left this hour") == "9 of 36 s"
    documented(hass, PENDING, [queued(90), queued(10), queued(120, "sent")])
    assert row(render(hass, health_card), "Messages on their way") == "3 (1 waiting over a minute)"
    status = render(hass, card(cards(loaded, "overview"), "macro problem(v)"))
    assert "Messages waiting over a minute: 1." in status
    await fire(hass, topics.state, health(errors_1h=2, disk_free_mb=50) | {"version": "x"})
    said = render(hass, health_card)
    assert said.startswith("<div>2 parts need a look: Program errors, last hour, Free disk.</div>")
    assert row(said, "Program errors, last hour") == "2"
    await fire(hass, topics.state, health(history="broken"))
    assert render(hass, health_card).startswith("<div>One part needs a look: Message history.")
    # the radio's clock as the gateway's finding tells it (ADR 0040, amended): on time up to
    # findings.CLOCK_OFF_S, off beyond it
    await fire(hass, topics.state, health() | {"radio_clock_offset_s": CLOCK_OFF_S})
    assert row(render(hass, health_card), "Radio clock") == "on time"
    await fire(hass, topics.state, health() | {"radio_clock_offset_s": -2 * CLOCK_OFF_S})
    said = render(hass, health_card)
    assert said.startswith("<div>One part needs a look: Radio clock.")
    assert row(said, "Radio clock") == "2 min behind"
    hass.states.async_remove(PENDING)
    assert row(render(hass, health_card), "Messages on their way") == NONE
    await fire(hass, topics.availability, "offline")
    said = render(hass, health_card)
    assert said.startswith("<div>The gateway is offline: its parts report again when it is back.")
    assert row(said, "Radio link") == "gateway offline"
    assert problems(caplog) == []


async def test_the_findings_say_what_was_found_and_where_to_fix_it(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0040: each finding in words with where to fix it, a problem in bold; nothing
    found, a gateway before 2.3 and an offline one each say so; every code has its words. The
    radio's clock, its link and the free disk are left to the parts of *Health* above (ADR 0040,
    amended): one cause, one message."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    findings_card = card(cards(loaded, "gateway"), FINDINGS)
    assert render(hass, findings_card).startswith("<div>Findings: none reported yet.</div>")
    board = FindingsBoard(config, lambda _: None, state_dir=None)
    board.restart_waiting(("libssl3",))
    board.radio({"radio_clock_offset_s": 90.0, "radio_link_contested": True}, None)
    await fire(hass, topics.findings, board.document(), retain=True)
    said = render(hass, findings_card)
    waits = "An update waits: the gateway restarts once no message is on its way."
    assert f"<li>{waits}<br><small>Where to fix it: the container's system</small></li>" in said
    assert "clock" not in said.split("<details>")[0]
    assert "link" not in said.split("<details>")[0]
    entry = {"level": "problem", "where": "host", "since": iso(time.time()), "values": {}}
    every = [entry | {"code": code, "values": {"free_mb": 42}} for code in CODES]
    await fire(hass, topics.findings, {"total": len(every), "findings": every})
    said = render(hass, findings_card)
    assert "<code>" not in said  # every code has its words
    listed = said.split("<details>")[0]
    assert listed.count("<li>") == len(CODES) - len(SHOWN_BY_THE_PARTS)
    replugged = "The radio was plugged in again: the container gets it when it starts again."
    assert f"<li><b>{replugged}</b><br><small>Where to fix it: the container's system" in said
    assert "disk" not in listed
    shown = [entry | {"code": code} for code in sorted(SHOWN_BY_THE_PARTS)]
    await fire(hass, topics.findings, {"total": len(shown), "findings": shown})
    said = render(hass, findings_card)
    assert said.startswith("<div>Findings: nothing beyond the parts above.</div>\n<details>")
    await fire(hass, topics.findings, {"total": 0, "findings": []})
    assert render(hass, findings_card).startswith("<div>Findings: nothing found.</div>")
    await fire(hass, topics.availability, "offline")
    assert render(hass, findings_card).startswith(f"{GONE}\n<details>")
    assert problems(caplog) == []


# --- Radio and Radio settings -------------------------------------------------------------------


async def test_the_radio_shows_its_facts_and_how_it_is_connected(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The radio's name, model, firmware and frequency from the state document, how the
    gateway reaches it from the configuration; no tile of the airtime."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    facts = card(cards(loaded, "gateway"), FACTS)
    said = render(hass, facts)
    assert "<div>Name: <b><bdi>Gateway</bdi></b></div>" in said  # no table: a long name fits
    assert row(said, "Model") == "Heltec V3"
    assert row(said, "Frequency") == "869.618 MHz"
    assert row(said, "Coding rate") == "4/8"
    assert row(said, "Connected by") == NONE  # no configuration known yet
    document = config_document(time.time(), [], shown_settings(config))
    await fire(hass, topics.config, document, retain=True)
    assert row(render(hass, facts), "Connected by") == "network"
    gateway_page = page(loaded, "gateway")
    assert "tile" not in [c["type"] for s in gateway_page["sections"] for c in s["cards"]]
    await fire(hass, topics.availability, "offline")
    assert render(hass, facts).startswith(f"{GONE}\n<details>")  # no row of dashes
    assert problems(caplog) == []


def profile(live: dict[str, str] | None, desired: dict[str, str] | None) -> dict[str, Any]:
    """The settings document of the managed profile (docs/mqtt-api.md, Radio profile)."""
    settings = {
        "manual_add": {"live": True, "desired": True, "state": "written"},
        "autoadd": {"live": [], "desired": [], "state": "ok"},
        "telemetry": {"live": live, "desired": desired, "state": "differs"},
        "advert_location": {"live": "none", "desired": "none", "state": "ok"},
        "duty_cycle_percent": {"live": 10.0, "desired": None, "state": "unmanaged"},
        "name": {"live": "Kitchen radio", "desired": "Gateway", "state": "drift"},
    }
    return {
        "checked_at": iso(time.time()),
        "status": "drift",
        "mode": "auto",
        "observing": False,
        "firmware_code": 9,
        "firmware_tested": True,
        "settings": settings,
        "own_position": False,
        "protected_contacts": {
            "added": [],
            "favoured": [],
            "missing": [],
            "failed": [],
            "not_favourite": [],
        },
    }


async def test_who_may_ask_the_radio_is_shown_as_the_radio_acts(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The battery row is the base permission, the position and readings
    rows are the base cut by location and environment: base deny with location all reads
    "never" for the position; base all with location contacts "contacts you allowed". A code
    added later stays a code, a value not reported none; each setting's state in words."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    settings = card(cards(loaded, "gateway"), PROFILE)
    assert render(hass, settings).startswith(
        "<div>The gateway has not reported the radio's settings yet.</div>"
    )
    live = {"base": "deny", "location": "all", "environment": "contacts"}
    desired = {"base": "all", "location": "contacts", "environment": "unknown"}
    await fire(hass, topics.settings, profile(live, desired), retain=True)
    said = render(hass, settings)
    assert said.startswith("<div>Mode: managed. State: changed by someone.</div>")
    battery = "<td>Who may ask this radio for its battery</td>"
    assert f"{battery}<td>never</td><td>every contact</td><td>differs: only watched</td>" in said
    position = "<td>Who may ask this radio for its position</td>"
    assert f"{position}<td>never</td><td>contacts you allowed</td>" in said
    readings = "<td>Who may ask this radio for its readings</td>"
    assert f"{readings}<td>never</td><td><code>unknown</code></td>" in said
    assert (
        "<ul><li>Name on the radio: <b><bdi>Kitchen radio</bdi></b></li>"
        "<li>Wanted name: <b><bdi>Gateway</bdi></b></li>"
        "<li>State of the name: changed on the radio</li></ul>" in said
    )  # out of the table: a long name fits a phone (#195)
    assert f"<td>Duty cycle</td><td>10</td><td>{NONE}</td><td>left as found</td>" in said  # #145
    assert "<td>Contacts added only by hand</td><td>yes</td><td>yes</td><td>written</td>" in said
    await fire(hass, topics.settings, profile(None, None))
    assert f"{position}<td>{NONE}</td><td>{NONE}</td>" in render(hass, settings)
    document = profile(live, desired)  # a duty cycle of 1 % is a number, never "yes"
    document["settings"]["duty_cycle_percent"] = {"live": 1.0, "desired": 0, "state": "drift"}
    advert = {"live": "share", "desired": "none", "state": "drift"}
    document["settings"]["advert_location"] = advert
    await fire(hass, topics.settings, document)
    said = render(hass, settings)
    assert "<td>Duty cycle</td><td>1</td><td>0</td><td>changed on the radio</td>" in said
    adverts = "<td>Position in the radio's adverts</td>"
    assert f"{adverts}<td>yes</td><td>no</td><td>changed on the radio</td>" in said
    document["settings"]["advert_location"] = advert | {"live": "later"}  # a code added later
    await fire(hass, topics.settings, document)
    assert f"{adverts}<td><code>later</code></td><td>no</td>" in render(hass, settings)
    await fire(hass, topics.availability, "offline")  # reported before, not "not yet"
    assert render(hass, settings).startswith(f"{GONE}\n<details>")
    assert problems(caplog) == []


# --- Latest of each kind ------------------------------------------------------------------------


async def test_latest_of_each_kind_shows_the_newest_event_of_each(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The newest contact, telemetry, setting, node and command event, each in
    words with its time; "none yet" before one."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    latest = card(cards(loaded, "gateway"), LATEST)
    said = render(hass, latest)
    for kind in ("Contact", "Position and battery", "Radio settings", "New node", "Command"):
        assert row(said, kind) == "none yet", kind
    await fire(hass, topics.contact_event, contact_event("added", ALICE, ALICE_NODE))
    unanswered = {"event_type": "unanswered", "key": BOB, "prefix": BOB[:12], "name": "Bob"}
    await fire(hass, topics.telemetry_event, unanswered | {"state": "away"})
    setting = {"event_type": "drift", "setting": "name", "reason": None}
    await fire(hass, topics.setting_event, setting | {"live": "x", "desired": "y"})
    node = {"event_type": "new", "key": ZED, "prefix": ZED[:12], "name": None, "type": "chat"}
    await fire(hass, topics.node_event, node)
    command = {"event_type": "arm", "args": "now", "sender_key": BOB, "sender_name": "Bob"}
    await fire(hass, topics.command, command | {"sent_at": iso(time.time())})
    said = render(hass, latest)
    assert row(said, "Contact").startswith("<b><bdi>Alice</bdi></b> added to the radio · ")
    assert row(said, "Position and battery").startswith(
        "<b><bdi>Bob</bdi></b> stopped answering · "
    )
    assert row(said, "Radio settings").startswith("Radio name: changed on the radio · ")
    assert row(said, "New node").startswith(
        f"<b><bdi>{ZED[:8]}</bdi></b> heard for the first time · "
    )
    assert row(said, "Command").startswith("Bob: arm · ")
    await fire(hass, topics.availability, "offline")  # no "none yet" for what happened
    assert render(hass, latest).startswith(f"{GONE}\n<details>")
    assert problems(caplog) == []


async def test_latest_of_each_kind_shows_a_refused_command_with_its_reason_in_words(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """#141: the newest refused command, from the gateway's `refused_commands`, while it came
    after the newest accepted one: its sender and its reason in words, never its word (ADR 0009),
    also code_locked (#79); a reason added later stays a code. A message that is no command
    leaves it there (2.1 read it from `received`, which the next message of any kind replaced);
    a command accepted afterwards takes the row."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    latest = card(cards(loaded, "gateway"), LATEST)
    await fire(hass, topics.refused_commands, refused_document([]), retain=True)
    assert row(render(hass, latest), "Command") == "none yet"
    kept: list[Refusal] = []

    async def refuse(
        reason: str,
        key: str | None = BOB,
        name: str | None = "Bob",
        behind_s: float = 0,
        step_s: float = 1,
    ) -> str:
        freezer.tick(timedelta(seconds=step_s))
        kept.insert(0, Refusal(time.time() - behind_s, reason, BOB[:12], key, name))
        await fire(hass, topics.refused_commands, refused_document(kept[:REFUSALS_KEPT]))
        return row(render(hass, latest), "Command")

    async def accept(behind_s: float = 0, step_s: float = 1) -> str:
        """`behind_s`: the gateway's clock behind Home Assistant's."""
        freezer.tick(timedelta(seconds=step_s))
        command = {"event_type": "arm", "args": "now", "sender_key": BOB, "sender_name": "Bob"}
        at = iso(time.time() - behind_s)
        await fire(hass, topics.command, command | {"sent_at": at, "received_at": at})
        return row(render(hass, latest), "Command")

    assert (await refuse("code_locked")).startswith("Bob: command refused: too many wrong codes · ")
    assert (await accept()).startswith("Bob: arm · ")
    for reason, words in (
        ("code_invalid", "wrong code"),
        ("code_missing", "no code"),
        ("code_reused", "code used already"),
        ("replay", "an old command again"),
        ("sender_not_allowed", "sender not allowed"),
        ("code_unheard_of", "<code>code_unheard_of</code>"),
    ):
        said = await refuse(reason)
        assert said.startswith(f"Bob: command refused: {words} · "), reason
        assert "arm" not in said, reason
    assert (await refuse("sender_unknown", None, None)).startswith(
        f"{BOB[:8]}: command refused: sender not a contact · "  # the prefix it came with
    )
    message = InboundMessage(MessageKind.CONTACT, "Hello", 1_760_000_000, time.time())
    hello = received_payload(message, Contact(BOB, "Bob"), None)
    # a message that is no command; and one whose refusal is on `received` alone, as 2.1 read it
    for command in (None, {"word": "status", "accepted": False, "reason": "code_invalid"}):
        freezer.tick(timedelta(seconds=1))
        await fire(hass, topics.received, hello | {"command": command})
        assert row(render(hass, latest), "Command").startswith(
            f"{BOB[:8]}: command refused: sender not a contact · "
        ), command
    assert (await accept()).startswith("Bob: arm · ")
    await refuse("too_old")
    assert (await accept()).startswith("Bob: arm · ")
    # the gateway's clock a minute behind Home Assistant's: both times are the gateway's, so a
    # refusal after an accepted command shows, though it came before the command's event in
    # Home Assistant's time
    freezer.tick(timedelta(minutes=2))
    assert (await accept(60)).startswith("Bob: arm · ")
    assert (await refuse("replay", behind_s=60)).startswith(
        "Bob: command refused: an old command again · "
    )
    assert (await accept(60)).startswith("Bob: arm · ")
    # a refusal and an accepted command within one second, the times both documents carry: the
    # one Home Assistant got later counts
    freezer.move_to("2027-01-15T08:30:00+00:00")
    refused_now = "Bob: command refused: wrong code · "
    assert (await refuse("code_invalid", step_s=0.1)).startswith(refused_now)  # .1
    assert (await accept(step_s=0.3)).startswith("Bob: arm · ")  # .4
    assert (await refuse("code_invalid", step_s=0.3)).startswith(refused_now)  # .7
    assert (await accept(step_s=0.2)).startswith("Bob: arm · ")  # .9
    sensor = f"sensor.meshcore_home_gateway_{config.mqtt.node_id}_refused_commands"
    for forged in (["x", 1], "x", {"at": iso(time.time())}):  # no refusal, and no error
        hass.states.async_set(sensor, "unknown", {"commands": forged})
        assert row(render(hass, latest), "Command").startswith("Bob: arm · "), forged
    assert problems(caplog) == []


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("name", [*SHOWS_NOTHING, "Carol"])
async def test_latest_of_each_kind_names_the_key_when_a_name_shows_nothing(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    language: str,
    name: str,
) -> None:
    """A name of only invisible characters, such as a zero-width space or a Hangul filler,
    shows nothing: each row that names a node names it by its key then, as it does a node
    without a name (a contact's and a telemetry event's prefix, a new node's and a command
    sender's first 8 digits), never by an empty bold name (heard_nodes "full" sends the name
    of a new node since 2.2); a name that shows stays."""
    config = speaking(language, monkeypatch)
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    latest = card(cards(loaded, "gateway"), LATEST)
    shown = None if name in SHOWS_NOTHING else name
    added = contact_event("added", ZED, name=name, node_type=COMPANION)
    await fire(hass, topics.contact_event, added)
    unanswered = {"event_type": "unanswered", "key": ZED, "prefix": ZED[:12], "name": name}
    await fire(hass, topics.telemetry_event, unanswered | {"state": "away"})
    node = {"event_type": "new", "key": ZED, "prefix": ZED[:12], "name": name, "type": "chat"}
    await fire(hass, topics.node_event, node)
    refusal = Refusal(time.time(), "code_invalid", ZED[:12], ZED, name)
    await fire(hass, topics.refused_commands, refused_document([refusal]))
    said = render(hass, latest)
    first = f"<b><bdi>{shown or ZED[:12]}</bdi></b> "
    assert row(said, text_in(config, "Contact")).startswith(first), said
    assert row(said, text_in(config, "Position and battery")).startswith(first), said
    new = f"<b><bdi>{shown or ZED[:8]}</bdi></b> "
    assert row(said, text_in(config, "New node")).startswith(new), said
    refused = text_in(
        config,
        "{sender}: command refused: {reason}",
        sender=shown or ZED[:8],
        reason=text_in(config, "wrong code"),
    )
    assert row(said, text_in(config, "Command")).startswith(f"{refused} · "), said
    freezer.tick(timedelta(seconds=1))
    command = {"event_type": "arm", "args": "now", "sender_key": ZED, "sender_name": name}
    at = iso(time.time())
    await fire(hass, topics.command, command | {"sent_at": at, "received_at": at})
    accepted = text_in(config, "{sender}: {word}", sender=shown or ZED[:8], word="arm")
    assert row(render(hass, latest), text_in(config, "Command")).startswith(f"{accepted} · ")
    assert problems(caplog) == []


# --- Settings ----------------------------------------------------------------------------------


async def test_settings_read_the_configuration_the_gateway_announces(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The configuration document through the gateway's own
    discovery fills each card, the key of each setting in code: the chats with their kind and
    priority, the delivery code, who is asked, the contacts' controls, how the radio is reached,
    the managed profile in words (radio.profile.manage), whether commands need codes; the
    versions always."""
    more = '[messages]\nalert_targets = ["operator"]\nconfirm_nonce = true\n'
    more += '[radio.profile]\nmanage = "observe"\n'
    config = make_config(
        '[targets.alerts]\nchannel = 1\n[targets.operator]\ncontact = "' + ALICE + '"\n' + more
    )
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    document = config_document(time.time(), target_settings(config, RADIO), shown_settings(config))
    await fire(hass, topics.config, document, retain=True)
    view = cards(loaded, "settings")
    said = "\n".join(render(hass, c) for c in view if c["type"] == "markdown")
    assert '<div><ha-alert alert-type="info"><b>Set by your administrator.</b>' in said
    chats = row(said, "Chats")  # by their titles, as Chats names them, the alias in code
    assert chats == (
        "<b>Alerts</b> <code>alerts</code> (channel 1)<br>"
        "<b>Operator</b> <code>operator</code> (person) · sent first"
    )
    assert row(said, "Delivery code") == "on"
    assert row(said, "Position and battery asked from") == "only people turned on<br>persons"
    assert row(said, "Contact controls in Home Assistant") == "on"
    assert row(said, "Advert button in Home Assistant") == "on"
    assert "<code>[homeassistant]</code> <code>radio_controls</code>" in said
    assert row(said, "Connected by") == "network"
    open_link = (
        '<div><ha-alert alert-type="warning">The radio\'s network link has no password: anyone '
        "who reaches its port can control the radio."
    )
    assert open_link in said
    assert row(said, "Radio settings managed") == "only watched"
    assert row(said, "Command senders") == "1"
    assert row(said, "Command codes") == "off"
    assert "<code>[radio.profile]</code> <code>manage</code>" in said
    assert "<code>[commands]</code> <code>codes_file</code>" in said
    assert row(said, "This dashboard") == dashboard.__version__
    codes = document | {"commands": {"senders": 1, "codes": True, "reply": "none"}}
    await fire(
        hass, topics.config, codes | {"radio": document["radio"] | {"profile": {"manage": "auto"}}}
    )
    said = "\n".join(render(hass, c) for c in view if c["type"] == "markdown")
    assert row(said, "Command codes") == "on"
    assert row(said, "Radio settings managed") == (
        "managed on tested firmware, only watched on other firmware"
    )
    assert problems(caplog) == []


@pytest.mark.parametrize(
    ("homeassistant", "shown"),
    [
        ({"controls": True, "radio_controls": True}, "on"),
        ({"controls": True, "radio_controls": False}, "off"),
        ({"controls": False, "radio_controls": True}, "off"),
        ({"controls": True}, NONE),  # a gateway before 2.2 has no such key
    ],
)
async def test_settings_say_whether_the_advert_button_can_be_pressed(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    homeassistant: dict[str, bool],
    shown: str,
) -> None:
    """ADR 0033: off with `radio_controls` or `controls` off, as the button is unavailable
    then; on with both; a dash for a gateway whose document has no `radio_controls`."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    document = config_document(time.time(), target_settings(config, RADIO), shown_settings(config))
    document["homeassistant"] = {
        k: v
        for k, v in document["homeassistant"].items()
        if k not in ("controls", "radio_controls")
    } | homeassistant
    await fire(hass, topics.config, document, retain=True)
    said = "\n".join(render(hass, c) for c in cards(loaded, "settings") if c["type"] == "markdown")
    assert row(said, "Advert button in Home Assistant") == shown
    assert problems(caplog) == []


@pytest.mark.parametrize(
    ("types", "kinds"),
    [
        ('["chat"]', "persons"),
        ('["sensor"]', "sensors"),
        ('["chat", "sensor"]', "persons and sensors"),
    ],
)
async def test_settings_say_which_kinds_of_node_are_asked(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    types: str,
    kinds: str,
) -> None:
    """Settings, Privacy: which kinds of node are asked for their position and battery, as the
    configuration names them ([telemetry] ask_types)."""
    config = make_config(f"[telemetry]\nask_types = {types}\n")
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    document = config_document(time.time(), target_settings(config, RADIO), shown_settings(config))
    await fire(hass, topics.config, document, retain=True)
    said = "\n".join(render(hass, c) for c in cards(loaded, "settings") if c["type"] == "markdown")
    assert row(said, "Position and battery asked from") == f"only people turned on<br>{kinds}"
    assert problems(caplog) == []


@pytest.mark.parametrize(
    ("level", "kept"),
    [
        ("off", "not kept"),
        ("keys", "keys only"),
        ("full", "keys, names, times and signal"),
        (None, "keys, names, times and signal"),  # the default since 2.2 (ADR 0032)
    ],
)
async def test_settings_say_what_is_kept_of_the_nodes_heard_nearby(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    level: str | None,
    kept: str,
) -> None:
    """Settings, Privacy: what the gateway keeps of other people's radios, all of it for `full`
    ([contacts] heard_nodes)."""
    config = make_config("" if level is None else f'[contacts]\nheard_nodes = "{level}"\n')
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    document = config_document(time.time(), target_settings(config, RADIO), shown_settings(config))
    await fire(hass, topics.config, document, retain=True)
    said = "\n".join(render(hass, c) for c in cards(loaded, "settings") if c["type"] == "markdown")
    assert row(said, "Nodes heard nearby") == kept
    assert problems(caplog) == []


async def test_settings_mark_open_and_kept_recommendations(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0036: while a recommendation is open, a line at the top; under an open key what is
    recommended since when and why; under a kept one that it is kept on purpose; the others
    counted. The codes come from the config document's review, the texts from the dashboard."""
    config = make_config(
        '[messages]\nclean_received = false\n[contacts]\nheard_nodes = "keys"\n'
        '[settings]\nkept = ["contacts.heard_nodes@2.2.0"]\n'
    )  # with make_config's publish_rx_log = true, which Settings does not show
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    settings = {**shown_settings(config), "review": review_section(config)}
    document = config_document(time.time(), target_settings(config, RADIO), settings)
    await fire(hass, topics.config, document, retain=True)
    said = "\n".join(render(hass, c) for c in cards(loaded, "settings") if c["type"] == "markdown")
    assert (
        "1 setting differs from what this version recommends. Nothing is wrong, and nothing "
        "changes until your administrator decides."
    ) in said
    assert "1 more recommendation concerns a setting this page does not show." in said
    reason = (
        "Removes control, direction and hidden characters from received names and texts; emoji "
        "stay."
    )  # the row's explanation is the reason of the recommendation (ADR 0034): not again as Why
    assert (
        f"<td>Received names and texts cleaned</td><td>off<br><small>{reason} "
        "<code>[messages]</code> <code>clean_received</code></small>"
        "<br><small>Recommended since 2.3.0: on</small>"
        "<br><small>Your administrator decides at the next update, or now with the installer"
    ) in said
    assert said.count(reason) == 1
    assert (
        "<br><small>This value is kept on purpose by your administrator; another is "
        "recommended since 2.2.0.</small>"
    ) in said
    assert problems(caplog) == []


async def test_settings_say_that_taking_a_widening_recommendation_shares_more(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0036: *widens* counts the household's own data too, so the mark of a widening
    recommendation says that taking it keeps, shows or sends more than now, as the installer's
    dialog does, not whose data; its reason says what goes where."""
    config = make_config('[contacts]\nheard_nodes = "keys"\n')
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    settings = {**shown_settings(config), "review": review_section(config)}
    document = config_document(time.time(), target_settings(config, RADIO), settings)
    await fire(hass, topics.config, document, retain=True)
    said = "\n".join(render(hass, c) for c in cards(loaded, "settings") if c["type"] == "markdown")
    assert "Taking it keeps, shows or sends more than now." in cell(said, "Nodes heard nearby")
    assert "other people's data" not in said
    assert problems(caplog) == []


@pytest.mark.parametrize(
    ("more", "shown"),
    [
        ("", "shown 7 days"),
        ("[history]\npositions_days = 3\n", "shown 3 days"),
        ("[history]\nenabled = false\npositions_days = 3\n", "shown 7 days"),
        ("[telemetry]\nlast_known_days = 1\n", "shown for a day"),
        ("[telemetry]\nlast_known_days = 0\n", "not shown"),
    ],
)
async def test_settings_say_how_long_the_map_shows_where_a_silent_device_was_last(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    more: str,
    shown: str,
) -> None:
    """Settings, Privacy: `[telemetry] last_known_days`, while the history is on at most its
    `positions_days`, as the map shows it (ADR 0035)."""
    config = make_config(more)
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    document = config_document(time.time(), target_settings(config, RADIO), shown_settings(config))
    await fire(hass, topics.config, document, retain=True)
    said = "\n".join(render(hass, c) for c in cards(loaded, "settings") if c["type"] == "markdown")
    assert row(said, "Where a silent device was last") == shown
    assert "<code>[telemetry]</code> <code>last_known_days</code>" in said
    assert problems(caplog) == []


async def test_settings_mark_the_last_known_positions_and_the_update_check(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0036: an update without a person writes `last_known_days = 0` and `check = false`.
    Both settings have a row, Privacy's and Versions', which marks the recommendation, and the
    top line counts the two."""
    config = make_config("[telemetry]\nlast_known_days = 0\n[updates]\ncheck = false\n")
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    settings = {**shown_settings(config), "review": review_section(config)}
    assert {o["key"] for o in settings["review"]["open"]} == {
        "telemetry.last_known_days",
        "updates.check",
    }
    document = config_document(time.time(), target_settings(config, RADIO), settings)
    await fire(hass, topics.config, document, retain=True)
    said = "\n".join(render(hass, c) for c in cards(loaded, "settings") if c["type"] == "markdown")
    assert "2 settings differ from what this version recommends." in said
    assert said.count("Recommended since") == 2
    last = cell(said, "Where a silent device was last")
    assert last.startswith("not shown<br><small>")
    assert "<br><small>Recommended since 2.3.0: shown 7 days</small>" in last
    assert "Taking it keeps, shows or sends more than now." in last
    check = row(said, "Daily check for a new version")
    assert check.startswith("off<br><small>Recommended since 2.3.0: on</small>")
    assert "GitHub sees this home&#39;s address once a day." in check  # escaped, as every reason
    assert "Taking it keeps, shows or sends more than now." in check
    assert problems(caplog) == []


async def test_settings_say_when_the_gateway_sets_the_burst(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#181, ADR 0036: unset, the airtime row says that the gateway fits the bursts to the
    radio, from `state`; a burst set in the file is a recommendation left open, to let the
    gateway decide, with its reason."""
    derived, pinned = make_config(), make_config("[airtime]\nburst_s = 10\n")
    loaded = await made(hass, hass_ws_client, derived, tmp_path)
    topics = await gateway(hass, derived)
    said: dict[str, str] = {}
    for name, config, source in (("derived", derived, "derived"), ("set", pinned, "configured")):
        settings = {**shown_settings(config, 13.0), "review": review_section(config)}
        document = config_document(time.time(), target_settings(config, RADIO), settings)
        await fire(hass, topics.config, document, retain=name == "derived")  # then live
        state = state_document(known=True) | {"airtime_burst_source": source}
        await fire(hass, topics.state, state)
        available = hass.states.get("sensor.meshcore_home_gateway_radio1_airtime_available")
        assert available is not None
        assert available.attributes["burst_source"] == source
        markdown = [c for c in cards(loaded, "settings") if c["type"] == "markdown"]
        said[name] = "\n".join(render(hass, c) for c in markdown)
    fits = "<br><small>The gateway fits the bursts to this radio's settings.</small>"
    assert "36 s an hour, bursts of 13 s" + fits in said["derived"]
    assert "Recommended since" not in said["derived"].partition("bursts of 13 s")[2][:300]
    assert fits not in said["set"]
    assert (
        "<br><small>Recommended since 2.3.0: set by the gateway for this radio's settings"
        "</small><br><small>Why: The gateway fits it to the radio&#39;s settings"
    ) in said["set"]
    assert problems(caplog) == []


async def test_settings_without_the_configuration_say_what_is_missing(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without the gateway, its first card says so; a gateway before 2.1
    reports no settings: the card says so and what the dashboard can tell (the contacts'
    controls, the chats); the tables are empty; offline, a red line; the versions always."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    view = cards(loaded, "settings")
    first = card(view, WHO)
    tables = [c for c in view if shown_by_content(c)]
    assert len(tables) == 4
    assert render(hass, first).startswith(
        "<div>The gateway is not found: see the first line of Overview.</div>"
    )
    topics = await gateway(hass, config)
    viewer = await household_viewer(hass, hass_ws_client)
    settings = page(loaded, "settings")
    sections = [s for s in settings["sections"] if any(c in tables for c in s["cards"])]
    hass.states.async_remove(CONFIGURATION)
    said = render(hass, first)
    assert said.split("\n")[:2] == [
        (
            '<div><ha-alert alert-type="warning">This gateway does not report its settings: '
            "that needs version 2.1 or later. Ask your administrator to update the gateway."
            "</ha-alert></div>"
        ),
        "<div>Contact controls in Home Assistant: on. Chats: Alerts, My target, Operator.</div>",
    ]
    for table in tables:
        shows_nothing(hass, table)
    # no heading without its table: the section hides, as a section whose cards all hide
    assert [await viewer.shown(settings, s) for s in sections] == [False] * 4
    versions = render(hass, card(view, "Why versions matter"))
    assert row(versions, "Gateway") == state_document(known=True)["version"]
    await fire(hass, topics.config, config_document(time.time(), [], shown_settings(config)))
    assert [await viewer.shown(settings, s) for s in sections] == [True] * 4
    await fire(hass, topics.availability, "offline")
    assert render(hass, first).startswith(
        '<div><ha-alert alert-type="error">The gateway is offline. Its settings show again'
    )
    versions = render(hass, card(view, "Why versions matter"))
    assert versions.startswith(f"{GONE}\n<ul>")  # not a dash for the gateway's versions
    assert row(versions, "This dashboard") == dashboard.__version__
    assert "<li>Gateway: " not in versions
    assert [await viewer.shown(settings, s) for s in sections] == [False] * 4
    assert problems(caplog) == []


async def test_versions_name_a_newer_version_while_the_daily_check_found_one(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0040, amended: while the gateway's update entity is on, *Versions* names the newer
    version in one line after the gateway's own; its fold tells the administrator where Home
    Assistant lists it (ADR 0039, amended), a menu only for the administrator (rule 17). No line
    while none is found."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    versions = card(cards(loaded, "settings"), "Why versions matter")
    running = state_document(known=True)["version"]
    assert "Newer version" not in render(hass, versions)  # no check reported yet
    found = Release("9.0.0", False, "2027-01-10", (), (), True, "2026.10", (14,), ())
    checked = "2027-01-11T04:12:09+00:00"
    newer = update_document(running, (found, checked), None, i18n.ENGLISH)
    await fire(hass, topics.update, newer, retain=True)
    said = render(hass, versions)
    assert f"<li>Gateway: {running}</li><li>Newer version: 9.0.0</li>" in said
    where = (
        "For your administrator: Home Assistant lists a newer version under "
        "Settings › System › Updates, with what it brings."
    )
    assert f"<li>{where}</li>" in said
    await fire(hass, topics.update, update_document(running, (None, None), None, i18n.ENGLISH))
    assert "Newer version" not in render(hass, versions)
    assert problems(caplog) == []


# --- the map's hints -----------------------------------------------------------------------------


async def test_the_map_names_another_gateways_node_under_this_gateways_name(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Radio-2's Zed is another node than radio1's Zed, which got the tracker's ID
    first: radio-2's map lists radio1's tracker, and a yellow hint says so and links to the
    guide; radio1's map shows its own Zed and no hint."""
    config, other = make_config(), make_config(node_id="radio-2")
    first, second = Broker(), Broker()
    zed = household(Node(ZED, "Zed", COMPANION, position=HOME))
    impostor = household(Node(BOB, "Zed", COMPANION, position=HOME))
    contacts_of(config, tmp_path / "radio1", first).update(zed)
    contacts_of(other, tmp_path / "radio-2", second).update(impostor)
    files = {
        "mesh-radio1": dashboard.dashboard(config, tmp_path / "radio1")[0],
        "mesh-radio-2": dashboard.dashboard(other, tmp_path / "radio-2")[0],
    }
    loaded = await load(hass, hass_ws_client, files)
    await gateway(hass, config)
    await deliver(hass, config, first, zed)
    await gateway(hass, other)
    await deliver(hass, other, second, impostor)
    assert hass.states.get("device_tracker.mesh_zed_2") is not None
    hint = render(hass, card(cards(loaded["mesh-radio-2"], "map"), HINT)).split("\n")
    assert hint[0] == (  # radio-2's own Zed has no place on its map
        '<div><ha-alert alert-type="info">Not on this map: Zed. Ask your administrator to make '
        "the dashboard again.</ha-alert></div>"
    )
    assert hint[1].startswith(  # for the household, then for whoever can fix it
        '<div><ha-alert alert-type="warning"><b>This map shows Zed of another gateway under this '
        "gateway's names.</b><br>For your administrator: give each gateway a contact prefix of "
        'its own, then make this dashboard again. <a href="https://github.com/'
    )
    assert "#a-second-gateway" in hint[1]
    shows_nothing(hass, card(cards(loaded["mesh-radio1"], "map"), HINT))
    assert problems(caplog) == []


async def test_the_cards_that_read_the_registry_show_a_new_tracker_within_a_minute(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    freezer: FrozenDateTimeFactory,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The map's hint and Where everyone is, on the map and on Overview, find the
    trackers in the registry, which tells no listener. On a dashboard made without a tracker,
    each card, as the frontend subscribes to it, renders again within a minute after Alice and
    Bob got theirs, and names them."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)  # no tracker on its map
    await gateway(hass, config)
    watched = {
        "hint": card(cards(loaded, "map"), HINT),
        "map": card(cards(loaded, "map"), WHERE),
        "overview": card(cards(loaded, "overview"), WHERE),
    }
    fired = dict.fromkeys(watched, 0)

    def counting(name: str) -> Any:
        @callback
        def changed(event: Any, updates: Any) -> None:
            fired[name] += 1

        return changed

    subscriptions = [
        async_track_template_result(
            hass,
            [TrackTemplate(Template(found["content"], hass), {"config": found, "user": "Bob"})],
            counting(name),
        )
        for name, found in watched.items()
    ]
    await hass.async_block_till_done()
    assert render(hass, watched["map"]).startswith("<div>Nobody shares a position yet.")
    broker, mesh = Broker(), household(ALICE_NODE, Node(BOB, "Bob", COMPANION, position=HOME))
    contacts_of(config, tmp_path, broker).update(mesh)
    await deliver(hass, config, broker, mesh)
    # the clock moves on and the loop runs the timers then due after what it has ready:
    # async_fire_time_changed would run them first, the 10 s timeout of a discovery
    # subscription Home Assistant still makes before its waiting acknowledgement ("No ACK")
    freezer.tick(timedelta(minutes=1, seconds=1))
    await asyncio.sleep(0)
    await hass.async_block_till_done()
    for subscription in subscriptions:
        subscription.async_remove()
    assert all(fired.values()), fired
    assert render(hass, watched["hint"]).startswith(
        '<div><ha-alert alert-type="info">Not on this map: Alice, Bob.'
    )
    for name in ("map", "overview"):
        assert "<b><bdi>Bob</bdi></b>" in render(hass, watched[name]), name
    assert problems(caplog) == []


async def test_without_a_tracker_the_map_page_says_why_in_blue(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No tracker when the dashboard was made: a blue note says why and who makes it again,
    no GitHub alert (rule 11); Where everyone is below lists everyone with a position now."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    note = page(loaded, "map")["sections"][0]["cards"][0]
    assert note["type"] == "markdown"
    assert render(hass, note).startswith(
        '<div><ha-alert alert-type="info">Nobody had a position when this dashboard was made. '
        "People show here once your administrator makes the dashboard again.</ha-alert></div>"
    )
    broker, mesh = Broker(), household(ALICE_NODE)
    contacts_of(config, tmp_path, broker).update(mesh)
    await gateway(hass, config)
    await deliver(hass, config, broker, mesh)
    where = render(hass, card(cards(loaded, "map"), WHERE))
    assert where.startswith("<ul><li><b><bdi>Alice</bdi></b> · ")
    assert "./map" not in where  # the map's own copy has no link to itself
    assert problems(caplog) == []
