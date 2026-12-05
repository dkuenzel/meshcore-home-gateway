"""`meshcore-home-gateway enrolling` against a broker, with a fake gateway that answers each
request for Enrolling on `advert/send` as the advertiser and Enrolling do (ADR 0038): the
`enrolling` document with the request's id, or an `advert` event `refused` with it."""

from __future__ import annotations

import json
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any

import paho.mqtt.client as paho
import pytest
from paho.mqtt.enums import CallbackAPIVersion

from meshcore_home_gateway.cli import EX_CONFIG, EX_FAILURE, EX_OK, EX_USAGE, _parser, main
from meshcore_home_gateway.cli import broker as cli_broker
from meshcore_home_gateway.cli.codes import _enrol
from meshcore_home_gateway.core import untrusted
from meshcore_home_gateway.core.enrolling import ACTIONS
from tests.conftest import Broker
from tests.hostile_corpus import HOSTILE, LEGITIMATE, NEUTRAL
from tests.test_cli import broker_config
from tests.test_cli_advert import retained_requests

ROOT = "meshcore/radio1"
KEY = "a1" * 32


def document(request_id: str | None, state: str = "on", *names: str) -> dict[str, Any]:
    """An `enrolling` document as the gateway publishes it, with a device for each name."""
    added = [
        {
            "key": KEY,
            "prefix": KEY[:12],
            "name": name,
            "type": "chat",
            "added_at": "2026-12-04T10:05:00+00:00",
            "asked_at": None,
            "presence": "active",
            "telemetry_state": "waiting",
        }
        for name in names
    ]
    return {
        "state": state,
        "id": request_id,
        "started_at": "2026-12-04T10:00:00+00:00",
        "until": "2026-12-04T10:30:00+00:00",
        "until_max": "2026-12-04T12:00:00+00:00",
        "advert_at": "2026-12-04T10:00:01+00:00",
        "next_advert_at": "2026-12-04T10:10:01+00:00" if state == "on" else None,
        "advert_waiting": None,
        "adverts_24h": 1,
        "adverts_max_24h": 12,
        "added": added,
        "added_total": len(added),
        "truncated": False,
    }


# what answers no request: no JSON object; nor does an `advert` event other than `refused` with
# the request's id (a gateway before 2.3.0a4 takes the request as an advert request)
NOISE = [("enrolling", "junk"), ("enrolling", "[1]"), ("advert", "[1]")]


