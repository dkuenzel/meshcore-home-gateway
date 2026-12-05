"""The whole system as processes: `meshcore-home-gateway run` against a broker and a radio over TCP.

This is the closest the automated tests get to an installation: a real mosquitto, the service
started as a subprocess like systemd would start it, the CLI as a client, SIGTERM to stop.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import paho.mqtt.client as paho
import pytest
from paho.mqtt.enums import CallbackAPIVersion

from meshcore_home_gateway.cli import EX_OK, main
from meshcore_home_gateway.history import History
from tests.conftest import SKIP_BROKER, Broker, free_port, start_mosquitto, stop_mosquitto
from tests.radio_emulator import EmulatedContact, EmulatedRadio, TcpRadioServer

ALICE = EmulatedContact(bytes.fromhex("a1" * 32), "Alice")
DAVE = EmulatedContact(bytes.fromhex("d4" * 32), "Dave", last_advert=1_800_000_000)
SRC = Path(__file__).resolve().parent.parent / "src"


class Watcher:
    def __init__(self, broker: Broker) -> None:
        self.messages: list[tuple[str, bytes, bool]] = []
        self._lock = threading.Lock()
        self.client = paho.Client(callback_api_version=CallbackAPIVersion.VERSION2)
        self.client.on_message = self._on_message
        subscribed = threading.Event()
        self.client.on_subscribe = lambda *_: subscribed.set()
        self.client.connect(broker.host, broker.port)
        self.client.subscribe([("meshcore/#", 1), ("homeassistant/#", 1)])
        self.client.loop_start()
        # what the gateway publishes from here on reaches the watcher, also what it does not retain
        assert subscribed.wait(10), "the broker did not answer the subscription"

    def _on_message(self, _c: Any, _u: Any, m: Any) -> None:
        with self._lock:
            self.messages.append((m.topic, bytes(m.payload), bool(m.retain)))

    def wait(self, topic: str, check: Any = lambda p: True, timeout: float = 10) -> bytes:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                for t, p, _ in self.messages:
                    if t == topic and check(p):
                        return p
            time.sleep(0.05)
        raise AssertionError(f"nothing on {topic}; got {[t for t, _, _ in self.messages]}")

    def close(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()


@pytest.mark.broker
def test_service_end_to_end(
    tmp_path: Path, broker: Broker, capsys: pytest.CaptureFixture[str]
) -> None:
    behind = int(time.time()) - 30
    radio = EmulatedRadio(contacts=[ALICE], clock=behind)
    with TcpRadioServer(radio) as server:
        config = tmp_path / "config.toml"
        config.write_text(
            '[radio]\ntransport = "tcp"\ntcp_unauthenticated = true\n'
            f'host = "127.0.0.1"\nport = {server.port}\n'
            f'[mqtt]\nhost = "{broker.host}"\nport = {broker.port}\nnode_id = "radio1"\n'
            "insecure = true\n"  # commands without credentials (SEC-004)
            f'[targets.alerts]\nchannel = 0\n[targets.alice]\ncontact = "{"a1" * 32}"\n'
            f'[commands]\nsenders = ["{"a1" * 32}"]\nwords = ["status"]\n'
            "[telemetry]\nenabled = false\n",  # its radio traffic stays exact
            encoding="utf-8",
        )
        watcher = Watcher(broker)
        service = subprocess.Popen(  # noqa: S603 - our own module with fixed arguments
            [
                sys.executable,
                "-m",
                "meshcore_home_gateway",
                "run",
                "--config",
                str(config),
                "--state-dir",
                str(tmp_path / "state"),
            ],
            stderr=subprocess.PIPE,
            env={**os.environ, "JOURNAL_STREAM": "1:1", "PYTHONPATH": str(SRC)},
        )
        try:
            watcher.wait("meshcore/radio1/availability", lambda p: p == b"online")
            watcher.wait("meshcore/radio1/state", lambda p: json.loads(p)["radio"] == "connected")
            watcher.wait("homeassistant/device/meshcore_home_gateway_radio1/config")
            index = json.loads(watcher.wait("meshcore/radio1/contacts"))  # retained documents
            assert index["contacts"][0]["key"] == "a1" * 32

            assert (
                main(["send", "--config", str(config), "--wait", "10", "alerts", "Gate open"])
                == EX_OK
            )
            assert (
                main(["send", "--config", str(config), "--wait", "10", "alice", "Hello"]) == EX_OK
            )
            confirmed = watcher.wait(
                "meshcore/radio1/delivery", lambda p: json.loads(p)["event_type"] == "confirmed"
            )
            assert json.loads(confirmed)["target"] == "alice"
            assert '"event_type": "confirmed"' in capsys.readouterr().out

            now = int(time.time())
            server.call(
                lambda: radio.queue_direct_message(ALICE.public_key[:6], "status please", now)
            )
            command = json.loads(watcher.wait("meshcore/radio1/command"))
            assert (command["event_type"], command["args"]) == ("status", "please")

            # Home Assistant's select: a heard node, picked by its label (ADR 0017)
            controls = "homeassistant/device/meshcore_home_gateway_radio1/manage_contacts/config"
            assert "add_node" in json.loads(watcher.wait(controls))["cmps"]
            server.call(lambda: radio.advertise(DAVE))
            # the event comes at once; the `nodes` document within a minute (SEC-011)
            watcher.wait("meshcore/radio1/node", lambda p: json.loads(p)["key"] == "d4" * 32)
            label = f"{'d4' * 6}…{'d4' * 4} Dave"
            watcher.client.publish("meshcore/radio1/homeassistant/add_node", label, qos=1)
            added = json.loads(
                watcher.wait("meshcore/radio1/contact", lambda p: json.loads(p)["key"] == "d4" * 32)
            )
            assert (added["event_type"], added["request"]) == ("added", "add")
        finally:  # a failure above stays the reported one; a hanging service must not outlive it
            service.send_signal(signal.SIGTERM)
            try:
                _, errors = service.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                service.kill()
                _, errors = service.communicate()
                errors += b"\nkilled: no exit within 15 s of SIGTERM"
            finally:
                watcher.close()
        assert service.returncode == 0, errors.decode()
        assert b"Traceback" not in errors
    # the controls that add contacts keep their own record: neither document removes the other's
    state = json.loads((tmp_path / "state" / "state.json").read_text(encoding="utf-8"))
    assert state["ha_components"]["radio"] == "binary_sensor"
    assert "add_node" not in state["ha_components"]
    assert state["ha_components_manage_contacts"] == {"add_node": "select", "add_contact": "text"}
    assert not state.get("ha_removed")
    assert not state.get("ha_removed_manage_contacts")
    history = History.open(tmp_path / "state" / "history.sqlite3")
    assert history is not None
    assert {m.text for m in history.recent_messages(5)} == {"Gate open", "Hello", "status please"}
    history.close()
    assert radio.channel_texts[0][1] == "Gate open"
    assert [t.text for t in radio.texts] == ["Hello"]
    assert radio.clock > behind + 20  # the service moved the radio clock forward
    late = Watcher(broker)
    try:
        assert late.wait("meshcore/radio1/availability") == b"offline"
    finally:
        late.close()


@pytest.mark.broker
def test_the_service_comes_back_after_the_broker_restarts(tmp_path: Path) -> None:
    """Hardware checklist step 16: the broker stops and starts again, without the retained
    messages it had (`persistence false`). The service reconnects by itself and publishes
    `online` and its documents again. The broker is stopped only once the radio is connected,
    and the state is read from what the broker keeps: this test once stopped it while the first
    state, from before the radio was connected, was on its way, and took the copy paho sent again
    after the restart for the current state (#101). The stop can still come right after the
    broker sent the gateway the copy of the connected state, before paho read the broker's
    acknowledgement: paho sends that state again too. That such copies draw no warning is
    test_with_broker_what_paho_sends_again_after_a_restart_is_the_gateways_own and
    test_with_broker_a_document_whose_copy_came_back_is_the_gateways_when_paho_sends_it_again in
    test_mqtt_client.py."""
    if SKIP_BROKER:
        pytest.skip("MESHCORE_HOME_GATEWAY_SKIP_BROKER_TESTS=1")
    port = free_port()
    conf = tmp_path / "mosquitto.conf"
    conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n")
    broker = Broker("127.0.0.1", port)
    mosquitto = start_mosquitto(conf, port)
    try:
        with TcpRadioServer(EmulatedRadio(contacts=[ALICE])) as server:
            config = tmp_path / "config.toml"
            config.write_text(
                '[radio]\ntransport = "tcp"\ntcp_unauthenticated = true\n'
                f'host = "127.0.0.1"\nport = {server.port}\n'
                f'[mqtt]\nhost = "{broker.host}"\nport = {broker.port}\nnode_id = "radio1"\n'
                "[homeassistant]\ndiscovery = false\n[telemetry]\nenabled = false\n",
                encoding="utf-8",
            )
            service = subprocess.Popen(  # noqa: S603 - our own module with fixed arguments
                [
                    sys.executable,
                    "-m",
                    "meshcore_home_gateway",
                    "run",
                    "--config",
                    str(config),
                    "--state-dir",
                    str(tmp_path / "state"),
                ],
                stderr=subprocess.PIPE,
                env={**os.environ, "JOURNAL_STREAM": "1:1", "PYTHONPATH": str(SRC)},
            )
            try:
                watcher = Watcher(broker)
                watcher.wait("meshcore/radio1/availability", lambda p: p == b"online")
                watcher.wait("meshcore/radio1/state", connected)  # the radio is up before
                watcher.close()
                stop_mosquitto(mosquitto)
                time.sleep(2)  # the service notices the lost connection
                mosquitto = start_mosquitto(conf, port)
                watcher = Watcher(broker)
                try:
                    watcher.wait("meshcore/radio1/availability", lambda p: p == b"online", 60)
                    watcher.wait("meshcore/radio1/state", connected, timeout=10)
                    time.sleep(0.5)  # the copies of what paho sent again are back
                finally:
                    watcher.close()
                late = Watcher(broker)  # subscribes after the fact: sees what the broker keeps
                try:
                    state = json.loads(late.wait("meshcore/radio1/state", timeout=10))
                    assert state["radio"] == "connected"
                finally:
                    late.close()
            finally:
                service.send_signal(signal.SIGTERM)
                try:
                    _, errors = service.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    service.kill()
                    _, errors = service.communicate()
            assert service.returncode == 0, errors.decode()
            assert b"Traceback" not in errors
            # a restart alone is no other client's write
            assert b"another client wrote meshcore/radio1/state" not in errors
    finally:
        stop_mosquitto(mosquitto)


def connected(payload: bytes) -> bool:
    """A state document of a connected radio."""
    return bool(json.loads(payload)["radio"] == "connected")
