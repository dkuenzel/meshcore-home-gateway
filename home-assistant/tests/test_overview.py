"""The generated dashboard's Overview against the real Home Assistant: the status line, the problem
cards, Latest chats and Where everyone is (docs/home-assistant.md, Dashboard).

The household, the dashboard and the helpers are those of test_dashboard.py: the gateway's own
discovery and its contacts' devices, the cards rendered strictly as the frontend asks for them, a
household user's browser for what shows. Latest chats reads the gateway's message history, a
sensor of version 2.1: its tests say so and fail with a gateway that lacks it.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from test_contract import (
    PREFIX,
    TARGETS,
    fire,
    make_config,
    problems,
    published,
    state_document,
)
from visibility import household_viewer

from meshcore_home_gateway import __version__
from meshcore_home_gateway.config import Config, parse_config
from meshcore_home_gateway.config_view import shown_settings
from meshcore_home_gateway.core.mesh import Node
from meshcore_home_gateway.findings import CLOCK_OFF_S
from meshcore_home_gateway.findings_board import FindingsBoard
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.views import config_document, iso
from test_contact_devices import ALICE, ALICE_NODE, COMPANION, HILL_NODE, Broker
from test_dashboard import (
    BOB,
    CONFIGURATION,
    LANGUAGES,
    PENDING,
    card,
    cards,
    contacts_of,
    d9,
    deliver,
    documented,
    form_findings,
    gateway,
    household,
    listening,
    made,
    markdown,
    render,
    rendered,
    said,
    shows_nothing,
    speaking,
)

# the cards of Overview, by a part of their content
STATUS, LATEST, WHERE = "macro problem(v)", "./messages", "Why someone is missing"
# a problem card's first line names its class (rule 9 of the template)
CLASS = re.compile(r"\{#- problem: (\w+) -#\}")
FIRST = re.compile(r'<div><ha-alert alert-type="(\w+)"><b>(.*?)</b>(?:<br>| )(.*)</ha-alert></div>')
ORDER = [
    "taken_over",
    "degraded",
    "look_alike",
    "remote_cli",
    "advert_position",
    "profile",
    "telemetry",
    "clock",
    "full",
    "version",
]
LOOKS = "a1a1a1a1a1a1" + "0f" * 26  # a node whose first 6 key bytes are Alice's
STRANGER = "c4" * 32  # a node like no contact: a protected key's, as far as the cards know
MAJOR, MINOR = (int(n) for n in __version__.split(".")[:2])


def problem_cards(loaded: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {m.group(1): c for c in markdown(loaded) if (m := CLASS.match(c["content"]))}


def first(output: str) -> tuple[str, str, str]:
    """A card's coloured line: its alert type, its bold verdict and what follows."""
    match = FIRST.fullmatch(output.split("\n", maxsplit=1)[0])
    assert match, output
    return match.group(1), match.group(2), match.group(3)


def index(**more: Any) -> dict[str, Any]:
    """The contacts' index as the gateway publishes it (docs/mqtt-api.md, Contacts)."""
    empty: dict[str, Any] = {"total": 2, "max": 350, "manage": True, "manage_reason": None}
    for key in ("remote_cli", "advert_position", "advert_carries_position", "telemetry_excluded"):
        empty |= {key: [], f"{key}_total": 0}
    return empty | {"truncated": False, "contacts": []} | more


def health(**parts: Any) -> dict[str, Any]:
    """The state document with its health section; degraded when a part says so."""
    section = {
        "degraded": False,
        "history": "ok",
        "state_file": "ok",
        "exclusions": "ok",
        "errors_1h": 0,
        "loop_lag_max_s": 0.0,
        "events_dropped_1h": 0,
        "disk_free_mb": 5120,
    }
    return state_document(known=True) | {"queue": 0, "health": section | parts}


def usb() -> Config:
    """A gateway whose radio is on USB: no other client can take its link."""
    return parse_config(
        '[radio]\ntransport = "serial"\ndevice = "/dev/ttyUSB0"\n'
        f'[mqtt]\nhost = "broker.example.org"\nnode_id = "radio1"\ninsecure = true\n{TARGETS}'
    )


async def household_of(
    hass: HomeAssistant, hass_ws_client: Any, config: Config, tmp_path: Path, *nodes: Node
) -> tuple[dict[str, Any], Topics]:
    """The dashboard of a household of these contacts, loaded; the gateway online with them."""
    broker, mesh = Broker(), household(*nodes)
    contacts_of(config, tmp_path, broker).update(mesh)
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    await deliver(hass, config, broker, mesh)
    await fire(hass, topics.state, health(), retain=True)
    return loaded, topics