class FakeGateway:
    """Its availability, its retained `enrolling` document (`retained`), and an answer to each
    request for Enrolling: what answers no request first (NOISE), one of another request, then
    its own (`answer`: "document", or "refused" with `reason`; None: none)."""

    def __init__(
        self,
        broker: Broker,
        *,
        online: bool = True,
        retained: dict[str, Any] | None = None,
        answer: str | None = "document",
        reason: str = "rate_limited",
    ) -> None:
        self.requests: list[tuple[str, bytes, bool, int]] = []
        self.answer, self.reason = answer, reason
        self.client = paho.Client(callback_api_version=CallbackAPIVersion.VERSION2)
        ready = threading.Event()
        self.client.on_subscribe = lambda *_: ready.set()
        self.client.on_message = self._on_message
        self.client.connect(broker.host, broker.port)
        self.client.loop_start()
        availability = "online" if online else "offline"
        self._publish("availability", availability, retain=True)
        if retained is not None:
            self._publish("enrolling", json.dumps(retained), retain=True)
        self.client.subscribe(f"{ROOT}/advert/send", qos=1)
        assert ready.wait(5)

    def _publish(self, topic: str, payload: str, *, retain: bool = False) -> None:
        self.client.publish(f"{ROOT}/{topic}", payload, qos=1, retain=retain).wait_for_publish(5)

    def _on_message(self, _c: Any, _u: Any, message: Any) -> None:
        self.requests.append((message.topic, bytes(message.payload), message.retain, message.qos))
        request = json.loads(message.payload)
        if self.answer is not None:
            sent = json.dumps({"event_type": "sent", "id": request["id"]})
            for topic, payload in [*NOISE, ("advert", sent)]:
                self.client.publish(f"{ROOT}/{topic}", payload)
        if self.answer == "document":
            for request_id in ("other", request["id"]):
                state = "off" if request["enrolling"] == "off" else "on"
                self.client.publish(
                    f"{ROOT}/enrolling", json.dumps(document(request_id, state)), retain=True
                )
        elif self.answer == "refused":
            for request_id in ("other", request["id"]):
                event = {
                    "event_type": "refused",
                    "id": request_id,
                    "source": "request",
                    "reason": self.reason,
                    "name": None,
                    "airtime_ms": None,
                    "next_at": None,
                }
                self.client.publish(f"{ROOT}/advert", json.dumps(event))

    def stop(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()


def run(tmp_path: Path, broker: Broker, *args: str) -> int:
    return main(["enrolling", "--config", str(broker_config(tmp_path, broker)), *args])


@pytest.mark.broker
@pytest.mark.parametrize("action", ACTIONS)
def test_a_request_prints_the_document_with_its_id(
    tmp_path: Path, broker: Broker, capsys: pytest.CaptureFixture[str], action: str
) -> None:
    """It waits for `online`, publishes the request at QoS 1, not retained, and prints the
    document that names its id, not the one retained before nor another request's."""
    gateway = FakeGateway(broker, retained=document("earlier", "off"))
    try:
        code = run(tmp_path, broker, action)
    finally:
        gateway.stop()
    assert code == EX_OK
    ((topic, payload, retained, qos),) = gateway.requests
    request = json.loads(payload)
    assert (topic, retained, qos) == (f"{ROOT}/advert/send", False, 1)
    assert retained_requests(broker) == []  # not left on the broker
    assert set(request) == {"enrolling", "id"}
    assert request["enrolling"] == action
    assert re.fullmatch(r"cli-[0-9a-f]{8}", request["id"])
    captured = capsys.readouterr()
    printed = json.loads(captured.out)
    assert printed == document(request["id"], "off" if action == "off" else "on")


@pytest.mark.broker
def test_without_an_action_it_prints_the_retained_document(
    tmp_path: Path, broker: Broker, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing is published; the document came with the subscription, so `--wait 0` shows it
    too."""
    shown = document("cli-1a2b3c4d")
    gateway = FakeGateway(broker, retained=shown)
    try:
        assert run(tmp_path, broker) == EX_OK
        assert json.loads(capsys.readouterr().out) == shown
        assert run(tmp_path, broker, "--wait", "0") == EX_OK
        assert json.loads(capsys.readouterr().out) == shown
    finally:
        gateway.stop()
    assert gateway.requests == []


@pytest.mark.broker
@pytest.mark.parametrize("wait", ["0", "0.5"])
def test_without_a_document_retained_it_fails(
    tmp_path: Path,
    broker: Broker,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    wait: str,
) -> None:
    """A gateway before 2.3.0a4 publishes none: nothing came within `--wait`."""
    monkeypatch.setattr(cli_broker, "RETAINED_WAIT_S", 0.2)  # for one that never comes
    gateway = FakeGateway(broker)
    try:
        assert run(tmp_path, broker, "--wait", wait) == EX_FAILURE
    finally:
        gateway.stop()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "the gateway published no document of Enrolling in time" in captured.err


@pytest.mark.broker
def test_a_refused_request_fails_with_its_reason(
    tmp_path: Path, broker: Broker, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = FakeGateway(broker, retained=document("earlier"), answer="refused")
    try:
        assert run(tmp_path, broker, "on") == EX_FAILURE
    finally:
        gateway.stop()
    ((_, payload, _, _),) = gateway.requests
    captured = capsys.readouterr()
    event = json.loads(captured.out)
    assert (event["event_type"], event["id"]) == ("refused", json.loads(payload)["id"])
    assert "the request for Enrolling was refused (rate_limited); docs/mqtt-api.md says why" in (
        captured.err
    )


@pytest.mark.broker
@pytest.mark.parametrize("action", [[], ["on"]])
def test_nothing_is_asked_of_a_gateway_that_is_offline(
    tmp_path: Path, broker: Broker, capsys: pytest.CaptureFixture[str], action: list[str]
) -> None:
    """Also its retained document is not shown: the gateway checks first."""
    gateway = FakeGateway(broker, online=False, retained=document("earlier"))
    try:
        assert run(tmp_path, broker, *action) == EX_FAILURE
    finally:
        gateway.stop()
    assert gateway.requests == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "the gateway is offline" in captured.err


@pytest.mark.broker
def test_without_waiting_or_without_a_result(
    tmp_path: Path, broker: Broker, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--wait 0` only sends the request, as `advert --wait 0` does."""
    gateway = FakeGateway(broker, retained=document("earlier"), answer=None)
    try:
        assert run(tmp_path, broker, "on", "--wait", "0") == EX_OK
        assert run(tmp_path, broker, "on", "--wait", "0.5") == EX_FAILURE
    finally:
        gateway.stop()
    assert len(gateway.requests) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no result in time" in captured.err
    assert "it may still be handled: meshcore-home-gateway enrolling)" in captured.err


@pytest.mark.broker
def test_a_name_from_the_mesh_comes_out_escaped(
    tmp_path: Path, broker: Broker, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR 0034: each name of the corpus comes out exact as JSON, and no character a terminal
    obeys reaches it, except a joiner inside an emoji sequence and a flag's tags."""
    names = [*NEUTRAL, *LEGITIMATE, *HOSTILE]
    gateway = FakeGateway(broker, retained=document("earlier", "on", *names))
    try:
        assert run(tmp_path, broker) == EX_OK
    finally:
        gateway.stop()
    out = capsys.readouterr().out
    assert [device["name"] for device in json.loads(out)["added"]] == names
    line = out.removesuffix("\n")
    assert "\n" not in line
    kept = untrusted.kept_in_line(line)
    unsafe = [
        (i, ch)
        for i, ch in enumerate(line)
        if unicodedata.category(ch) in untrusted.LINE_UNSAFE and i not in kept
    ]
    assert unsafe == []


def test_an_unknown_action_is_a_usage_error_and_enrol_stays_the_code_secrets(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for argv in (["enrolling", "maybe"], ["enrolling", "on", "--wait", "-1"], ["enrol"]):
        with pytest.raises(SystemExit) as exit_info:
            main(argv)
        assert exit_info.value.code == EX_USAGE
    err = capsys.readouterr().err
    assert "argument action: invalid choice: 'maybe'" in err
    assert "argument --wait" in err
    assert "invalid choice: 'enrol'" in err
    assert _parser().parse_args(["commands", "enrol", KEY]).handler is _enrol


def test_a_configuration_error_is_78(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[radio]\n", encoding="utf-8")
    assert main(["enrolling", "on", "--config", str(path)]) == EX_CONFIG
    assert "configuration error" in capsys.readouterr().err
