"""Findings as codes (ADR 0040): each check gives its code, level, where it is fixed and only the
values its text names."""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from meshcore_home_gateway import findings
from meshcore_home_gateway.config import Config, parse_config
from meshcore_home_gateway.config_checks import start_warnings
from meshcore_home_gateway.findings import CODES, Finding
from meshcore_home_gateway.texts import Text

SENDER = "a1" * 32
TWIN = "a1" * 6 + "b2" * 26  # the sender's first 6 bytes
STRANGER = "c3" * 32  # a key with a code secret that is no sender
WHERE = {"gateway", "installer", "host", "radio", "meshcore_app"}


def test_every_code_has_a_level_and_a_place() -> None:
    assert {level for level, _, _ in CODES.values()} <= {"warning", "problem"}
    assert {where for _, where, _ in CODES.values()} <= set(findings.PLACES) == WHERE
    assert all(code.isidentifier() and code.islower() for code in CODES)


def named_as_declared(found: list[Finding]) -> bool:
    """Each finding has the values its code declares, no other."""
    return all(tuple(f.values) == CODES[f.code][2] for f in found)


def _everything() -> Config:
    """A configuration with every warning of its own: a secret of a key that is no sender,
    as codes_file would give it, and so a sender without one."""
    config = parse_config(
        '[radio]\ntransport = "tcp"\nhost = "192.0.2.1"\ntcp_unauthenticated = true\n'
        '[mqtt]\nhost = "broker.example.org"\nnode_id = "radio_1"\nusername = "gw"\n'
        'password = "pw"\ntls = true\n'
        f'[commands]\nsenders = ["{SENDER}"]\nwords = ["status"]\n'
        f'[targets.a-b]\ncontact = "{TWIN}"\n[targets.a_b]\nchannel = 1\n'
        '[homie]\nenabled = true\n[diagnostics]\nlog_level = "debug"\n'
    )
    commands = dataclasses.replace(config.commands, ignored_code_keys=(STRANGER,))
    return dataclasses.replace(config, commands=commands)


ANONYMOUS = (  # commands need a login: a broker without one only without them
    '[radio]\ntransport = "serial"\ndevice = "/dev/ttyUSB0"\n'
    '[mqtt]\nhost = "broker.example.org"\nnode_id = "radio1"\n'
)


def test_each_warning_of_the_configuration_has_its_code() -> None:
    config = _everything()
    found = findings.configuration(config) + findings.configuration(parse_config(ANONYMOUS))
    assert sorted(f.text.msgid for f in found if f.code != "radio_over_tcp") == sorted(
        w.msgid for w in start_warnings(config) + start_warnings(parse_config(ANONYMOUS))
    )
    codes = [f.code for f in found]
    assert set(codes) == {
        "protected_look_alike",
        "alias_pair",
        "homie_device_name",
        "codes_ignored",
        "sender_without_code",
        "mqtt_without_user",
        "mqtt_without_tls",
        "log_level_debug",
        "radio_over_tcp",
    }
    values = {f.code: dict(f.values) for f in found}
    assert values["codes_ignored"] == {"key": STRANGER[:12]}
    assert values["sender_without_code"] == {"key": SENDER[:12]}
    assert values["protected_look_alike"] == {"key": SENDER[:12]}
    assert values["alias_pair"] == {"aliases": "a-b, a_b"}
    assert values["homie_device_name"] == {"node_id": "radio_1"}
    assert {f.where for f in found} == {"gateway"}
    assert named_as_declared(found)


def test_no_value_names_more_than_a_keys_first_12_digits() -> None:
    found = findings.configuration(_everything())
    shown = json.dumps([dict(f.values) for f in found])
    for key in (SENDER, TWIN, STRANGER):
        assert key[:13] not in shown


def test_a_configuration_without_risks_has_no_finding() -> None:
    plain = (
        '[radio]\ntransport = "serial"\ndevice = "/dev/ttyUSB0"\n'
        '[mqtt]\nhost = "127.0.0.1"\nnode_id = "radio1"\nusername = "gw"\npassword = "pw"\n'
    )
    assert findings.configuration(parse_config(plain)) == []


