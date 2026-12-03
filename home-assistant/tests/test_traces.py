"""Traces on the map against the real Home Assistant recorder
(docs/home-assistant.md "Traces on the map").

A trace is the tracker's rows in Home Assistant's recorder. A map card with `hours_to_show` asks
for them with the frontend's `history/stream` subscription, `minimal_response`,
`significant_changes_only` and `no_attributes` all false (hui-map-card.ts, frontend 20260930.2),
and draws a point for each row whose latitude and longitude are set. The gateway's own code builds
the documents and the devices. The tests check what the guide says: a point per move and none per
answer at rest, a point for an advert's move and for a switch of the source, an expiry as a row
without coordinates, the guide's card exactly as written, and the guide's recorder exclusion.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from ha_plugin import async_wait_recording_done
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from test_contract import CONFIG, TOPICS, fire, guide_block, problems

from meshcore_home_gateway.core.mesh import AdvertCheck, Mesh
from meshcore_home_gateway.core.model import Position
from test_contact_devices import ALICE, ALICE_NODE, NOW, contact_entities, guide_recorder
from test_dashboard import card, cards, made
from test_telemetry import (
    BATTERY_4_12,
    MCU,
    TRACKER,
    answer,
    document,
    gps,
    home,
    with_alice,
    with_person,
)

PERSON = "person.alice"
MAP_CARD = {"minimal_response": False, "significant_changes_only": False, "no_attributes": False}
Point = tuple[float, float, str]  # latitude, longitude, position_source


async def subscribe(hass: HomeAssistant, hass_ws_client: Any, card: dict[str, Any]) -> Any:
    """The subscription a map card opens for its entities and `hours_to_show`: an entity is its ID
    or an object with its ID, as the frontend reads them."""
    await async_wait_recording_done(hass)
    client = await hass_ws_client(hass)
    start = dt_util.utcnow() - timedelta(hours=card["hours_to_show"])
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": [e if isinstance(e, str) else e["entity"] for e in card["entities"]],
            "start_time": start.isoformat(),
            **MAP_CARD,
        }
    )
    return client


async def rows(client: Any) -> dict[str, list[dict[str, Any]]]:
    """The rows the subscription sent until it went quiet: first those in the recorder, then
    each new state while it stays open."""
    found: dict[str, list[dict[str, Any]]] = {}
    while True:
        try:
            message = await asyncio.wait_for(client.receive_json(), 0.5)
        except TimeoutError:
            return found
        if message.get("type") == "event":
            for entity_id, states in message["event"]["states"].items():
                found.setdefault(entity_id, []).extend(states)


def points(entity_rows: list[dict[str, Any]]) -> list[Point]:
    """The card's points: the rows with a latitude and a longitude (hui-map-card.ts)."""
    return [
        (a["latitude"], a["longitude"], a["position_source"])
        for row in entity_rows
        if (a := row.get("a") or {}).get("latitude") and a.get("longitude")
    ]


def point(mesh: Mesh) -> Point:
    """Alice's position as her document has it."""
    found = document(mesh)
    return found["latitude"], found["longitude"], found["position_source"]


def card_of(*entities: str) -> dict[str, Any]:
    return {"type": "map", "entities": list(entities), "hours_to_show": 24}


