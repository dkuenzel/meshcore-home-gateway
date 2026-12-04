# meshcore-home-gateway

[![CI](https://github.com/dkuenzel/meshcore-home-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/dkuenzel/meshcore-home-gateway/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A small, dependable gateway between home automation and a
[MeshCore](https://github.com/meshcore-dev/MeshCore) LoRa mesh: alerts go out, commands come back.
It connects a MeshCore companion radio to an MQTT broker. Automations publish a text and the
gateway sends it over the mesh; messages the radio receives come back as MQTT events, and direct
messages from allowlisted contacts can trigger commands. Home Assistant picks everything up through
MQTT discovery, without custom code.

```mermaid
flowchart LR
    HA[Home Assistant<br/>scripts, monitoring] <-->|MQTT| B[(broker)]
    B <-->|MQTT| MB[meshcore-home-gateway]
    MB <-->|USB serial or TCP| R[companion radio]
    R <-.->|LoRa mesh| M((handhelds,<br/>repeaters, phones))
```

## Features

- **Send** to configured channels and contacts: `mosquitto_pub -t meshcore/radio1/send/alerts -m "Gate open"`.
- **Delivery state** for every message: queued, sent, confirmed (with round-trip time), failed,
  expired, duplicate, rejected — with the reason, and
  [what `confirmed` proves](docs/mqtt-api.md#what-confirmed-proves).
- **Reliable direct messages:** acknowledgement tracking, retries with the radio's attempt counter,
  path reset to flood after unanswered attempts, as the official clients do.
- **Respectful of the shared channel:** an airtime budget computed from the radio's own modulation
  settings, duplicate suppression ("one alert per cause"), a bounded queue with expiry.
- **Receive** the messages of contacts and of the channels that are a target as JSON (every
  channel with `[messages] publish_channels = "all"`), with sender, channel, SNR and hop count;
  retries of a sender are deduplicated, and a sender or a channel that floods is cut to bursts of
  10 per sender and 20 per channel.
- **Commands** only from direct messages of allowlisted contacts (bound to their full public key),
  with replay protection; channel messages never command.
- **Telemetry of the household's companions:** battery, sensor readings and position, asked only
  of the companions the household included and its targets and command senders, or with
  `[telemetry] ask = "all"` of every companion on the radio that the household has not excluded,
  in turn and within an airtime budget of its own; a companion answers only if its owner allowed
  the gateway. The values appear on each handheld's device in Home Assistant and on its map with
  its trace, unavailable once a handheld stops answering, with an event when it stops or answers
  again; a warning when a handheld's advert carries its position, which everyone in range can
  read. A contact is included or excluded with one switch or one command, an exclusion also
  before it is added; the first time telemetry runs with `ask = "all"`, it waits an hour for that
  ([`docs/companions.md`](docs/companions.md)).
- **Advert nearby:** a button, a command or a request makes the radio introduce itself once to
  the radios in direct range, zero hop and never with a position, so a neighbour can add this
  home without its QR code, and the household's companions learn a new name of the radio
  ([ADR 0033](docs/decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)).
- **Home Assistant:** nothing to install there; MQTT discovery creates one device with radio
  link, battery, airtime and queue sensors, event entities for messages, deliveries and commands,
  and a notify entity per target.
- **A dashboard for Home Assistant:** `meshcore-home-gateway dashboard` writes one for the
  gateway: its status and the radio's health, the last message and a form to write one, the
  contacts and the nodes heard, and a map with the contacts' traces
  ([`docs/home-assistant.md`](docs/home-assistant.md#dashboard)).
- **openHAB and other Homie controllers:** with `[homie] enabled = true` the contacts are a Homie
  device that they discover on their own, with battery, position, last heard and a field to send
  ([`docs/mqtt-api.md`](docs/mqtt-api.md#homie-homiehomie_device)); maintained by those who use
  it, releases are checked with Home Assistant.
- **Prometheus, and the API for machines:** configurations for the exporter mqtt2prometheus
  ([`contrib/mqtt2prometheus`](contrib/mqtt2prometheus/README.md)); the MQTT API as an AsyncAPI
  document generated from the code and attached to each release
  ([`docs/mqtt-api.asyncapi.yaml`](docs/mqtt-api.asyncapi.yaml)).
- **In English and German:** the command line, the installer, the names in Home Assistant and
  the dashboard, from gettext catalogs; more languages by contribution
  ([`docs/translations.md`](docs/translations.md)). The guides stay English, and machine output
  never changes with the language.
- **Small supply chain:** Python standard library plus `paho-mqtt` from the Linux distribution; no
  other runtime dependency.
- **One-step installation on Proxmox VE** in an unprivileged container, configured through dialogs
  that read the radio's channels and contacts.
- **Operations:** systemd notify and watchdog, sandboxed service, retained state document, journal
  logs without message texts at info level.
- **Updates that ask:** an update reviews the settings whose default changed since the installed
  version and asks before a change gives a right, shares more or deletes data; a daily check shows
  a new version in Home Assistant as *Gateway update*, and the gateway reports what is easily
  missed as findings ([`docs/deployment.md`](docs/deployment.md#update-reconfigure-remove)).

## Status

[`CHANGELOG.md`](CHANGELOG.md) names the current release and what each one changed. Developed
against MeshCore companion firmware 1.18.0 (protocol version 3); tested on hardware with a LilyGo
T-Echo Lite on companion firmware 1.18.0 over USB, in a Proxmox container. The gateway needs Home
Assistant 2026.8 or newer, its generated dashboard 2026.10 or newer
([requirements](docs/home-assistant.md#requirements)). Its four public interfaces follow Semantic
Versioning: the MQTT API, the configuration format, the command line and Home Assistant discovery
([compatibility](docs/development.md#compatibility)). Every finished step is published as a signed
pre-release on the repository's releases page, every release after a
[release check](docs/testing.md#release-check) on a real installation.

## Quick start

### Proxmox VE

On the Proxmox host (Proxmox VE 9, or 8 with current updates), as root. Download the installer,
check that the release workflow built it (with the GitHub CLI `gh`, on any machine; `X.Y.Z` is the
version on the releases page), then run it:

```sh
wget https://github.com/dkuenzel/meshcore-home-gateway/releases/latest/download/meshcore-home-gateway-lxc.sh
gh attestation verify meshcore-home-gateway-lxc.sh --repo dkuenzel/meshcore-home-gateway \
  --signer-workflow dkuenzel/meshcore-home-gateway/.github/workflows/release.yml \
  --source-ref refs/tags/vX.Y.Z --deny-self-hosted-runners
bash meshcore-home-gateway-lxc.sh && rm meshcore-home-gateway-lxc.sh
```

The installer carries the SHA-256 of its release's program and unit and installs nothing else, so
the check covers them too. If you trust GitHub's TLS and the release's files as served, run it
straight from its address instead:

```sh
bash -c "$(wget -qO- https://github.com/dkuenzel/meshcore-home-gateway/releases/latest/download/meshcore-home-gateway-lxc.sh)"
```

A pre-release has an installer of its own (its address is on the releases page). Nothing is
stored on the host: the program is downloaded inside the new container and checked against the
release's `SHA256SUMS` and the digests the installer carries.

In the default setup the script asks only for the radio (USB serial device or TCP address), the
broker, and the targets and command senders; the advanced setup also asks for the container and
topic settings. After a confirmation it creates an unprivileged Debian 13 container, passes the
radio through, installs the service, reads the radio's channels and contacts for the targets and
command senders, and starts it.
`--reconfigure` and `--update` keep the configuration. Details and the manual equivalent:
[`docs/deployment.md`](docs/deployment.md).

### Any systemd-based Linux

As root, in a clone of this repository, at the tag of the release you install (`X.Y.Z` is its
version):

```sh
apt install python3 python3-paho-mqtt            # Debian 13 or newer
install -d /usr/local/lib/meshcore-home-gateway
python3 tools/build_pyz.py --interpreter '/usr/bin/python3 -I' \
  --output /usr/local/lib/meshcore-home-gateway/meshcore-home-gateway-X.Y.Z.pyz
python3 -I /usr/local/lib/meshcore-home-gateway/meshcore-home-gateway-X.Y.Z.pyz install switch \
  --unit deploy/systemd/meshcore-home-gateway.service
useradd --system --user-group --groups dialout --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin meshcore-home-gateway
install -D -m 0640 -g meshcore-home-gateway deploy/config.example.toml \
  /etc/meshcore-home-gateway/config.toml
editor /etc/meshcore-home-gateway/config.toml && meshcore-home-gateway check-config
systemctl enable --now meshcore-home-gateway
```

Instead of building the zipapp, you can download it from a
[release](https://github.com/dkuenzel/meshcore-home-gateway/releases) and verify it with
`SHA256SUMS` and `gh attestation verify` (docs/deployment.md, section 3).
`meshcore-home-gateway probe --serial <device>` lists the radio's channels and contacts for the
configuration; stop the service first (`systemctl stop meshcore-home-gateway`), because the radio
accepts a single client. The same steps with explanations: [`docs/deployment.md`](docs/deployment.md),
section 3.

## Using it

```sh
# send (UTF-8 text to a configured target alias)
mosquitto_pub -h broker -t meshcore/radio1/send/alerts -m "Water pump stopped"
meshcore-home-gateway send --wait 30 operator "Back online"        # waits for the delivery result

# listen
mosquitto_sub -h broker -t 'meshcore/radio1/#' -v
meshcore-home-gateway listen --topic received
```

In Home Assistant, call `notify.send_message` on the entity *Send to alerts*, and trigger
automations on the event entities *Message*, *Command* and *Delivery*. Examples:
[`docs/home-assistant.md`](docs/home-assistant.md).

## Documentation

The documents call the whole program the gateway; `bridge.py` is its module between the radio and
the bus.

| Document | Content |
| --- | --- |
| [`docs/architecture.md`](docs/architecture.md) | The short way in: the parts, how a message travels, what is kept, where to look |
| [`docs/design.md`](docs/design.md) | Design: goals, architecture, interfaces, security, failure modes, testing; with [the observer](docs/design-observer.md), [Home Assistant](docs/design-home-assistant.md) and [telemetry](docs/design-telemetry.md) in documents of their own |
| [`docs/threat-model.md`](docs/threat-model.md) | Assets, actors, trust boundaries and what stands in the way |
| [`docs/decisions/`](docs/decisions/README.md) | Architecture decision records |
| [`docs/mqtt-api.md`](docs/mqtt-api.md) | Topics and payloads |
| [`docs/home-assistant.md`](docs/home-assistant.md) | Entities, discovery, example automations |
| [`docs/configuration.md`](docs/configuration.md) | Every setting with default and meaning |
| [`docs/companions.md`](docs/companions.md) | Setting up the household's companions for telemetry |
| [`docs/deployment.md`](docs/deployment.md) | Proxmox installer, manual installation, updates, operations; [what the gateway does by itself, and what is left to you](docs/deployment.md#what-the-gateway-does-by-itself-and-what-is-left-to-you) |
| [`docs/protocol.md`](docs/protocol.md) | The companion protocol subset, with firmware sources |
| [`docs/testing.md`](docs/testing.md) | Test suites and the release check |
| [`docs/platform-notes.md`](docs/platform-notes.md) | What we verified about Proxmox VE, whiptail, Mosquitto, Home Assistant and the firmware, with the evidence |
| [`docs/development.md`](docs/development.md) | Development workflow and releases |
| [`docs/privacy.md`](docs/privacy.md) | What the gateway keeps of the household and of other people, where, how long, how to switch it off |

## Security

The gateway can make a radio transmit and can trigger home automation, so it is strict by default:
only configured targets, an airtime budget, commands only from allowlisted full public keys with
replay protection, retained send requests rejected on replay, nothing executed by the gateway
itself. Secure the broker (authentication, topic ACLs). Prefer USB over the unauthenticated TCP
companion interface, which hands the radio's private key to any client that reaches it. Details:
[`docs/threat-model.md`](docs/threat-model.md), [`docs/design.md#7-security`](docs/design.md#7-security)
and [`SECURITY.md`](SECURITY.md).

Radio regulation is your responsibility. The gateway restricts no radio setting by region or
law: follow the rules for your band ([local rules](docs/configuration.md#local-rules)). In the EU
band 869.40–869.65 MHz, for example, a device may transmit at most 10 % of the time; there the
managed radio profile sets the radio's own limit to 10 % by default, and the gateway's default
budget uses 1 %.

## Privacy

The gateway keeps what its radio hears: the household's messages, positions and readings, and of
other people's radios their keys, types, names, when they were heard and their signal, never a
position; the texts of a channel only when it is a target. [`docs/privacy.md`](docs/privacy.md)
lists what is kept where and for how long, and the settings that keep more or less of other
people's (`[contacts] heard_nodes`, `[messages] publish_channels`). Do not share dashboards or
copies of the history beyond the household.

## Development

```sh
make venv hooks   # tools from the hash-pinned lock file, pre-push hook
make check        # what CI runs: ruff, mypy --strict, shellcheck, zizmor, tests, build, unit check
make matrix       # the tests with each Python from 3.11 to 3.14 (all installed), like CI
```

Test-driven, with an emulated radio and a real `mosquitto` in the tests. Contributions are
welcome: see [`CONTRIBUTING.md`](CONTRIBUTING.md), [`docs/development.md`](docs/development.md) and
the [code of conduct](CODE_OF_CONDUCT.md). Bugs and ideas go to the
[issue tracker](https://github.com/dkuenzel/meshcore-home-gateway/issues), security problems to
the private form described in [`SECURITY.md`](SECURITY.md).

## License

MIT, see [`LICENSE`](LICENSE). MeshCore is a separate project by its authors, also MIT-licensed;
this project is not affiliated with it.
