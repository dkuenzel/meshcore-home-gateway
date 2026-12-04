"""`doctor`: the checks of the review's operational findings in one report (EXT-016): the
configuration and its warnings, the broker (login, TLS, anonymous clients), the running gateway
(its radio, clock, link, firmware and health), and the host (free space, automatic updates, a
restart that updates wait for). Each line says ok, warning or problem; the exit status is 1 when
any says problem. The findings are those the service publishes (findings.py, ADR 0040): doctor
checks them itself, except those only the running service can find (why the radio cannot be
reached, a restart an update waits for, a daily update check that has not succeeded for three
days), which it reads from the service's `findings` document; the broker's anonymous clients
and its TLS need a login of their own, which only doctor makes."""

from __future__ import annotations

import argparse
import dataclasses
import os
import shutil
from pathlib import Path
from typing import Any

from meshcore_home_gateway import findings as checks
from meshcore_home_gateway.cli import broker
from meshcore_home_gateway.cli.common import DEFAULT_STATE_DIR, EX_FAILURE, EX_OK, tr, tr_text
from meshcore_home_gateway.cli.status import health_line
from meshcore_home_gateway.config import Config, load_config

OK, WARNING, PROBLEM = "ok", "warning", "problem"


@dataclasses.dataclass
class Finding:
    level: str  # OK, WARNING, PROBLEM
    text: str


def _doctor(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    state_dir = args.state_dir or Path(os.environ.get("STATE_DIRECTORY", DEFAULT_STATE_DIR))
    findings = [
        *configuration_findings(config, args.config),
        *broker_findings(config),
        *host_findings(state_dir),
    ]
    words = {OK: tr("ok"), WARNING: tr("warning"), PROBLEM: tr("problem")}
    width = max(len(word) for word in words.values())
    for finding in findings:
        print(f"  {words[finding.level]:<{width}}  {finding.text}")
    return EX_FAILURE if any(f.level == PROBLEM for f in findings) else EX_OK


def configuration_findings(config: Config, path: Path) -> list[Finding]:
    findings = [Finding(OK, tr("configuration {path}: valid", path=path))]
    return findings + _lines(checks.configuration(config))


def _lines(found: list[checks.Finding]) -> list[Finding]:
    return [Finding(f.level, tr_text(f.text)) for f in found]


def broker_findings(config: Config) -> list[Finding]:
    """The broker with the gateway's login, without one, and the gateway's own report."""
    mqtt = config.mqtt
    if mqtt.tls:
        from meshcore_home_gateway.mqtt.client import tls_context  # noqa: PLC0415

        try:
            tls_context(mqtt)
        except (OSError, ValueError) as exc:
            return [Finding(PROBLEM, tr("TLS: {detail}", detail=exc))]
    session = broker.GatewaySession(config, ("state", "contacts", "findings"), "doctor")
    try:
        error = session.open()
        if error is not None:
            return [Finding(PROBLEM, error)]
        findings = [
            Finding(OK, tr("broker {host}:{port}: logged in", host=mqtt.host, port=mqtt.port))
        ]
        findings += _anonymous(config)
        findings += gateway_findings(
            session.document("availability"),
            session.document("state"),
            session.document("contacts"),
            session.document("findings"),
        )
        return findings
    finally:
        session.close()


def _anonymous(config: Config) -> list[Finding]:
    mqtt = config.mqtt
    if mqtt.username is None:
        return []
    client = broker.mqtt_client(
        dataclasses.replace(mqtt, username=None, password=None), "anonymous"
    )
    connection = broker.Connection()
    try:
        error = connection.open(client, mqtt)
    finally:
        client.disconnect()
        client.loop_stop()
    if error is None:
        # Translators: security text (docs/translations.md): translate all of it, add nothing
        return [
            Finding(
                WARNING,
                tr(
                    "the broker accepts clients without a user name: unless its ACL keeps them off "
                    "the gateway's topics, any client that reaches it can read messages and "
                    "positions and publish command events (docs/mqtt-api.md, Securing the broker)"
                ),
            )
        ]
    # Translators: security text (docs/translations.md): the good answer to the check above
    return [Finding(OK, tr("the broker refuses clients without a user name"))]


def gateway_findings(
    availability: Any, state: Any, contacts: Any, published: Any = None
) -> list[Finding]:
    """What the running gateway reports of itself (docs/mqtt-api.md, State), and of its
    `findings` (`published`) those only it can find (docs/mqtt-api.md, Findings)."""
    if availability != "online":
        return [Finding(PROBLEM, tr("the gateway is not online (is its service running?)"))]
    if not isinstance(state, dict):
        return [Finding(PROBLEM, tr("the gateway has published no state document"))]
    findings = [Finding(OK, tr("the gateway is online"))]
    if state.get("radio") != "connected":
        findings.append(Finding(PROBLEM, tr("the radio is not connected")))
    findings += _lines(checks.from_service(published))
    findings += _lines(checks.radio(state, contacts))
    health = state.get("health")
    if isinstance(health, dict) and health.get("degraded"):
        findings.append(Finding(PROBLEM, health_line(health).strip()))
    return findings


def host_findings(state_dir: Path) -> list[Finding]:
    """The host the command runs on, which is the gateway's container when run there."""
    found = checks.host(state_dir)
    codes = {f.code for f in found}
    findings: list[Finding] = []
    try:
        free = shutil.disk_usage(state_dir).free // 1_000_000
    except OSError:
        findings.append(Finding(WARNING, tr("no state directory at {path}", path=state_dir)))
    else:
        if "disk_low" not in codes:
            findings.append(Finding(OK, tr("{free} MB free for {path}", free=free, path=state_dir)))
    findings += _lines(found)
    if not codes & {"updates_not_installed", "updates_off", "updates_unknown"}:
        findings.append(Finding(OK, tr("security updates are installed automatically")))
    return findings