async def test_a_trace_has_a_point_per_move_and_none_per_resting_answer(
    recorder_mock: Any,
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    """Telemetry: the first fix and each fix the movement rule publishes (ADR 0035), nothing for
    an answer it keeps. Then an advert that carries a position 5 m on, and an answer at that place
    (to the 11 m of a GPS entry): a point each, the second for the switch of the source."""
    assert await async_setup_component(hass, "history", {})
    mesh, _devices, _broker = await with_alice(
        hass, tmp_path, BATTERY_4_12, gps(home(hass, 300)), MCU
    )
    expected = [point(mesh)]
    for at, north_m, moved in (
        (900, 300, False),
        (1800, 330, True),
        (2700, 340, False),
        (3600, 400, True),
    ):
        answer(mesh, NOW + at, BATTERY_4_12, gps(home(hass, north_m)), MCU, moved=moved)
        await fire(hass, TOPICS.contact(ALICE), document(mesh))
        if moved:
            expected.append(point(mesh))
    latitude, longitude, _source = expected[-1]
    at = int(NOW) + 3700  # her advert 5 m on: the record takes its position (flag 0x10)
    advertised = Position(latitude + 5 / 111_195, longitude)
    mesh.contacts_read([replace(ALICE_NODE, last_advert=at, position=advertised)], at)
    mesh.advert_checked(ALICE, AdvertCheck(at, True), at)
    await fire(hass, TOPICS.contact(ALICE), document(mesh))
    answer(mesh, NOW + 4500, BATTERY_4_12, gps(advertised), MCU)
    await fire(hass, TOPICS.contact(ALICE), document(mesh))
    trace = points((await rows(await subscribe(hass, hass_ws_client, card_of(TRACKER))))[TRACKER])
    assert trace[: len(expected)] == expected
    assert [source for _, _, source in trace[len(expected) :]] == ["advert", "telemetry"]
    assert trace[-2][:2] == (advertised.latitude, advertised.longitude)
    assert problems(caplog) == []


async def test_an_expiry_is_a_point_without_coordinates(
    recorder_mock: Any,
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    """Her answers expire, then she answers again at the same place: a row without a position,
    which the card skips, and the same point again."""
    assert await async_setup_component(hass, "history", {})
    mesh, _devices, _broker = await with_alice(
        hass, tmp_path, BATTERY_4_12, gps(home(hass, 300)), MCU
    )
    located = point(mesh)
    await fire(hass, TOPICS.contact(ALICE), document(mesh, "away"))
    await fire(hass, TOPICS.contact(ALICE), document(mesh, "answering"))
    found = (await rows(await subscribe(hass, hass_ws_client, card_of(TRACKER))))[TRACKER]
    shown = [(row["s"], (row.get("a") or {}).get("latitude")) for row in found]
    first = shown.index(("not_home", located[0]))
    assert shown[first:] == [
        ("not_home", located[0]),
        ("unavailable", None),
        ("not_home", located[0]),
    ]
    assert points(found) == [located, located]  # the card joins them with a straight line
    assert problems(caplog) == []


async def test_the_documented_map_card_reads_its_trace(
    recorder_mock: Any,
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    """The guide's card exactly as written: a map of the mesh trackers, whose `hours_to_show`
    (24) is the window the card asks for."""
    card = guide_block("type: map")
    assert card == card_of(TRACKER)
    assert await async_setup_component(hass, "history", {})
    mesh, _devices, _broker = await with_alice(
        hass, tmp_path, BATTERY_4_12, gps(home(hass, 300)), MCU
    )
    assert set(card["entities"]) <= set(contact_entities(hass, ALICE))
    assert all(entity.startswith("device_tracker.mesh_") for entity in card["entities"])
    expected = [point(mesh)]
    answer(mesh, NOW + 900, BATTERY_4_12, gps(home(hass, 400)), MCU)
    await fire(hass, TOPICS.contact(ALICE), document(mesh))
    expected.append(point(mesh))
    assert points((await rows(await subscribe(hass, hass_ws_client, card)))[TRACKER]) == expected
    assert problems(caplog) == []


async def test_the_dashboards_map_keeps_the_trail_of_an_expired_tracker(
    recorder_mock: Any,
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    """The Map page's own card, made from the state file: Alice moves, then her answers expire.
    Her tracker is `unavailable` without a position, so the card has no place for her now
    (ha-map draws an entity only with a location), and her trail of the last 24 hours stays,
    ending where she was last. The fold under the map says so, in the word the page uses for
    the points: a dot. Her *Last known position* stands in the card after her tracker, in
    blue-grey with its icon (ADR 0035)."""
    assert await async_setup_component(hass, "history", {})
    mesh, _devices, _broker = await with_alice(
        hass, tmp_path, BATTERY_4_12, gps(home(hass, 300)), MCU
    )
    expected = [point(mesh)]
    answer(mesh, NOW + 900, BATTERY_4_12, gps(home(hass, 400)), MCU)
    await fire(hass, TOPICS.contact(ALICE), document(mesh))
    expected.append(point(mesh))
    await fire(hass, TOPICS.contact(ALICE), document(mesh, "away"))
    expired = hass.states.get(TRACKER)
    assert expired is not None
    assert expired.state == "unavailable"
    assert "latitude" not in expired.attributes
    shown = cards(await made(hass, hass_ws_client, CONFIG, tmp_path), "map")
    (map_card,) = [c for c in shown if c["type"] == "map"]
    last = {"entity": "sensor.mesh_alice_last_position", "color": "blue-grey", "label_mode": "icon"}
    assert (map_card["entities"], map_card["hours_to_show"]) == ([TRACKER, last], 24)
    found = (await rows(await subscribe(hass, hass_ws_client, map_card)))[TRACKER]
    assert points(found) == expected  # the trail, ending where she was last
    assert found[-1]["s"] == "unavailable"
    fold = card(shown, "How to read the map")["content"]
    assert (  # a marker where a device is now, a dot for each position of its line
        "<li>Each marker with the first letters of a name is where a device is now; the line "
        "behind it, with a dot for each position, shows where it went in the last 24 hours.</li>"
    ) in fold
    assert (  # without last known positions (0 days, a gateway before 2.3): the dot
        "{% else %}<li>A device whose position is not current has no marker, only its line, "
        "whose last dot is where it was last, until that is more than 24 hours ago.</li>"
        "{% endif %}<li>Tap a marker or a dot for its name."
    ) in fold
    assert problems(caplog) == []


@pytest.mark.parametrize(
    "recorder_config", [{"exclude": {"entity_globs": guide_recorder("device_tracker.mesh_*")}}]
)
async def test_without_the_recorder_there_is_no_trace_but_a_person_keeps_one(
    recorder_mock: Any,
    hass: HomeAssistant,
    mqtt: Any,
    hass_ws_client: Any,
    *,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    """The guide's recorder exclusion: the tracker leaves no row in the database, a card open at
    that moment still gets the next point, and a `person` with the tracker records its own."""
    assert await async_setup_component(hass, "history", {})
    await with_person(hass)
    mesh, _devices, _broker = await with_alice(
        hass, tmp_path, BATTERY_4_12, gps(home(hass, 300)), MCU
    )
    client = await subscribe(hass, hass_ws_client, card_of(TRACKER, PERSON))
    stored = await rows(client)
    assert not stored.get(TRACKER)
    first = point(mesh)[:2]
    assert [(a["latitude"], a["longitude"]) for a in person_positions(stored)] == [first]
    answer(mesh, NOW + 900, BATTERY_4_12, gps(home(hass, 400)), MCU)
    await fire(hass, TOPICS.contact(ALICE), document(mesh))
    assert points((await rows(client))[TRACKER]) == [point(mesh)]  # live, while it stays open
    assert problems(caplog) == []


def person_positions(found: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    return [a for row in found[PERSON] if (a := row.get("a") or {}).get("latitude")]
