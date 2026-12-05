"""*Enrolling* and *Enrolling: 30 minutes more* against the real Home Assistant MQTT integration
(ADR 0038, docs/home-assistant.md "Enrolling").

The gateway's own code builds the documents. The tests check what the guide promises: the switch
and the button on the gateway's device and what they publish; that a user who is no
administrator can switch it; that the switch reads the `enrolling` document's state and keeps
the document as its attributes, names from the mesh as text; the button's availability with the
window; both unavailable while the gateway is offline and with `[homeassistant] radio_controls`
or `controls` off, never removed; that Home Assistant starting again presses and switches
nothing; the German names.

The block *Enrolling a new device* on the dashboard's Contacts page, rendered strictly as the
frontend asks for it and shown as a household user's browser shows it (test_contacts.py): the
switch and *30 minutes more*, until when it is on, the steps with their state, the nodes heard
since it was switched on and the devices added, what replaces them, and names from the mesh as
text.
"""

from __future__ import annotations

import importlib.util
import time
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from ha_plugin import CLIENT_ID
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from test_contract import (
    CONFIG,
    PREFIX,
    RADIO,
    TOPICS,
    announce,
    device,
    entity_ids,
    fire,
    make_config,
    problems,
    state_document,
)

from meshcore_home_gateway import i18n
from meshcore_home_gateway.config import Config
from meshcore_home_gateway.core.enrolling import (
    ADDED_MAX,
    DAILY_CAP,
    LONGEST_S,
    WINDOW_S,
    Stored,
)
from meshcore_home_gateway.core.mesh import Heard, Mesh, Node
from meshcore_home_gateway.core.model import Position
from meshcore_home_gateway.findings_board import FindingsBoard
from meshcore_home_gateway.mqtt.discovery import discovery_payload, discovery_topic
from meshcore_home_gateway.views import (
    ADVERT_WAITING,
    AddedDevice,
    config_document,
    enrolling_document,
    iso,
    nodes_document,
)
from test_contact_devices import ALICE_NODE, COMPANION
from test_contacts import entities_card, household_page, walk, with_settings
from test_dashboard import (
    card,
    cards,
    form_findings,
    page,
    render,
    said,
    shows_nothing,
    speaking,
    topics_of,
)

SWITCH, BUTTON = f"switch.{PREFIX}_enrolling", f"button.{PREFIX}_enrolling_extend"
REQUEST = "meshcore/radio1/advert/send"
NOW = 1_800_000_000.0  # 2027-01-15T08:00:00+00:00
OPEN = Stored(started_at=NOW, until=NOW + WINDOW_S, id="cli-1a2b3c4d", advert_at=NOW + 1)
CLOSED = replace(OPEN, until=NOW + 600)  # closed with `off` 10 minutes after it opened