def apt_config(tmp_path: Path, output: str, status: int = 0) -> Path:
    script = tmp_path / "apt-config"
    script.write_text(f"#!/bin/sh\nprintf '%s' \"{output}\"\nexit {status}\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_the_host_without_unattended_upgrades_is_the_installers_to_fix(tmp_path: Path) -> None:
    (found,) = findings.host(tmp_path)  # conftest: no unattended-upgrade, no reboot waiting
    assert (found.code, found.level, found.where, dict(found.values)) == (
        "updates_not_installed",
        "warning",
        "installer",
        {},
    )


@pytest.mark.parametrize(
    ("output", "status", "expected"),
    [
        ("SETTING0='1'\nSETTING1='1'\n", 0, []),
        ("SETTING0='1'\nSETTING1='0'\n", 0, [("updates_off", {"setting": findings.PERIODIC[1]})]),
        ("SETTING0='1'\n", 0, [("updates_off", {"setting": findings.PERIODIC[1]})]),
        ("", 1, [("updates_unknown", {})]),
    ],
)
def test_the_automatic_updates_as_apt_reads_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output: str,
    status: int,
    expected: list[tuple[str, dict[str, str]]],
) -> None:
    monkeypatch.setattr(findings, "UPGRADER", tmp_path)  # present
    monkeypatch.setattr(findings, "APT_CONFIG", apt_config(tmp_path, output, status))
    found = findings.host(tmp_path)
    assert [(f.code, dict(f.values)) for f in found] == expected
    assert all(f.where == "host" for f in found)
    assert named_as_declared(found)


def test_low_space_is_a_problem_of_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = type("Usage", (), {"free": 42_000_000})
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage)
    (low, _) = findings.host(tmp_path)
    assert (low.code, low.level, low.where, dict(low.values)) == (
        "disk_low",
        "problem",
        "host",
        {"free_mb": 42},
    )


def test_an_update_that_waits_for_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = tmp_path / "reboot-required"
    waiting.touch()
    monkeypatch.setattr(findings, "REBOOT_REQUIRED", waiting)
    assert [f.code for f in findings.host(tmp_path)][-1] == "reboot_required"


def test_the_radio_as_the_gateways_documents_say() -> None:
    state = {"radio_clock_offset_s": 120.4, "radio_link_contested": True, "firmware": "v1.9.0"}
    found = findings.radio(state, {"manage_reason": "untested_firmware"})
    assert [(f.code, dict(f.values)) for f in found] == [
        ("radio_clock_ahead", {"seconds": 120}),
        ("radio_link_contested", {}),
        ("radio_untested_firmware", {"firmware": "v1.9.0"}),
    ]
    assert {f.where for f in found} == {"radio"}
    assert named_as_declared(found)
    behind = findings.radio({"radio_clock_offset_s": -90.0}, None)
    assert [(f.code, dict(f.values)) for f in behind] == [("radio_clock_behind", {"seconds": 90})]
    assert findings.radio({"radio_clock_offset_s": 30.0}, {"manage_reason": None}) == []


def test_a_finding_takes_its_level_and_place_from_its_code() -> None:
    finding = Finding("disk_low", Text("x"))
    assert (finding.level, finding.where) == CODES["disk_low"][:2]


def test_what_only_the_service_finds_is_read_from_its_document() -> None:
    """doctor reads the codes that only the running service can find from its `findings`
    document (ADR 0040, amended): why the radio cannot be reached, and a restart an update waits
    for. The rest it checks itself, so it takes nothing else from the document."""
    document = {
        "findings": [
            {"code": "update_waits_for_restart", "values": {}},
            {"code": "radio_download_mode", "values": {}},
            {"code": "disk_low", "values": {"free_mb": 1}},  # doctor checks the host itself
            {"code": "no_such_code"},
            "radio_replugged",
        ]
    }
    found = findings.from_service(document)
    assert [f.code for f in found] == ["radio_download_mode", "update_waits_for_restart"]
    assert named_as_declared(found)
    assert {f.code for f in findings.from_service({"findings": [{"code": "radio_replugged"}]})} == {
        "radio_replugged"
    }
    assert {
        "update_waits_for_restart",
        "radio_replugged",
        "radio_download_mode",
    } == findings.FROM_SERVICE
    malformed: list[object] = [
        None,
        "online",
        [],
        {"findings": None},
        {"findings": {"code": 1}},
        {"findings": [{"code": []}, {"code": {"radio_replugged": 1}}]},  # a code that is no text
    ]
    for bad in malformed:
        assert findings.from_service(bad) == []
