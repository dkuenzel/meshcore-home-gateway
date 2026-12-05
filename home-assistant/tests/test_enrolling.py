"""*Enrolling* and *Enrolling: 30 minutes more* against the real Home Assistant MQTT integration
(ADR 0038, docs/home-assistant.md "Enrolling").

The gateway's own code builds the documents. The tests check what the guide promises: the switch
and the button on the gateway's device and what they publish; that a user who is no
administrator can switch it; that the switch reads the `enrolling` document's state and keeps
the document as its attributes, names from the mesh as text; the button's availability with the
window; both unavailable while the gateway is offline and with `[homeassistant] radio_controls`
or `controls` off, never removed; that Home Assistant starting again presses and switches
nothing; the German names.
"""

from __future__ import annotations

import importlib.util
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from ha_plugin import CLIENT_ID
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from test_contract import (
    CONFIG,
    PREFIX,
    RADIO,
    TOPICS,
    announce,
    device,
    entity_ids,
    fire,
    problems,
    state_document,
)

from meshcore_home_gateway import i18n
from meshcore_home_gateway.config import Config
from meshcore_home_gateway.core.enrolling import ADDED_MAX, LONGEST_S, WINDOW_S, Stored
from meshcore_home_gateway.mqtt.discovery import discovery_payload, discovery_topic
from meshcore_home_gateway.views import AddedDevice, enrolling_document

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