def _corpus() -> ModuleType:
    """tests/hostile_corpus.py, the names every sink's tests take (ADR 0034), by its path."""
    path = Path(__file__).resolve().parents[2] / "tests" / "hostile_corpus.py"
    spec = importlib.util.spec_from_file_location("hostile_corpus", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


corpus = _corpus()


def settings(**homeassistant: Any) -> Config:
    return replace(CONFIG, homeassistant=replace(CONFIG.homeassistant, **homeassistant))


def document(stored: Stored, now: float = NOW + 60, **options: Any) -> dict[str, Any]:
    """The `enrolling` document the gateway publishes for `stored` at `now`."""
    return enrolling_document(stored, now, **options)


async def online(hass: HomeAssistant, config: Config = CONFIG, *, radio: bool = True) -> None:
    """The gateway's documents as after a start: announced, online, the radio as `radio` says."""
    await announce(hass, discovery_payload(config, TOPICS, RADIO))
    await fire(hass, TOPICS.availability, "online", retain=True)
    await fire(hass, TOPICS.state, state_document(known=radio), retain=True)


def requests(mqtt: Any) -> list[tuple[Any, ...]]:
    return [c.args[:4] for c in mqtt.async_publish.call_args_list if c.args[0] == REQUEST]


def unavailable(hass: HomeAssistant, entity_id: str) -> bool:
    return hass.states.get(entity_id).state == "unavailable"


async def test_the_switch_and_the_button_join_the_gateway_device(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Controls on the gateway's device, so no entity category; the switch is `off` with the
    document of a closed window, and the button unavailable then."""
    await online(hass)
    await fire(hass, TOPICS.enrolling, document(Stored()), retain=True)
    assert {SWITCH, BUTTON} <= entity_ids(hass)
    registry = er.async_get(hass)
    for entity_id in (SWITCH, BUTTON):
        entry = registry.async_get(entity_id)
        assert entry is not None
        assert entry.device_id == device(hass).id
        assert entry.entity_category is None
    assert hass.states.get(SWITCH).attributes["friendly_name"] == "MeshCore radio Enrolling"
    assert hass.states.get(BUTTON).attributes["friendly_name"] == (
        "MeshCore radio Enrolling: 30 minutes more"
    )
    assert hass.states.get(SWITCH).state == "off"
    assert unavailable(hass, BUTTON)
    assert problems(caplog) == []


async def test_a_user_who_is_no_administrator_switches_it_and_presses_the_button(
    hass: HomeAssistant, mqtt: Any, hass_ws_client: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The guide says so: the actions have no check of their own, and every user can call
    them. Each publishes its request on `advert/send` at QoS 0, never retained; the switch waits
    for the document, which the gateway publishes once it took the request."""
    await online(hass)
    await fire(hass, TOPICS.enrolling, document(OPEN), retain=True)
    user = await hass.auth.async_create_user("Carol", group_ids=[GROUP_ID_USER])
    assert not user.is_admin
    refresh = await hass.auth.async_create_refresh_token(user, CLIENT_ID)
    client = await hass_ws_client(hass, hass.auth.async_create_access_token(refresh))
    mqtt.async_publish.reset_mock()
    for domain, service, entity_id in (
        ("switch", "turn_off", SWITCH),
        ("switch", "turn_on", SWITCH),
        ("button", "press", BUTTON),
    ):
        await client.send_json_auto_id(
            {
                "type": "call_service",
                "domain": domain,
                "service": service,
                "target": {"entity_id": entity_id},
            }
        )
        answer = await client.receive_json()
        assert answer["success"], answer
    await hass.async_block_till_done()
    assert requests(mqtt) == [
        (REQUEST, '{"enrolling": "off"}', 0, False),
        (REQUEST, '{"enrolling": "on"}', 0, False),
        (REQUEST, '{"enrolling": "extend"}', 0, False),
    ]
    assert hass.states.get(SWITCH).state == "on"  # no document since: as it was
    assert problems(caplog) == []


async def test_the_switch_reads_the_document_and_keeps_it_as_its_attributes(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """`on` and `off` from the document's `state`; every other key of the document is an
    attribute, `null` ones too (Home Assistant drops one named `state`). The gateway turns it off
    at the end of the window."""
    await online(hass)
    opened = document(OPEN, next_advert_at=NOW + 601)
    await fire(hass, TOPICS.enrolling, opened, retain=True)
    state = hass.states.get(SWITCH)
    assert state.state == "on"
    assert "state" not in state.attributes
    attributes = {key: value for key, value in opened.items() if key != "state"}
    assert {key: state.attributes[key] for key in attributes} == attributes
    assert state.attributes["until"] == "2027-01-15T08:30:00+00:00"
    await fire(hass, TOPICS.enrolling, document(OPEN, NOW + WINDOW_S))  # its end
    assert hass.states.get(SWITCH).state == "off"
    await fire(hass, TOPICS.enrolling, "")  # a cleared topic: unknown, without a warning
    assert hass.states.get(SWITCH).state == "unknown"
    assert problems(caplog) == []


async def test_names_from_the_mesh_stay_text_in_the_attributes(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR 0034: each name of the corpus as a device added during the window reaches the
    switch's attributes as it was published, never as markup or a template."""
    await online(hass)
    names = [*corpus.NEUTRAL, *corpus.LEGITIMATE, *corpus.HOSTILE]
    for start in range(0, len(names), ADDED_MAX):
        batch = names[start : start + ADDED_MAX]
        keys = [f"{index + 1:02x}" * 32 for index in range(len(batch))]
        added = tuple((key, NOW + 30) for key in keys)
        devices = {
            key: AddedDevice(name=name, type="chat") for key, name in zip(keys, batch, strict=True)
        }
        published = document(replace(OPEN, added=added), devices=devices)
        await fire(hass, TOPICS.enrolling, published)
        shown = hass.states.get(SWITCH).attributes["added"]
        assert [entry["name"] for entry in shown] == batch
    assert problems(caplog) == []


async def test_the_button_is_available_while_the_window_can_grow(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Available while a window is open whose end is before `until_max`; not for a window at its
    longest, a closed one, or before the document came."""
    await online(hass)
    assert unavailable(hass, BUTTON)  # no document yet
    await fire(hass, TOPICS.enrolling, document(OPEN), retain=True)
    assert not unavailable(hass, BUTTON)
    longest = replace(OPEN, until=NOW + LONGEST_S)
    assert document(longest)["until"] == document(longest)["until_max"]
    await fire(hass, TOPICS.enrolling, document(longest))
    assert unavailable(hass, BUTTON)
    almost = replace(OPEN, until=NOW + LONGEST_S - 1)  # one second short of it
    await fire(hass, TOPICS.enrolling, document(almost))
    assert not unavailable(hass, BUTTON)
    await fire(hass, TOPICS.enrolling, document(CLOSED, NOW + 600))
    assert unavailable(hass, BUTTON)
    assert problems(caplog) == []


async def test_both_need_the_gateway_and_not_the_radio(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Unavailable while the gateway is offline; the switch does not wait for the radio, so a
    window opened while it is away advertises once it is back."""
    await online(hass, radio=False)
    await fire(hass, TOPICS.enrolling, document(OPEN), retain=True)
    assert not unavailable(hass, SWITCH)
    assert not unavailable(hass, BUTTON)
    await fire(hass, TOPICS.availability, "offline")  # the gateway's last will
    assert unavailable(hass, SWITCH)
    assert unavailable(hass, BUTTON)
    await fire(hass, TOPICS.availability, "online")
    assert not unavailable(hass, SWITCH)
    assert not unavailable(hass, BUTTON)
    assert problems(caplog) == []


@pytest.mark.parametrize(
    "off",
    [{"radio_controls": False}, {"controls": False}, {"radio_controls": False, "controls": False}],
)
async def test_the_settings_make_both_unavailable_at_once_both_ways(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture, off: dict[str, bool]
) -> None:
    """`radio_controls = false`, and `controls = false` as for every control (SEC-008): as soon
    as Home Assistant has the new discovery, and available again with the one with both on."""
    await online(hass)
    await fire(hass, TOPICS.enrolling, document(OPEN), retain=True)
    await announce(hass, discovery_payload(settings(**off), TOPICS, RADIO))
    assert unavailable(hass, SWITCH)
    assert unavailable(hass, BUTTON)
    await announce(hass, discovery_payload(CONFIG, TOPICS, RADIO))
    assert not unavailable(hass, SWITCH)
    assert not unavailable(hass, BUTTON)
    assert problems(caplog) == []


async def test_radio_controls_off_keeps_the_switch_the_button_and_the_device(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Announced, never removed: the gateway's device keeps every entity and the settings its
    users gave them; Home Assistant clears no discovery topic."""
    await online(hass)
    registry = er.async_get(hass)
    registry.async_update_entity(SWITCH, name="Let devices in")
    before = {e: registry.async_get(e) for e in entity_ids(hass)}
    mqtt.async_publish.reset_mock()
    await announce(hass, discovery_payload(settings(radio_controls=False), TOPICS, RADIO))
    assert {e: registry.async_get(e) for e in entity_ids(hass)} == before
    assert discovery_topic(CONFIG) not in [c.args[0] for c in mqtt.async_publish.call_args_list]
    assert problems(caplog) == []


async def test_home_assistant_starting_again_switches_and_presses_nothing(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """A reload of the MQTT entry, as at a restart, and the gateway's next announcement publish
    no request: the switch takes its state from the retained document again."""
    await online(hass)
    await fire(hass, TOPICS.enrolling, document(OPEN), retain=True)
    await hass.services.async_call("button", "press", {"entity_id": BUTTON}, blocking=True)
    await hass.async_block_till_done()
    mqtt.async_publish.reset_mock()
    await hass.config_entries.async_reload(hass.config_entries.async_entries("mqtt")[0].entry_id)
    await hass.async_block_till_done()
    await online(hass)
    await fire(hass, TOPICS.enrolling, document(OPEN), retain=True)
    assert hass.states.get(SWITCH).state == "on"
    assert requests(mqtt) == []
    assert problems(caplog) == []


async def test_the_enrolling_entities_have_german_names(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """`[homeassistant] language = "de"`: the catalog's names; the entity IDs stay."""
    german = settings(language="de")
    device_name = i18n.translator("de").ha_name("MeshCore radio")
    await online(hass, german)
    assert hass.states.get(SWITCH).attributes["friendly_name"] == f"{device_name} Anlernen"
    assert hass.states.get(BUTTON).attributes["friendly_name"] == (
        f"{device_name} Anlernen: 30 Minuten mehr"
    )
    assert problems(caplog) == []


# --- the block on Contacts (ADR 0038) -----------------------------------------------------------

BLOCK = "macro waits(v)"  # its card: the steps, the nodes heard and the devices added
NEW_KEY = "== 'radio_key_changed'"  # the line above it
KEY = "c3c3c3c3"  # the first digits of the radio's key (test_contract.RADIO_KEY)
OFF = (
    "Off. Switch it on while the new device is with you: for 30 minutes, this home's radio "
    "announces itself to the radios nearby every 10 minutes, and a device added meanwhile is "
    "asked for its position and battery."
)
ON_DEVICE = (
    "in the MeshCore app, add this home from the nodes it heard, allow it telemetry, then "
    "press Advert."
)
KEY_LINE = (
    "In the app, this home's radio has a key that starts with {key}. A node with this name and "
    "another key is someone else."
)
WHO = "Everyone who uses Home Assistant here can switch it on."
PICK = (
    "Pick the new device in Add at once below once its digits match its own screen. If it is "
    "not there, paste its key or contact link into Add by key or contact link."
)
NO_ANSWER = (
    "asked, no answer yet: on the device, check that it added this home and allows it "
    "telemetry, then press Advert"
)
# the reasons the block words itself; the others are the advert line's words (test_contacts.py)
WAITING = {
    "daily_cap": "the limit of adverts in 24 hours is reached",
    "state_file": "the gateway's state file cannot be written",
    "messages_waiting": "messages are on their way",
    "clock_ahead": "the radio's clock is ahead",
    "no_radio": "no radio",
    "advert_location": "the radio would send its position",
}


def clock(at: float) -> str:
    """A time as the block says it: the clock time in Home Assistant's time zone."""
    return dt_util.as_local(dt_util.utc_from_timestamp(at)).strftime("%H:%M")


def opened_at(start: float, **fields: Any) -> Stored:
    """A window opened at `start` whose first advert went a second later."""
    return Stored(
        started_at=start,
        until=start + WINDOW_S,
        id="ha-1a2b3c4d",
        adverts=(start + 1,),
        advert_at=start + 1,
        **fields,
    )


def heard(*nodes: tuple[str, str, float, bool]) -> dict[str, Any]:
    """The `nodes` document of these nodes, each heard by its advert at its time, which carries
    a position or not."""
    mesh = Mesh()
    for key, name, at, position in nodes:
        node = Node(key, name, COMPANION, position=Position(52.1, 9.1) if position else None)
        mesh.node_heard(node, Heard(at, "advert"), advert=True)
    return nodes_document(mesh)


@pytest.mark.parametrize("language", ["en", "de"])
async def test_the_block_offers_the_switch_and_the_steps_while_it_is_off(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    """Off, and before the first document: the switch for a household user, without *30
    minutes more*; what switching it on does, the step on the new device with the first digits
    of this home's key, and in the help that everyone here can switch it on. No step of this
    home's adverts and no list."""
    config = speaking(language, monkeypatch)
    loaded, viewer = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    view = page(loaded, "contacts")
    block = card(cards(loaded, "contacts"), BLOCK)
    row = entities_card(view, SWITCH)
    (extend,) = [r for r in walk(row) if r.get("type") == "conditional"]
    steps = (
        f"<div>{said(config, OFF)}</div>\n"
        f"<div><b>{said(config, 'On the new device')}</b>: {said(config, ON_DEVICE)}</div>\n"
        f"<div>{said(config, KEY_LINE, key=KEY)}</div>\n"
        "<details><summary>" + said(config, "How Enrolling works") + "</summary>"
    )
    for published in (None, document(Stored()), document(CLOSED, NOW + 600)):
        if published is not None:
            await fire(hass, topics_of(config).enrolling, published)
        assert await viewer.shown(view, row)
        assert not await viewer.shown(view, extend)
        output = render(hass, block)
        assert output.startswith(steps)
        assert said(config, WHO) in output
        assert said(config, "This home announces itself") not in output
        assert "<ul>" not in output.split("<details>")[0]
    assert problems(caplog) == []


@pytest.mark.parametrize("language", ["en", "de"])
async def test_while_it_is_on_the_block_says_until_when_and_how_this_home_announces_itself(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    """On: until when, and how much longer *30 minutes more* can keep it on, with its row;
    the last advert of the window and the next, the count against the cap from the document;
    each reason the next advert waits in words, one added later as its code. At its longest the
    row and the line about it go."""
    config = speaking(language, monkeypatch)
    loaded, viewer = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    view = page(loaded, "contacts")
    block = card(cards(loaded, "contacts"), BLOCK)
    (extend,) = [r for r in walk(entities_card(view, SWITCH)) if r.get("type") == "conditional"]
    topics = topics_of(config)
    start = float(int(time.time())) - 120
    opened = opened_at(start)
    now = start + 60
    await fire(hass, topics.enrolling, enrolling_document(opened, now, next_advert_at=start + 601))
    assert await viewer.shown(view, extend)
    until = said(config, "On until {until}.", until=clock(start + WINDOW_S))
    longer = said(
        config,
        "30 minutes more keeps it on longer, until {latest} at the latest.",
        latest=clock(start + LONGEST_S),
    )
    output = render(hass, block)
    assert output.startswith(f"<div><b>{until}</b> {longer}</div>\n")
    announces = "<div><b>" + said(config, "This home announces itself") + "</b>: "
    last = said(config, "last advert at {last}.", last=clock(start + 1))
    count = said(
        config, "{count} of at most {most} adverts in 24 hours.", count="1", most=str(DAILY_CAP)
    )
    following = said(config, "Next from {next}.", next=clock(start + 601))
    assert f"{announces}{last} {following} {count}</div>\n" in output
    for reason, words in WAITING.items():
        published = enrolling_document(opened, now, advert_waiting=reason)
        await fire(hass, topics.enrolling, published)
        waiting = said(config, "Waiting: {reason}.", reason=said(config, words))
        assert f"{announces}{last} {waiting} {count}</div>\n" in render(hass, block), reason
    for reason in ADVERT_WAITING:
        await fire(hass, topics.enrolling, enrolling_document(opened, now, advert_waiting=reason))
        assert "<code>" not in render(hass, block), reason
    await fire(hass, topics.enrolling, enrolling_document(opened, now, advert_waiting="later"))
    later = said(config, "Waiting: {reason}.", reason="<code>later</code>")
    assert f"{last} {later} {count}</div>" in render(hass, block)
    longest = replace(opened, until=start + LONGEST_S)
    await fire(hass, topics.enrolling, enrolling_document(longest, now))
    assert not await viewer.shown(view, extend)
    until = said(config, "On until {until}.", until=clock(start + LONGEST_S))
    assert render(hass, block).startswith(f"<div><b>{until}</b></div>\n")
    first = replace(opened, adverts=(), advert_at=start - 3600)  # an hour before: not this one's
    await fire(hass, topics.enrolling, enrolling_document(first, now, advert_waiting="no_radio"))
    waiting = said(config, "Waiting: {reason}.", reason=said(config, "no radio"))
    none = said(config, "no advert yet.")
    count = said(
        config, "{count} of at most {most} adverts in 24 hours.", count="0", most=str(DAILY_CAP)
    )
    assert f"{announces}{none} {waiting} {count}</div>" in render(hass, block)
    assert problems(caplog) == []


async def test_the_nodes_heard_since_it_was_switched_on_are_listed_with_add_beside_them(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While it is on, the nodes heard since it was switched on, the newest first, each by its
    label as Add at once shows it (digits, name and marks) and whether its adverts carry its
    position; ten of them and how many more; only those Add at once offers, so no look-alike
    and no repeater; then how to add the new device with the controls of Add a contact under
    the block. Not one heard before, and none while it is off."""
    config = make_config()
    loaded, _ = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    block = card(cards(loaded, "contacts"), BLOCK)
    topics = topics_of(config)
    start = float(int(time.time())) - 600
    await fire(hass, topics.enrolling, document(opened_at(start), start + 60))
    nodes = heard(
        ("d1" * 32, "Before", start - 60, False),
        ("d2" * 32, "Dora", start + 30, False),
        ("d3" * 32, "Eve", start + 60, True),
    )
    await fire(hass, topics.nodes, nodes)
    output = render(hass, block)
    listed = (
        f"<div><b>Nodes heard since {clock(start)}:</b></div>\n"
        f"<ul><li><code>{'d3' * 6}…{'d3' * 4}</code> <bdi>Eve</bdi>"
        " · its adverts carry its position</li>"
        f"<li><code>{'d2' * 6}…{'d2' * 4}</code> <bdi>Dora</bdi>"
        " · no position in its adverts</li></ul>\n"
        f"<div>{PICK}</div>\n"
    )
    assert listed in output
    assert "Before" not in output
    nodes["nodes"][0]["look_alike"] = True  # Eve imitates a contact: not offered
    await fire(hass, topics.nodes, nodes)
    assert "<bdi>Eve</bdi>" not in render(hass, block)
    nodes["nodes"][0]["look_alike"] = False
    nodes["nodes"][0]["type"] = "repeater"  # offered only by key or link
    nodes["nodes"][1].update(type="room", name_taken=True)
    await fire(hass, topics.nodes, nodes)
    output = render(hass, block)
    assert "<bdi>Eve</bdi>" not in output
    assert (
        f"<ul><li><code>{'d2' * 6}…{'d2' * 4}</code> <bdi>Dora</bdi> (room) (name taken)"
        " · no position in its adverts</li></ul>"
    ) in output
    many = [(f"{0xE0 + i:02x}" * 32, f"Node {i}", start + 10 + i, False) for i in range(12)]
    await fire(hass, topics.nodes, heard(*many))
    output = render(hass, block)
    assert output.count("<li><code>") == 10
    assert "<li>and 2 more</li></ul>" in output
    assert "<bdi>Node 11</bdi>" in output
    assert "<bdi>Node 1</bdi>" not in output  # the oldest two not listed
    await fire(hass, topics.nodes, heard())
    assert f"<div><b>Nodes heard since {clock(start)}:</b> none yet.</div>" in render(hass, block)
    await fire(hass, topics.nodes, heard(*many))
    await fire(hass, topics.enrolling, document(opened_at(start), start + WINDOW_S))  # its end
    assert "Nodes heard since" not in render(hass, block)
    assert "<li><code>" not in render(hass, block)
    # under the block: Add a contact, the list of nodes and the field
    sections = page(loaded, "contacts")["sections"]
    contacts = [c.get("heading") or c["type"] for each in sections for c in each["cards"]]
    at = contacts.index("Enrolling a new device")
    assert contacts[at : at + 6] == [
        "Enrolling a new device",
        "markdown",
        "entities",
        "markdown",
        "Add a contact",
        "entities",
    ]
    assert problems(caplog) == []


@pytest.mark.parametrize("kept", ["keys", "off"])
async def test_without_the_names_of_nodes_heard_the_block_points_to_the_controls(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    kept: str,
) -> None:
    """`[contacts] heard_nodes` keys: no list, as there are no names to show; the nodes of the
    window come first in Add at once. off: no node heard is kept, so the new device is added by
    its key or contact link."""
    config = make_config()
    loaded, _ = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    block = card(cards(loaded, "contacts"), BLOCK)
    topics = topics_of(config)
    start = float(int(time.time())) - 600
    await fire(hass, topics.enrolling, document(opened_at(start), start + 60))
    await fire(hass, topics.nodes, heard(("d2" * 32, "Dora", start + 30, False)))
    settings_ = config_document(time.time(), [], {"contacts": {"heard_nodes": kept}})
    await fire(hass, topics.config, settings_)
    texts = {
        "keys": (
            "This home keeps only the keys of nodes heard: in Add at once below, those heard "
            "since it was switched on come first, by their digits."
        ),
        "off": (
            "This home keeps no list of nodes heard: paste the new device's key or contact link "
            "into Add by key or contact link below."
        ),
    }
    output = render(hass, block)
    assert f"<div>{texts[kept]}</div>" in output
    assert "Nodes heard since" not in output
    assert "Dora" not in output
    assert PICK not in output
    assert problems(caplog) == []


@pytest.mark.parametrize("language", ["en", "de"])
async def test_each_device_added_says_whether_it_was_heard_since_and_what_asking_found(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    """Each device added during the window by its name: heard since it was added or not, by its
    contact's `heard_at` (the advert that led to the add makes its presence `heard` already),
    and what asking for its position and battery found. Asked since its add without an answer
    (`asked_at` with `no_answer`, as the gateway publishes it once the first request went
    unanswered, or `no_path` once it was not heard for 30 minutes) it says what to check on the
    device; not asked yet, it says so. The devices beyond the list counted. Once it is off, the
    last window's."""
    config = speaking(language, monkeypatch)
    loaded, _ = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    block = card(cards(loaded, "contacts"), BLOCK)
    topics = topics_of(config)
    start = float(int(time.time())) - 600
    keys = ["a1" * 32, "a2" * 32, "a3" * 32, "a4" * 32]
    added = (
        (keys[3], start + 50),
        (keys[2], start + 45),
        (keys[1], start + 40),
        (keys[0], start + 30),
    )
    devices = {  # name, type, asked_at, presence, telemetry state, heard_at
        keys[0]: AddedDevice("Asked", "chat", start + 35, "heard", "no_answer", iso(start + 20)),
        keys[1]: AddedDevice("Fresh", "chat", None, "never", "waiting"),
        keys[2]: AddedDevice("Gone", "chat", start + 46, "quiet", "no_path", iso(start + 10)),
        keys[3]: AddedDevice("Answers", "chat", start + 55, "heard", "answering", iso(start + 56)),
    }
    stored = opened_at(start, added=added)
    published = enrolling_document(stored, start + 60, devices=devices, added_total=5)
    await fire(hass, topics.enrolling, published)
    asking = said(config, "Asking")
    not_heard = said(config, "not heard since it was added")

    def item(name: str, presence: str, found: str) -> str:
        return f"<li><b><bdi>{name}</bdi></b> · {presence}<br><small>{asking}: {found}</small></li>"

    items = (
        item("Answers", said(config, "heard since it was added"), said(config, "answering"))
        + item("Gone", not_heard, said(config, NO_ANSWER))
        + item("Fresh", not_heard, said(config, "not asked yet"))
        + item("Asked", not_heard, said(config, NO_ANSWER))
        + "<li>"
        + said(config, "and {more} more", more="1")
        + "</li>"
    )
    output = render(hass, block)
    assert f"<div><b>{said(config, 'Added while it is on:')}</b></div>\n<ul>{items}</ul>" in output
    closed = enrolling_document(stored, start + WINDOW_S, devices=devices, added_total=5)
    await fire(hass, topics.enrolling, closed)
    output = render(hass, block)
    assert (
        f"<div><b>{said(config, 'Added the last time it was on:')}</b></div>\n<ul>{items}" in output
    )
    empty = enrolling_document(opened_at(start), start + 60)
    await fire(hass, topics.enrolling, empty)
    none = said(config, "none yet.")
    assert f"<div><b>{said(config, 'Added while it is on:')}</b> {none}</div>" in render(
        hass, block
    )
    assert problems(caplog) == []


async def test_a_radio_that_adds_contacts_by_itself_is_a_line_in_place_of_the_lists(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Asking paused for `auto_add`: the new device becomes a contact as soon as the radio hears
    it, is never offered and never asked, so the block says so and names the administrator in
    place of the nodes heard and the devices added; the steps above stay."""
    config = make_config()
    loaded, _ = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    block = card(cards(loaded, "contacts"), BLOCK)
    topics = topics_of(config)
    start = float(int(time.time())) - 600
    await fire(hass, topics.enrolling, document(opened_at(start), start + 60))
    await fire(hass, topics.nodes, heard(("d2" * 32, "Dora", start + 30, False)))
    paused = {"queue": 0, "telemetry": "paused", "telemetry_reason": "auto_add"}
    await fire(hass, topics.state, state_document(known=True) | paused)
    line = (
        '<div><ha-alert alert-type="warning"><b>Asking for position and battery is paused: the '
        "radio adds contacts by itself.</b> A new device becomes a contact as soon as the radio "
        "hears it: it is not listed here, and nobody asks it. Tell your administrator to turn "
        "off automatic adding on the radio.</ha-alert></div>"
    )
    output = render(hass, block)
    assert line in output
    assert "This home announces itself" in output
    assert "Nodes heard since" not in output
    assert "Added while it is on" not in output
    await fire(hass, topics.state, state_document(known=True) | {"queue": 0})
    assert line not in render(hass, block)
    assert "Nodes heard since" in render(hass, block)
    assert problems(caplog) == []


@pytest.mark.parametrize("language", ["en", "de"])
async def test_a_new_radio_key_is_a_line_above_the_block(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    """The finding `radio_key_changed` (ADR 0040) as a warning above the switch, with the new
    key's first 12 digits and the words of *Gateway*; nothing while there is none."""
    config = speaking(language, monkeypatch)
    loaded, _ = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    listed = cards(loaded, "contacts")
    line = card(listed, NEW_KEY)
    assert listed.index(line) < listed.index(entities_card(page(loaded, "contacts"), SWITCH))
    shows_nothing(hass, line)
    board = FindingsBoard(config, lambda _: None, state_dir=None)
    board.radio_key("c4" * 6)
    await fire(hass, topics_of(config).findings, board.document(), retain=True)
    warning = said(
        config,
        "The radio has a new key, {prefix}…: if it was reset or replaced on purpose, switch on "
        "Enrolling, so that your companions add this home again, and add them again; if nobody "
        "did, ask your administrator first.",
        prefix="c4" * 6,
    )
    output = render(hass, line)
    assert output.startswith(f'<div><ha-alert alert-type="warning">{warning}</ha-alert></div>\n')
    board.radio_key(None)  # a window opened, or 7 days passed
    await fire(hass, topics_of(config).findings, board.document())
    shows_nothing(hass, line)
    assert problems(caplog) == []


@pytest.mark.parametrize("language", ["en", "de"])
async def test_with_enrolling_off_for_home_assistant_the_block_says_so(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    """`radio_controls` or `controls` off: the switch's row goes and a blue line says so in
    place of the steps, the help without who can switch it on; both come back with the setting.
    While the gateway is offline the block says that instead."""
    config = speaking(language, monkeypatch)
    loaded, viewer = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    view = page(loaded, "contacts")
    block = card(cards(loaded, "contacts"), BLOCK)
    row = entities_card(view, SWITCH)
    topics = topics_of(config)
    start = float(int(time.time())) - 600
    await fire(hass, topics.enrolling, document(opened_at(start), start + 60))
    blue = (
        '<div><ha-alert alert-type="info">'
        + said(
            config,
            "Your administrator turned Enrolling off for Home Assistant; the QR code below still "
            "works.",
        )
        + "</ha-alert></div>\n<details><summary>"
        + said(config, "How Enrolling works")
    )
    for off in ("radio_controls", "controls"):
        await fire(
            hass,
            discovery_topic(config),
            discovery_payload(with_settings(config, **{off: False}), topics, RADIO),
        )
        await fire(
            hass, topics.config, config_document(time.time(), [], {"homeassistant": {off: False}})
        )
        assert not await viewer.shown(view, row), off
        output = render(hass, block)
        assert output.startswith(blue), off
        assert said(config, WHO) not in output, off
        await fire(hass, discovery_topic(config), discovery_payload(config, topics, RADIO))
        await fire(hass, topics.config, config_document(time.time(), [], {}))
        assert await viewer.shown(view, row), off
        assert said(config, WHO) in render(hass, block), off
    await fire(hass, topics.availability, "offline")
    offline = said(config, "The gateway is offline: this shows again when it is back.")
    assert render(hass, block).startswith(f"<div>{offline}</div>\n<details>")
    assert not await viewer.shown(view, row)
    assert problems(caplog) == []


async def test_names_from_the_mesh_stay_text_in_the_block(
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0034: each name of the corpus, as a device added during the window and as a node
    heard since it was switched on, shows escaped on a line that is one HTML element; one that
    shows nothing is the device's first digits, or a dash for a node."""
    config = make_config()
    loaded, _ = await household_page(hass, hass_ws_client, config, tmp_path, ALICE_NODE)
    block = card(cards(loaded, "contacts"), BLOCK)
    topics = topics_of(config)
    start = float(int(time.time())) - 600
    names = [*corpus.NEUTRAL, *corpus.LEGITIMATE, *corpus.HOSTILE]
    for begin in range(0, len(names), ADDED_MAX):
        batch = names[begin : begin + ADDED_MAX]
        keys = [f"{0x40 + index:02x}" * 32 for index in range(len(batch))]
        added = tuple((key, start + 30) for key in keys)
        devices = {
            key: AddedDevice(name=name, type="chat") for key, name in zip(keys, batch, strict=True)
        }
        stored = opened_at(start, added=added)
        await fire(hass, topics.enrolling, enrolling_document(stored, start + 60, devices=devices))
        nodes = [
            (f"{0x80 + i:02x}" * 32, name, start + 30 + i, False) for i, name in enumerate(batch)
        ]
        await fire(hass, topics.nodes, heard(*nodes[:10]))
        output = render(hass, block)
        assert form_findings({"block": output}, batch) == [], batch
        assert "<script" not in output
        assert output.count("<li><b><bdi>") == len(batch)
    assert problems(caplog) == []