# --- the status line ----------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
async def test_the_status_line_says_how_the_gateway_is(  # noqa: PLR0915 - situation by situation
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    """Red, blue, yellow or green, the verdict on a line of its own and an action after it: not
    found, offline, the radio disconnected, taken over, no report yet, the problems by name,
    all fine. Every card renders strictly in each situation and listens to no domain."""
    config = speaking(language, monkeypatch)
    broker, mesh = Broker(), household(ALICE_NODE, HILL_NODE)
    contacts_of(config, tmp_path, broker).update(mesh)
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    status = card(loaded, STATUS)
    seen: dict[str, dict[str, str]] = {}
    tell = said(config, "If this lasts more than a few minutes, tell your administrator.")

    async def situation(name: str, kind: str, msgid: str, **values: str) -> str:
        seen[name] = rendered(hass, loaded)
        assert listening(hass, loaded) == [], name
        output = render(hass, status)
        assert first(output)[:2] == (kind, said(config, msgid, **values)), name
        return first(output)[2]

    after = await situation("no gateway", "error", "Gateway not found.")
    assert after.startswith(
        said(config, "This dashboard cannot reach the gateway. Tell your administrator.")
    )
    admin = (
        "For your administrator: Home Assistant has no entity of node {node}. Check MQTT "
        "discovery, or make this dashboard for the right node."
    )
    assert after.endswith(f"<small>{said(config, admin, node='radio1')}</small>")
    topics = await gateway(hass, config, online=False)
    assert (await situation("not online yet", "error", "Gateway offline.")).endswith(tell)
    await fire(hass, topics.availability, "offline", retain=True)
    assert (await situation("offline", "error", "Gateway offline.")).endswith(tell)
    await fire(hass, topics.availability, "online")
    assert (await situation("no report yet", "info", "No report yet.")).endswith(tell)
    await fire(hass, topics.state, state_document(known=False), retain=True)
    assert (await situation("radio disconnected", "error", "Radio disconnected.")).endswith(tell)
    board = FindingsBoard(config, lambda _: None, state_dir=None)
    board.radio_failed(replugged=True)  # fixed in the container's system: the administrator's
    board.radio_in_download_mode()  # fixed at the radio: by the household (ADR 0040, amended)
    await fire(hass, topics.findings, board.document(), retain=True)
    after = await situation("radio in its download mode", "error", "Radio disconnected.")
    assert after == " ".join(
        said(config, text)
        for text in (
            "The gateway runs but cannot reach its radio. Messages wait.",
            "The radio waits for a firmware upload: press its reset button.",
            "If this lasts more than a few minutes, tell your administrator.",
        )
    )
    board.radio_connected()
    await fire(hass, topics.findings, board.document(), retain=True)
    assert (await situation("radio disconnected", "error", "Radio disconnected.")).endswith(tell)
    await fire(hass, topics.state, health())
    await situation("all fine", "success", "All fine.")
    map_, gateway_, settings, help_ = (
        said(config, text) for text in ("Map", "Gateway", "Settings", "Help")
    )
    lines = render(hass, status).split("\n")
    assert len(lines) == 3
    assert lines[1] == (  # the way to the pages without a tab, outside the fold, the map first
        f'<div><a href="./map">{map_}</a> · <a href="./gateway">{gateway_}</a> · '
        f'<a href="./settings">{settings}</a> · <a href="./help">{help_}</a></div>'
    )
    assert lines[2].startswith("<details><summary>")
    # the queue sensor counts the messages behind the one being sent: never the status
    await fire(hass, topics.state, health() | {"queue": 3})
    await situation("queue sensor at 3", "success", "All fine.")
    await deliver(hass, config, broker, mesh)
    await fire(hass, topics.nodes, {"total": 1, "look_alike": [STRANGER], "look_alike_total": 1})
    one = said(config, "a node imitates a contact")
    await situation("one problem", "warning", "Needs a look: {first}.", first=one)
    await fire(hass, topics.contacts, index(remote_cli=[BOB], remote_cli_total=1), retain=True)
    await fire(hass, topics.state, health(degraded=True, errors_1h=2))
    fault = said(config, "a fault in the gateway")
    await situation(
        "three problems", "warning", "Needs a look: {first} and {more} more.", first=fault, more="2"
    )
    # red before yellow: another client took the radio's link
    await fire(hass, topics.state, health(degraded=True) | {"radio_link_contested": True})
    after = await situation("taken over", "error", "Radio taken over by another program.")
    assert after == said(config, "Act now: see the red card below.")
    await fire(hass, topics.state, health())
    await fire(hass, topics.nodes, {"total": 0, "look_alike": [], "look_alike_total": 0})
    await fire(hass, topics.contacts, index())
    starts = health() | {"telemetry": "paused", "telemetry_reason": "first_start"}
    await fire(hass, topics.state, starts)
    after = await situation("a blue note", "success", "All fine.")
    assert after.endswith(said(config, "One note below."))
    for name, outputs in seen.items():
        assert form_findings(outputs) == [], name
    assert problems(caplog) == []


async def test_messages_waiting_over_a_minute_are_counted_from_the_messages_on_their_way(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Blue for a message queued over a minute ago, also while the queue sensor reads 0 (the
    stuck message is the one being sent, #112); not for one sent and waiting for its
    confirmation as long."""
    config = make_config()
    loaded, _ = await household_of(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    assert hass.states.get(f"sensor.{PREFIX}_queue").state == "0"
    status = card(loaded, STATUS)
    old = iso(time.time() - 90)
    entry = {
        "id": "1a2b3c4d",
        "queued_at": old,
        "target": "alerts",
        "kind": "channel",
        "contact_key": None,
        "channel_index": 1,
        "name": "alerts",
        "text": "Gate open",
        "step": "sent",
        "attempt": 1,
        "max_attempts": 1,
    }
    documented(hass, PENDING, [entry])
    assert first(render(hass, status))[:2] == ("success", "All fine.")
    documented(hass, PENDING, [entry | {"step": "queued"}])
    waiting = "Messages waiting over a minute: {waiting}."
    assert first(render(hass, status))[:2] == ("info", said(config, waiting, waiting="1"))
    young = entry | {"step": "queued", "queued_at": iso(time.time() - 10)}
    documented(hass, PENDING, [young])
    assert first(render(hass, status))[:2] == ("success", "All fine.")
    documented(hass, PENDING, [entry | {"step": "queued"}, entry | {"id": "2b", "step": "queued"}])
    assert first(render(hass, status))[:2] == ("info", said(config, waiting, waiting="2"))
    assert problems(caplog) == []


# --- the problem cards --------------------------------------------------------------------------


async def test_each_problem_card_shows_while_its_problem_exists(  # noqa: PLR0915 - card by card
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One card per problem, in the status line's order, each empty (and hidden) while its
    problem does not exist and coloured while it does; a red card for a takeover."""
    config = make_config()
    loaded, topics = await household_of(
        hass, hass_ws_client, config, tmp_path, ALICE_NODE, Node(BOB, "Bob", COMPANION)
    )
    found = problem_cards(loaded)
    assert list(found) == ORDER
    viewer = await household_viewer(hass, hass_ws_client)
    overview = loaded["views"][0]
    for each in found.values():
        shows_nothing(hass, each)
        assert not await viewer.shown(overview, each)

    async def shown(name: str) -> tuple[str, str, str]:
        """The card's line, the only one of the cards that shows."""
        assert [n for n, c in found.items() if render(hass, c)] == [name]
        assert await viewer.shown(overview, found[name])
        lines = render(hass, found[name]).split("\n")
        assert lines[-1].startswith("<details><summary>")
        return first(render(hass, found[name]))

    await fire(hass, topics.state, health() | {"radio_link_contested": True})
    kind, verdict, _ = await shown("taken_over")
    assert kind == "error"
    assert verdict.startswith("Another program took over the radio's link, since ")
    await fire(hass, topics.state, health(degraded=True, history="broken", disk_free_mb=50))
    kind, verdict, after = await shown("degraded")
    parts = "message history broken, disk almost full"
    assert (kind, verdict) == ("warning", f"The gateway runs with a fault: {parts}.")
    assert after.endswith('<br><a href="./gateway">Gateway: Health</a>')
    await fire(hass, topics.state, health())
    await fire(hass, topics.nodes, {"total": 1, "look_alike": [STRANGER], "look_alike_total": 1})
    assert await shown("look_alike") == (
        "warning",
        "A node nearby imitates a contact: c4c4c4c4.",
        "Do not trust a message only because its name looks known.",
    )
    await fire(hass, topics.nodes, {"total": 0, "look_alike": [], "look_alike_total": 0})
    await fire(hass, topics.contacts, index(remote_cli=[BOB], remote_cli_total=1), retain=True)
    assert (await shown("remote_cli"))[1] == "Bob may control this home's radio over the air."
    many = [BOB, ALICE, STRANGER, "d6" * 32]
    await fire(hass, topics.contacts, index(advert_carries_position=many))
    await fire(
        hass, topics.contacts, index(advert_carries_position=many, advert_carries_position_total=5)
    )
    assert (await shown("advert_position"))[1:] == ("What to do:", ON_EACH)
    rows = render(hass, found["advert_position"]).split("\n")[1]
    for name in ("Bob", "Alice", "c4c4c4c4", "d6d6d6d6"):  # no heard time known: each counts
        assert f"<li><b><bdi>{name}</bdi></b><br>its adverts carry its position" in rows
    assert "<li>and 1 more</li>" in rows
    await fire(hass, topics.contacts, index())
    await fire(hass, topics.settings, {"status": "drift"}, retain=True)
    kind, verdict, after = await shown("profile")
    assert (kind, verdict) == ("warning", "Someone changed the radio's settings.")
    assert after.endswith('<a href="./gateway">Gateway: Radio settings</a>')
    await fire(hass, topics.settings, {"status": "ok"})
    for reason, kind, verdict in (
        (
            "auto_add",
            "warning",
            "Asking for position and battery is paused: the radio adds contacts by itself.",
        ),
        ("first_start", "info", "Asking for position and battery starts within the hour."),
        (
            "radio_airtime",
            "info",
            "Asking for position and battery is paused: the radio sent a lot in the last hour.",
        ),
        ("a_reason_of_later", "warning", "Asking for position and battery is paused."),
    ):
        await fire(
            hass, topics.state, health() | {"telemetry": "paused", "telemetry_reason": reason}
        )
        assert (await shown("telemetry"))[:2] == (kind, verdict), reason
    assert "<code>a_reason_of_later</code>" in render(hass, found["telemetry"])
    await fire(
        hass, topics.state, health() | {"telemetry": "paused", "telemetry_reason": "no_radio"}
    )
    shows_nothing(hass, found["telemetry"])  # the status line says the radio is away
    # off beyond the bound of the gateway's finding (ADR 0040, amended), and on time up to it
    for offset, verdict in (
        (CLOCK_OFF_S + 1, "The radio's clock is 1 min ahead."),
        (900, "The radio's clock is 15 min ahead."),
        (-3 * 3600 - 60, "The radio's clock is 3 h behind."),
        (4 * 86400, "The radio's clock is 4 days ahead."),
    ):
        await fire(hass, topics.state, health() | {"radio_clock_offset_s": offset})
        assert (await shown("clock"))[1] == verdict, offset
        status = first(render(hass, card(loaded, STATUS)))
        assert status[:2] == ("warning", "Needs a look: the radio's clock."), offset
    for offset in (CLOCK_OFF_S, -CLOCK_OFF_S):
        await fire(hass, topics.state, health() | {"radio_clock_offset_s": offset})
        shows_nothing(hass, found["clock"])
    await fire(hass, topics.contacts, index(total=350))
    kind, verdict, after = await shown("full")
    assert verdict == "The contact table is full: 350 of 350."
    assert after.endswith('<a href="./contacts">Contacts</a>')
    await fire(hass, topics.contacts, index())
    assert [n for n, c in found.items() if render(hass, c)] == []
    assert problems(caplog) == []


# the advert-position card: what to do, and what the gateway goes by (owner feedback on 2.1.0);
# the status line names the problem, the card who and what to do, never the problem again (#168)
ON_EACH = (
    "On each device whose adverts carry its position, make sure in the MeshCore app that sharing "
    "the location in adverts is off, then send an advert near this home's radio."
)
NOT_NEEDED = (
    "The household's map does not need it: the gateway asks for positions privately (Ask for "
    "position and battery)."
)
GOES_BY = (
    "The gateway reads each advert. Until it has read a device's newest advert, for example one "
    "sent while the gateway was stopped for an update or a restart, it goes by the position this "
    "home's radio still remembers for that device: from an older advert, or written by another "
    "app. The radio keeps that position after sharing is switched off."
)
GOES = "The card goes once the gateway has read an advert without a position."
# the radio's record keeps the old position: an advert the gateway misses later brings it back
COMES_BACK = (
    "It can come back after an update or a restart, as long as this home's radio remembers the "
    "old position."
)
# a device not heard for a day most likely broadcasts nothing: silent, with its age, and no
# problem (#168); the time is beside the line, not in it
SILENT = (
    "A device not heard for over a day, no advert, no message, no answer, is listed as not "
    "heard: most likely it broadcasts nothing now, and it is no problem. The line under it says "
    "that its adverts carried its position until it was last heard; the time beside it says when "
    "that was. It may be switched off, out of range, or flashed again with a new key; once it is "
    "heard again, the gateway reads its next advert."
)
# one the gateway has not heard since it became a contact: listed as not heard yet
NEVER = "A device the gateway has not heard since it became a contact is listed as not heard yet."
# only the time the gateway listens counts (ADR 0035); an advert whose report the radio dropped,
# which an advert from it settles
UNHEARD = (
    "Only the time the gateway listens counts: while it is stopped or its radio is away, it hears "
    "nothing, so a device is listed as not heard only after a day of listening without a word "
    "from it. An advert this home's radio took but did not pass on to the gateway, as can happen "
    "over a network link, does not count as heard: if a device listed as not heard is on, send "
    "an advert from it near this home's radio."
)
# the blue note over silent devices only
QUIET = (
    "A device the gateway has not heard for that long most likely broadcasts nothing now. When "
    "it is heard again, the gateway reads its next advert."
)


@pytest.mark.parametrize("language", LANGUAGES)
async def test_the_advert_position_card_says_what_the_gateway_goes_by(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    """The warning stays certain, as ADR 0025 errs to warn. What to do covers a device that
    still shares and one whose newest advert the gateway has not read (an advert made while it
    was stopped, the owner's case after an update): make sure the setting is off, then send an
    advert near the radio. What this means says what the gateway goes by until then, when the
    card goes, and that it can come back while the radio remembers the old position."""
    config = speaking(language, monkeypatch)
    loaded, topics = await household_of(
        hass, hass_ws_client, config, tmp_path, ALICE_NODE, Node(BOB, "Bob", COMPANION)
    )
    advert = problem_cards(loaded)["advert_position"]
    await fire(
        hass, topics.contacts, index(advert_carries_position=[BOB], advert_carries_position_total=1)
    )
    lines = render(hass, advert).split("\n")
    verdict = said(config, "What to do:")
    assert first(lines[0]) == ("warning", verdict, said(config, ON_EACH))
    carry = said(config, "its adverts carry its position")
    assert lines[1] == f"<ul><li><b><bdi>Bob</bdi></b><br>{carry}</li></ul>"  # never heard: no time
    lines = lines[:1] + lines[2:]
    paragraphs = "".join(
        f"<p>{' '.join(said(config, text) for text in texts)}</p>"
        for texts in ((NOT_NEEDED,), (GOES_BY,), (GOES, COMES_BACK), (SILENT, NEVER), (UNHEARD,))
    )
    summary = said(config, "What this means")
    assert lines[1:] == [f"<details><summary>{summary}</summary>{paragraphs}</details>"]
    assert problems(caplog) == []


@pytest.mark.parametrize("language", LANGUAGES)
async def test_a_companion_not_heard_for_a_day_is_silent_and_leaves_the_advert_problem(  # noqa: PLR0915 - step by step
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    """#168: a companion that is no longer heard says so, and that takes precedence over the
    position in its last advert. The gateway decides it (ADR 0035): one it has not heard for a
    day while it listened is not `recent`, and leaves the Overview problem *a position broadcast
    to everyone*: silent, it broadcasts nothing. Its row says how long it has not been heard and
    since when, by its *Last heard*; the advert fact stays under it, muted and dated; one never
    heard is not heard yet. With only silent companions the card is a blue note, which the
    status line counts. The status line names the problem once; the card names who and what to
    do, never the problem again. A companion heard again counts again. Beyond the gateway's
    list the recent ones count; an index of a gateway before 2.3 has no recent ones, and then
    every companion counts (the list errs to warn, ADR 0025). Devices beyond the list, with no
    listed device heard, have a row of their own, not "and 1 more" after nothing."""
    config = speaking(language, monkeypatch)
    broker, mesh = Broker(), household(ALICE_NODE, Node(BOB, "Bob", COMPANION))
    contacts_of(config, tmp_path, broker).update(mesh)
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    topics = await gateway(hass, config)
    await deliver(hass, config, broker, mesh)
    await fire(hass, topics.state, health(), retain=True)
    status, advert = card(loaded, STATUS), problem_cards(loaded)["advert_position"]
    now = time.time()

    async def heard(key: str, ago: float | None) -> float | None:
        at = None if ago is None else now - ago
        document = published(mesh.contacts[key], telemetry_state="answering")
        await fire(hass, topics.contact(key), document | {"heard_at": iso(at) if at else None})
        return at

    problem = said(config, "a position broadcast to everyone")
    carry = said(config, "its adverts carry its position")
    carried = said(config, "its adverts carried its position until then")
    bob_at = await heard(BOB, 2 * 60)
    alice_at = await heard(ALICE, 3 * 86400 + 3600)
    assert bob_at is not None
    assert alice_at is not None

    def told(recent: list[str], recent_total: int | None = None, total: int = 2) -> dict[str, Any]:
        """The index: the companions whose adverts carry their position, and of them those the
        gateway heard within the day while it listened."""
        return index(
            advert_carries_position=[BOB, ALICE],
            advert_carries_position_total=total,
            advert_carries_position_recent=recent,
            advert_carries_position_recent_total=(
                len(recent) if recent_total is None else recent_total
            ),
        )

    await fire(hass, topics.contacts, told([BOB]), retain=True)
    bob = said(config, "heard {heard}", heard=d9(config, bob_at, now))
    alice_heard = said(config, "heard {heard}", heard=d9(config, alice_at, now))
    assert first(render(hass, status))[:2] == (
        "warning",
        said(config, "Needs a look: {first}.", first=problem),
    )
    lines = render(hass, advert).split("\n")
    assert first(lines[0]) == ("warning", said(config, "What to do:"), said(config, ON_EACH))
    alice = said(config, "since {since}", since=d9(config, alice_at, now))
    silent = said(config, "not heard for {days} days", days="3")
    assert lines[1] == (  # heard first; the silent one muted under them, with its age
        f"<ul><li><b><bdi>Bob</bdi></b><br>{carry} · <small>{bob}</small></li>"
        f"<li><b><bdi>Alice</bdi></b><br>{silent} · <small>{alice}</small><br>"
        f"<small>{carried}</small></li></ul>"
    )
    for line in lines:  # one cause, one message: the card does not say the problem again
        assert problem not in line
        assert "broadcast their position" not in line
    assert lines[-1].startswith("<details><summary>")

    # an index of a gateway before 2.3 tells no recent ones: every companion counts
    earlier = index(advert_carries_position=[BOB, ALICE], advert_carries_position_total=2)
    await fire(hass, topics.contacts, earlier)
    assert first(render(hass, status))[0] == "warning"
    assert render(hass, advert).split("\n")[1] == (
        f"<ul><li><b><bdi>Bob</bdi></b><br>{carry} · <small>{bob}</small></li>"
        f"<li><b><bdi>Alice</bdi></b><br>{carry} · <small>{alice_heard}</small></li></ul>"
    )

    await heard(BOB, 86400 + 60)  # Bob silent too: no problem, a blue note the status counts
    await fire(hass, topics.contacts, told([]))
    after = first(render(hass, status))
    assert after[:2] == ("success", said(config, "All fine."))
    assert after[2].endswith(said(config, "One note below."))
    lines = render(hass, advert).split("\n")
    verdict = said(config, "Not heard for over a day.")
    assert first(lines[0]) == ("info", verdict, said(config, QUIET))
    assert said(config, "not heard for a day") in lines[1]
    assert said(config, "not heard for {days} days", days="3") in lines[1]
    assert carry not in lines[1]
    assert lines[1].count(carried) == 2

    await heard(ALICE, 60)  # heard again: it counts again
    await fire(hass, topics.contacts, told([ALICE]))
    assert first(render(hass, status))[0] == "warning"
    assert first(render(hass, advert))[0] == "warning"
    await heard(ALICE, None)  # never heard: not heard yet, no problem
    await fire(hass, topics.contacts, told([]))
    assert first(render(hass, status))[0] == "success"
    lines = render(hass, advert).split("\n")
    assert f"<li><b><bdi>Alice</bdi></b><br>{said(config, 'not heard yet')}</li>" in lines[1]
    assert lines[1].count(carried) == 1
    await heard(ALICE, 2 * 86400)
    await fire(hass, topics.contacts, told([], recent_total=1, total=3))  # one beyond, recent
    assert first(render(hass, status))[0] == "warning"
    lines = render(hass, advert).split("\n")  # no device named above it: an item of its own
    assert first(lines[0])[0] == "warning"
    one = said(config, "A device not listed here: its adverts carry its position")
    assert lines[1].startswith(f"<ul><li>{one}</li><li><b><bdi>Bob</bdi></b>")
    assert said(config, "and {more} more", more="1") not in lines[1]
    await fire(hass, topics.contacts, told([], recent_total=2, total=4))
    two = said(
        config, "{more} devices not listed here: their adverts carry their position", more="2"
    )
    assert f"<li>{two}</li>" in render(hass, advert)
    await heard(ALICE, 60)  # after a device heard, the rest is "and 2 more"
    await fire(hass, topics.contacts, told([ALICE], recent_total=3, total=4))
    lines = render(hass, advert).split("\n")
    assert f"<li>{said(config, 'and {more} more', more='2')}</li>" in lines[1]
    assert two not in lines[1]
    await fire(hass, topics.contacts, index())
    shows_nothing(hass, advert)
    assert first(render(hass, status))[:2] == ("success", said(config, "All fine."))
    assert listening(hass, loaded) == []
    assert problems(caplog) == []


async def test_the_clock_card_says_the_gateway_leaves_the_clock_while_set_clock_is_off(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The gateway reports the radio's clock offset whatever `[radio] set_clock` says, and with
    it off neither moves the clock nor restarts the radio (radio/session.py): the card says so
    from the configuration document, naming the key; with it on, and while the gateway does not
    say, how the gateway keeps the clock."""
    config = make_config()
    loaded, topics = await household_of(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    clock = problem_cards(loaded)["clock"]
    await fire(hass, topics.state, health() | {"radio_clock_offset_s": 900})
    keeps = render(hass, clock)
    assert first(keeps)[1] == "The radio's clock is 15 min ahead."
    assert "moves the clock forward" in keeps
    settings = shown_settings(config)
    for set_clock in (False, True):
        radio = settings["radio"] | {"set_clock": set_clock}
        document = config_document(time.time(), [], settings | {"radio": radio})
        await fire(hass, topics.config, document, retain=not set_clock)  # only the first (fire)
        said = render(hass, clock)
        assert first(said)[1] == "The radio's clock is 15 min ahead.", set_clock
        leaves = "The gateway does not set this radio's clock" in said
        assert leaves == (not set_clock), said
        assert ("<code>[radio]</code> <code>set_clock</code>" in said) == leaves
        assert ("moves the clock forward" in said) == set_clock
    assert problems(caplog) == []


async def test_a_look_alike_is_named_after_the_contact_it_imitates(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A heard node whose first 12 key digits are Alice's imitates Alice: the card says her name,
    which the household knows, and its first 8 digits for a node that resembles no contact of
    this gateway, such as a protected key."""
    config = make_config()
    loaded, topics = await household_of(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    look = problem_cards(loaded)["look_alike"]
    await fire(
        hass, topics.nodes, {"total": 2, "look_alike": [LOOKS, STRANGER], "look_alike_total": 2}
    )
    verdict = first(render(hass, look))[1]
    assert verdict == "A node nearby imitates a contact: Alice, c4c4c4c4."
    assert ALICE[:8] not in verdict
    assert problems(caplog) == []


@pytest.mark.parametrize(
    "running",
    [
        __version__,  # the version the dashboard was made by: nothing
        f"{MAJOR}.{MINOR}.9",  # a patch release of the same minor version
        f"{MAJOR}.{MINOR}.0rc1",
        f"{MAJOR - 1}.9.9",  # an older one, after a roll back
        f"{MAJOR}.{MINOR + 1}.0",
        f"{MAJOR + 8}.0.0",  # 10 > 2
        "dev",
    ],
)
async def test_the_version_card_shows_for_any_other_version(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    running: str,
) -> None:
    """A gateway of another version than the dashboard's, older or newer, a patch release
    too: one message, make the dashboard again, as after every update (docs/home-assistant.md,
    Dashboard); with the command for the administrator in its fold."""
    config = make_config()
    loaded, topics = await household_of(hass, hass_ws_client, config, tmp_path)
    version = problem_cards(loaded)["version"]
    await fire(hass, topics.state, health() | {"version": running})
    status = first(render(hass, card(loaded, STATUS)))
    if running == __version__:
        shows_nothing(hass, version)
        assert status[:2] == ("success", "All fine.")
        return
    kind, verdict, after = first(render(hass, version))
    made_for = f"This dashboard was made for version {__version__}; the gateway runs {running}."
    assert (kind, verdict, after) == (
        "warning",
        made_for,
        "Ask your administrator to make the dashboard again.",
    )
    other = "the dashboard and the gateway are of different versions"
    assert status[:2] == ("warning", f"Needs a look: {other}.")
    assert "<code>meshcore-home-gateway dashboard</code>" in render(hass, version)
    assert problems(caplog) == []


@pytest.mark.parametrize("radio", ["tcp", "usb"])
async def test_a_takeover_turns_the_status_red_over_tcp_and_never_over_usb(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    radio: str,
) -> None:
    """Over TCP the takeover is red in the status line and in its card; over USB no
    other client can take the link, and its card shows nothing."""
    config = make_config() if radio == "tcp" else usb()
    loaded, topics = await household_of(hass, hass_ws_client, config, tmp_path)
    await fire(hass, topics.state, health() | {"radio_link_contested": True})
    taken = problem_cards(loaded)["taken_over"]
    status = first(render(hass, card(loaded, STATUS)))
    if radio == "tcp":
        assert status[:2] == ("error", "Radio taken over by another program.")
        assert first(render(hass, taken))[0] == "error"
    else:
        assert status[:2] == ("success", "All fine.")
        shows_nothing(hass, taken)
    assert problems(caplog) == []


# --- Latest chats and Where everyone is ---------------------------------------------------------


async def test_where_everyone_is_lists_the_contacts_with_a_position(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each contact device of this gateway with a tracker, in words: at home first, then by the
    latest change; without one, what to do; and the way to the map."""
    config = make_config()
    empty, _ = await household_of(hass, hass_ws_client, config, tmp_path / "none")
    assert render(hass, card(cards(empty, "overview"), WHERE)).split("\n")[:2] == [
        (
            "<div>Nobody shares a position yet. Turn on Ask for position and battery for a "
            "person who agrees (Contacts).</div>"
        ),
        '<div><a href="./map">Open the map</a></div>',
    ]
    loaded, _ = await household_of(hass, hass_ws_client, config, tmp_path, ALICE_NODE, HILL_NODE)
    last = "sensor.mesh_alice_last_position"
    assert hass.states.get(last) is not None  # a companion's, not the repeater's

    def rows() -> list[tuple[str, str]]:
        where = render(hass, card(cards(loaded, "overview"), WHERE))
        found = re.findall(r"<li><b><bdi>(.*?)</bdi></b> · (.*?)</li>", where)
        # a time three hours ago is yesterday's in the first three hours of the test's day
        return [(name, re.sub(r"(?:yesterday )?\d\d:\d\d", "10:31", said)) for name, said in found]

    def reported(ago_s: float, **attributes: Any) -> None:  # Alice's Last known position
        hass.states.async_set(last, iso(time.time() - ago_s), attributes)

    hass.states.async_set(last, "unknown")  # current
    hass.states.async_set("device_tracker.mesh_hilltop", "not_home")
    hass.states.async_set("device_tracker.mesh_alice", "Work")  # another zone: its name
    assert rows() == [  # the latest change first
        ("Alice", "at Work · <small>since 10:31</small>"),
        ("Hilltop", "away · <small>since 10:31</small>"),
    ]
    hass.states.async_set("device_tracker.mesh_hilltop", "home")
    assert [name for name, _ in rows()] == ["Hilltop", "Alice"]  # at home first
    reported(3 * 3600)  # ageing: the place, then when it was reported
    assert rows()[1] == ("Alice", "at Work · <small>position from 10:31</small>")
    hass.states.async_set("device_tracker.mesh_alice", "unavailable")  # last known
    reported(3 * 3600 + 60, latitude=48.0, longitude=11.0)
    assert rows()[1] == ("Alice", "<small>last known 3 h ago</small>")
    for ago_s, words in [(600, "10 min"), (86400 + 60, "a day"), (3 * 86400 + 60, "3 days")]:
        reported(ago_s, latitude=48.0, longitude=11.0)
        assert rows()[1] == ("Alice", f"<small>last known {words} ago</small>")
    # with the name of the smallest zone it lies in, about 55 m from the centres; a smaller zone
    # 167 m away and a passive one do not count
    zone = {"latitude": 48.0005, "longitude": 11.0, "passive": False}
    hass.states.async_set("zone.town", "0", zone | {"radius": 5000, "friendly_name": "Town"})
    hass.states.async_set("zone.garden", "0", zone | {"radius": 100, "friendly_name": "Garden"})
    far = zone | {"latitude": 48.0015, "radius": 80, "friendly_name": "Shed"}
    hass.states.async_set("zone.shed", "0", far)
    hass.states.async_set("zone.quiet", "0", zone | {"radius": 70, "passive": True})
    reported(600, latitude=48.0, longitude=11.0)
    assert rows()[1] == ("Alice", "<small>last known 10 min ago · at Garden</small>")
    home = hass.states.get("zone.home")
    assert home is not None
    reported(600, latitude=home.attributes["latitude"], longitude=home.attributes["longitude"])
    assert rows()[1] == ("Alice", "<small>last known 10 min ago · at home</small>")
    hass.states.async_set(last, "unknown")  # no position: the reason is in the fold
    assert rows()[1] == ("Alice", "no position")
    hass.states.async_set("device_tracker.mesh_alice", "unknown")
    assert rows()[1] == ("Alice", "no position")
    # a contact without the sensor, as from a gateway before 2.3
    hass.states.async_set("device_tracker.mesh_hilltop", "unavailable")
    assert ("Hilltop", "position not current · <small>since 10:31</small>") in rows()
    hass.states.async_set("device_tracker.mesh_hilltop", "unknown")
    assert ("Hilltop", "no position yet · <small>since 10:31</small>") in rows()
    assert problems(caplog) == []


async def test_where_everyone_is_says_first_that_a_companion_was_not_heard(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0035, What the dashboard shows: a companion's presence comes first, as on Contacts,
    and its position after it, in the words it had: one cause, one message. On Overview and on
    Map alike; a heard companion, and one whose gateway tells no presence (before 2.3), as
    before."""
    config = make_config()
    loaded, _ = await household_of(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    tracker, last = "device_tracker.mesh_alice", "sensor.mesh_alice_last_position"
    now = time.time()

    def rows() -> list[tuple[str, str]]:
        found = []
        for view in ("overview", "map"):
            where = render(hass, card(cards(loaded, view), WHERE))
            found += re.findall(r"<li><b><bdi>(.*?)</bdi></b> · (.*?)</li>", where)
        assert found[0] == found[1]  # the same row on both
        # a time three hours ago is yesterday's in the first three hours of the test's day
        return [
            (name, re.sub(r"(?:yesterday )?\d\d:\d\d", "10:31", said)) for name, said in found[:1]
        ]

    def presence(state: str, ago_s: float | None) -> None:  # Alice's Heard and Last heard
        options = {"options": ["heard", "quiet", "long_quiet", "never"], "recent": False}
        hass.states.async_set("sensor.mesh_alice_heard", state, options)
        at = iso(now - ago_s) if ago_s is not None else "unknown"
        hass.states.async_set("sensor.mesh_alice_last_heard", at, {"device_class": "timestamp"})

    hass.states.async_set(tracker, "Work")
    hass.states.async_set(last, "unknown")
    presence("heard", 120)
    assert rows() == [("Alice", "at Work · <small>since 10:31</small>")]
    hass.states.async_set(tracker, "unavailable")  # quiet: its position last known
    hass.states.async_set(last, iso(now - 3 * 3600 - 60), {"latitude": 48.0, "longitude": 11.0})
    presence("quiet", 3 * 3600 + 60)
    assert rows() == [("Alice", "not heard for 3 h · <small>last known 3 h ago</small>")]
    hass.states.async_set(last, "unknown")  # past the horizon: no position
    presence("long_quiet", 3 * 86400 + 60)
    assert rows() == [("Alice", "not heard for 3 days · no position")]
    hass.states.async_set(tracker, "unknown")
    presence("never", None)
    assert rows() == [("Alice", "not heard yet · no position")]
    presence("unknown", 3 * 86400 + 60)  # a gateway before 2.3 tells no presence
    assert rows() == [("Alice", "no position")]
    assert problems(caplog) == []


async def test_the_map_says_how_long_a_last_known_position_shows(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The help of the map says the horizon in effect: `last_known_days`, while the history is
    on at most its `positions_days`; at 0, and from a gateway before 2.3, the sentence of 2.2."""
    config = make_config()
    loaded, _ = await household_of(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    old = "A device whose position is not current has no marker, only its line"

    def horizon(telemetry: dict[str, Any], **history: Any) -> str:
        hass.states.async_set(
            CONFIGURATION, iso(time.time()), {"telemetry": telemetry, "history": history}
        )
        shown = render(hass, card(cards(loaded, "map"), "How to read the map"))
        new = re.search(r"in blue-grey with a clock, for (.*?)\.</li>", shown)
        return new.group(1) if new else ("old" if old in shown else shown)

    assert horizon({"enabled": True, "last_known_days": 7}, enabled=False) == "7 days"
    assert horizon({"last_known_days": 7}, enabled=True, positions_days=3) == "3 days"
    assert horizon({"last_known_days": 7}, enabled=True, positions_days=30) == "7 days"
    assert horizon({"last_known_days": 1}) == "a day"
    assert horizon({"last_known_days": 7}, enabled=True, positions_days=1) == "a day"
    assert horizon({"last_known_days": 0}) == "old"
    assert horizon({"enabled": True}) == "old"  # a gateway before 2.3
    hass.states.async_remove(CONFIGURATION)
    assert old in render(hass, card(cards(loaded, "map"), "How to read the map"))
    assert problems(caplog) == []


async def test_where_everyone_is_names_the_administrator_when_asking_is_off(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With telemetry off in the gateway's configuration, no switch helps: the line names the
    administrator. The configuration sensor's state as the gateway of 2.1 announces it,
    its document as the attributes."""
    config = make_config()
    loaded, _ = await household_of(hass, hass_ws_client, config, tmp_path)
    hass.states.async_set(CONFIGURATION, iso(time.time()), {"telemetry": {"enabled": True}})
    assert render(hass, card(cards(loaded, "overview"), WHERE)).startswith(
        "<div>Nobody shares a position yet. Turn"
    )
    hass.states.async_set(CONFIGURATION, iso(time.time()), {"telemetry": {"enabled": False}})
    assert render(hass, card(cards(loaded, "overview"), WHERE)).startswith(
        "<div>Nobody shares a position yet. Asking for position and battery is off in this "
        "home's settings (your administrator).</div>"
    )
    assert problems(caplog) == []


async def test_latest_chats_need_a_gateway_of_2_1_and_name_whom_to_ask(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without the gateway the card points to the status line, and so does Where everyone is,
    since no switch helps then; with a gateway that has no message history (before 2.1) it says
    what the administrator does."""
    config = make_config()
    loaded = await made(hass, hass_ws_client, config, tmp_path)
    latest = card(cards(loaded, "overview"), LATEST)
    for found in (latest, card(cards(loaded, "overview"), WHERE)):
        assert render(hass, found).startswith(
            "<div>The gateway is not found: see the first line of Overview.</div>"
        )
    await gateway(hass, config)
    hass.states.async_remove(f"sensor.{PREFIX}_message_history")  # a gateway of 2.0 has none
    assert render(hass, latest).startswith(
        "<div>Chats need gateway version 2.1 or later. Ask your administrator to update the "
        "gateway.</div>"
    )
    assert problems(caplog) == []
