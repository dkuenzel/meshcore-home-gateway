# Deployment and operations

The recommended setup is an unprivileged Proxmox VE container created by the installer script
([ADR 0006](decisions/0006-deployment-in-an-unprivileged-proxmox-container.md)). Any other Linux with
systemd, Python 3.11+ and paho-mqtt 2.x works as well (section 3).

## 1 Before you start

* **Radio:** a MeshCore companion radio with USB firmware (or WiFi firmware for TCP), set up with
  the official app: name, radio preset, channels, contacts. Then disconnect the app; the gateway
  must be the radio's only client (protocol.md, section 1). Choose the preset and the transmit
  power by the rules for your band: the gateway restricts neither of them by region or law
  ([Local rules](configuration.md#local-rules)).
* **Radio settings:** the gateway sets the radio up as an observer at its first connect: contacts
  added manually only, no telemetry for anyone, no position in adverts, and the 10 % duty cycle in
  the EU band 869.40–869.65 MHz, a default the configuration can change (configuration.md,
  `[radio.profile]`; ADR 0020). The installer
  shows what changes (its box counts the contacts, and the installer's output above it lists
  each); in the advanced setup it also asks for the radio's name. With firmware other than companion 1.18 it
  only reports; check the settings in the app then, or set `radio.profile.manage = "always"`.
* **Broker:** an MQTT user for the gateway, with an ACL (mqtt-api.md, last section); the ACL is
  required when commands are configured. A standalone Mosquitto reads a user added with
  `mosquitto_passwd` only after `systemctl reload mosquitto`.
* **Home Assistant:** MQTT integration with discovery enabled (the default).
* **Telemetry:** the gateway asks the companions the household includes for their battery,
  sensors and position ([companions.md](companions.md)). With `[telemetry] ask = "all"` it asks
  every companion that is not excluded, and the first time it runs that way it waits an hour after
  the radio connects, so the household can exclude every companion that is not its own.

### Boards

Any board with MeshCore's companion firmware over USB will do; the gateway reads what the radio
reports and keeps no list of boards. Flash the build `<board>_companion_radio_usb` for the
board's exact radio chip, of the companion version the gateway is tested with (1.18.0), not a
Bluetooth or WiFi build; a few USB builds lack their USB interface and never answer
([platform notes](platform-notes.md#meshcore-companion-firmware)). One radio per gateway, and
one gateway per radio. What differs between boards, from the firmware's build settings at
`companion-v1.18.0`:

| Board | USB | Device | Power setting: default, highest |
| --- | --- | --- | --- |
| nRF52 boards (RAK4631, Heltec T114, T-Echo …) | the chip's own USB | `ttyACM*`, a `by-id` name with vendor, product and serial number | 22, 22 dBm on most builds |
| ESP32-S3 boards with the chip's USB: Heltec V4, LilyGo T3-S3 | the chip's built-in USB Serial/JTAG (`boards/heltec_v4.json`, `boards/t3_s3_v1_x.json`: `ARDUINO_USB_MODE=1`) | `ttyACM*`, a `by-id` name with Espressif and the chip's MAC address | Heltec V4: 10, 22 into its amplifier (below); T3-S3: 22, 22 with an SX1262, 20, 20 with an SX1276 (`variants/lilygo_t3s3/platformio.ini:28`, `variants/lilygo_t3s3_sx1276/platformio.ini:26`) |
| ESP32 boards with a USB-UART bridge, such as the Heltec V3 | the bridge chip (CP210x, CH340 …) | `ttyUSB*`, a `by-id` name after the bridge; some bridges give every unit the same serial number, so two such boards share one name | 22, 22 dBm |

Without a value of its own a build takes 20 for both (`examples/companion_radio/MyMesh.h:50-55`).
The gateway never changes the transmit power ([ADR 0020](decisions/0020-managed-radio-profile-for-the-observer.md));
`probe` and the attributes of the radio link show it.

* **The Heltec V4's power is that of its radio chip, before an amplifier.** Its build sets 10
  and says the output is then 22 dBm (`variants/heltec_v4/platformio.ini:29-30`); the amplifier
  adds several dB more at every setting (Meshtastic, which drives the same board, uses tables of
  7 to 13 dB). Raise it in the app only as far as your band allows.
* **Opening the port resets no board.** The gateway holds DTR and clears RTS, so it never
  asserts RTS alone, which resets an ESP32 behind a USB-UART bridge
  ([platform notes](platform-notes.md#meshcore-companion-firmware)). Such a board whose power
  fails for a moment while the gateway holds DTR may start in its download mode and answer
  nothing until it is unplugged; feed it from a port that carries its transmit current.
* **The clock.** An ESP32 keeps its time across a restart of the firmware, and starts at
  1 March 2026 after a loss of power (`src/helpers/ESP32Board.h:203-247`); either way the
  companion sets its clock from its newest contact, and the gateway moves it forward as on nRF52
  boards ([troubleshooting](#5-troubleshooting)).
* **A board with a screen** shows the last message it received, sender and text, for 15 seconds
  after its button is pressed: over USB the firmware takes the client as always connected and
  keeps the screen dark otherwise (`examples/companion_radio/ui-new/UITask.cpp:10-11, 796-832`,
  `src/helpers/ArduinoSerialInterface.cpp:16-17`). Put it where only the household reaches it;
  whoever holds a radio can read its key out anyway.
* **A new board** counts as checked once it has passed steps 59 to 70 of the
  [hardware checklist](testing.md#hardware-checklist); until then, write down its boot time and
  whether it restarts at a probe.

## 2 Proxmox VE

### Requirements

* Proxmox VE 9, or Proxmox VE 8 with current updates: Debian 13 containers need `pve-container`
  5.3.1 or newer, which the script checks. Device passthrough into containers exists since 8.1.
* An amd64 host with internet access for the Debian template and packages.
* `whiptail` for the dialogs. It belongs to a standard Debian installation, but no Proxmox package
  depends on it; if it is missing, install it (`apt install whiptail`) or use `--answers`.
  `--update` shows no dialogs and does not need it.

### Install

On the Proxmox VE host, as root. Download the installer, check that the release workflow built it
from the release's tag (on any machine with the GitHub CLI `gh`, logged in; the release attests
each of its files; `X.Y.Z` is the version on the releases page), then run it:

```sh
wget https://github.com/dkuenzel/meshcore-home-gateway/releases/latest/download/meshcore-home-gateway-lxc.sh
gh attestation verify meshcore-home-gateway-lxc.sh --repo dkuenzel/meshcore-home-gateway \
  --signer-workflow dkuenzel/meshcore-home-gateway/.github/workflows/release.yml \
  --source-ref refs/tags/vX.Y.Z --deny-self-hosted-runners
bash meshcore-home-gateway-lxc.sh && rm meshcore-home-gateway-lxc.sh
```

The installer of a release carries the SHA-256 of that release's zipapp and unit and installs
only those files: the check of the installer covers the program it installs. 2.2.1, released while
the repository was private (2026-11-22 to 2026-12-01), has no attestation: check its installer
against the release's `SHA256SUMS` instead. Whoever could
replace a file of the release could replace its `SHA256SUMS` too, but not the installer's
attestation; the repository's releases are also immutable once published. If you trust GitHub's
TLS and the release's files as served, run the installer straight from its address instead:

```sh
bash -c "$(wget -qO- https://github.com/dkuenzel/meshcore-home-gateway/releases/latest/download/meshcore-home-gateway-lxc.sh)"
```

A pre-release has an installer of its own (`releases/download/vX.Y.Zrc1/meshcore-home-gateway-lxc.sh`,
see Update below); `main`'s copy
(`https://raw.githubusercontent.com/dkuenzel/meshcore-home-gateway/main/deploy/proxmox/meshcore-home-gateway-lxc.sh`)
installs the source of `main`, which no release attests.

The script runs from memory and stores nothing on the host besides the Debian template, which
lands in the template storage as for any container. It downloads the program inside the new
container:

* run from a release's address: that release's zipapp and unit, checked against the release's
  `SHA256SUMS` and the digests the installer carries before they are installed (`--release
  X.Y.Z` picks another release, checked against its `SHA256SUMS` alone);
* run from `main`'s address: the source archive of `main` (or of the branch, tag or commit that
  `--ref` names), built inside the container; HTTPS is the only check. A branch moves; to install
  exactly what you read, name a commit: `bash -c "$(wget -qO- URL)" -- --ref <commit>` (its full
  hash from the commit's page);
* run from a clone of this repository: that clone, packed and sent into the container (for
  development); with `--release` or `--ref`, a download as above.

Options follow a `--`, for example `bash -c "$(wget -qO- URL)" -- --answers FILE`; `--help` lists
them. If the command does nothing at all, the address could not be downloaded (`bash -c` gets an
empty script): `wget -O- URL` shows why.

The installer speaks English and German (since 2.1.0; 2.0.0 offered English only): the first
dialog chooses its language, preselected from your session (`LANGUAGE`, `LC_ALL`,
`LC_MESSAGES`, `LANG`). The script reads that language's pack from where the script comes from
(its release, the checkout next to it, else `main`) into memory, stores nothing, and uses it only
when its SHA-256 is the one the script carries (the release attests the script); else the dialogs
stay English and a box says so. The dialogs, their buttons and boxes, and the program's messages
they show then follow the language; on a new installation it becomes the default of the
language of the names in Home Assistant. The script's own log lines, `--help`, errors before the
menu and runs with `--answers` stay English. `--update` and `--review` have no menu: in a
terminal, a settings review that asks and the update's last box speak the language of
`[homeassistant] language`, as a review that asks does after an English menu.

The next dialog chooses the setup; each item starts with its name, which an answers file gives as
`setup=default` or `setup=advanced`. **Default** (recommended) asks only what has no sensible
default: the radio, the broker's address, TLS, user and password, and at the end the targets and
the command senders. **Advanced** asks for every setting in the table.

| Question | Default | Setup |
| --- | --- | --- |
| Container ID | next free ID | Advanced |
| Host name, disk storage, disk size, memory, network bridge | `meshcore-home-gateway`, first active storage for containers, 2 GB, 256 MB, `vmbr0` | Advanced |
| IPv4 address with prefix, gateway | `dhcp` | Advanced |
| Storage for templates | first active storage for templates | Advanced |
| Radio connection | the devices in `/dev/serial/by-id/`, or TCP with address and port (5000) | both |
| TCP: accept that the interface has no authentication (`radio.tcp_unauthenticated`) | no: the radios again | both, only then |
| Broker address, TLS, user, password | –, no, none (suggested: `meshcore-home-gateway`; an empty one is confirmed), – (asked only with a user name) | both |
| Broker port | 1883 (8883 with TLS) | Advanced |
| Base topic, node id | `meshcore`, `radio1` | Advanced |
| Home Assistant discovery, device name | yes, `MeshCore radio` | Advanced |
| Language of the names in Home Assistant (asked while it offers more than English) | the dialogs' language; on `--reconfigure` the configured one, else `en` | Advanced |
| ASCII only | no | Advanced |
| Channels and contacts to send to (only the messages of these channels are published, `messages.publish_channels = targets`) | read from the radio | both |
| Contacts allowed to send commands, command words | read from the radio; `status` | both |
| Commands without a user name or TLS: accept (`mqtt.insecure`) | no: no commands | both, only then |

Without a question, an installation keeps of other people's radios their keys, types, names,
when they were heard and their signal (the default `contacts.heard_nodes = full`, since 2.2;
[what the gateway keeps](privacy.md)) and asks only the companions the household includes for
telemetry (`telemetry.ask = household`); the answer `contacts.heard_nodes=keys` or
`contacts.heard_nodes=off` in an answers file keeps less of other people's radios, and
`telemetry.ask=all` and `messages.publish_channels=all` keep more.

The installer writes Home Assistant discovery, the device name and ASCII only into the
configuration only when an answer, a dialog or the file before set another value than the
default, or the answers file names them: otherwise the file follows the program's defaults, also
when a later version changes one (since 2.3.0, ADR 0036). The base topic, the node id, the
broker port, TLS and the language of the names are always written: the broker, its ACL and the
entity IDs depend on them.

The script asks for confirmation before it creates anything. Then it downloads the newest Debian
13 template if needed, creates and starts the container, installs the program, checks the
settings with the program's own configuration code (when it installs a clone: already before the
container is created), logs in to the broker with the user name and password given, reads the
radio's channels and contacts for the last questions, writes the configuration and starts the
service. When the broker refuses the login, the script logs its answer, offers to enter the
broker settings again and shows the answer below that question (without dialogs it warns and
goes on: the service keeps trying). Once the
service runs, the script has the gateway check itself (`meshcore-home-gateway doctor`: the
configuration, the broker, the radio as the gateway reports it, the container) and repeats the
check for about a minute while the radio connects. The final message shows the result of the
login, the self-test's `passed` (or the problems it found) and how to read the logs; the
self-test's report stands above it, also when it passed, with the warnings it passed with, such
as a code secret the gateway ignores. If a step fails or the script is interrupted after the
container was created, the error message says how to remove it.

The dialogs run in the `C.UTF-8` locale: in a locale the host lacks (for example one passed on by
ssh), whiptail would drop every non-ASCII character typed, passwords included.

**"Already passed through to another container (ID …)".** The script refuses a radio that
another container of the host can open ([below](#what-the-script-does)). Containers made by setup
scripts, for zigbee2mqtt or Home Assistant for example, often get the host's serial devices by
their kernel names, whatever is plugged in (`lxc.mount.entry: /dev/ttyACM0 dev/ttyACM0 …`, the
same for `/dev/ttyUSB0` and `/dev/serial/by-id`): the radio, once the kernel numbers it
`ttyACM0`, is then that container's as well. When the container named needs no serial device
(zigbee2mqtt with a coordinator on the network, say), take those lines out of its configuration,
here for container 101:

```sh
cp /etc/pve/lxc/101.conf /root/101.conf.bak
sed -E '1,/^\[/{/^lxc\.mount\.entry: *\/dev\/(tty(USB|ACM)[0-9]+|serial\/by-id)[ \/]/d; /^lxc\.cgroup2\.devices\.allow: *c (166|188|189):/d}' \
  /root/101.conf.bak > /root/101.conf.new
diff /root/101.conf.bak /root/101.conf.new   # what goes
cp /root/101.conf.new /etc/pve/lxc/101.conf
pct reboot 101
```

This removes the bind mounts of `/dev/ttyUSB*`, `/dev/ttyACM*` and `/dev/serial/by-id` and the
permissions for USB serial devices (major numbers 166, 188 and 189) from the container's current
settings, not from its snapshots; `cp /root/101.conf.bak /etc/pve/lxc/101.conf` undoes it. The
copy through `/root` is on purpose: `sed -i` writes a temporary file beside the original, which
Proxmox's cluster file system (`/etc/pve`) may refuse. When the other container does use a serial
device of its own, give it that device's `/dev/serial/by-id/…` path instead of the kernel name,
which follows the order in which the devices were plugged in. Then run the installer again.

### What the script does

The equivalent manual steps, for review or for a setup the script does not cover, from a clone of
this repository. On the host:

```sh
pveam update          # prints "update successful"; the exit status is 0 even when it fails
pveam available --section system | grep debian-13-standard
pveam download local debian-13-standard_<version>_amd64.tar.zst
pct create 105 local:vztmpl/debian-13-standard_<version>_amd64.tar.zst \
  --hostname meshcore-home-gateway --cores 1 --memory 256 --swap 256 --rootfs local-lvm:2 \
  --net0 name=eth0,bridge=vmbr0,ip=dhcp --timezone host --unprivileged 1 --features nesting=1 \
  --onboot 1 --ostype debian --tags meshcore-home-gateway
pct set 105 --dev0 path=/dev/serial/by-id/usb-<radio>-if00,gid=20,mode=0660
pct start 105
pct exec 105 -- getent group dialout    # 20 on Debian; otherwise use that number in dev0
tar -czf /tmp/meshcore-home-gateway-src.tar.gz src/meshcore_home_gateway tools/build_pyz.py \
  deploy/systemd/meshcore-home-gateway.service deploy/config.example.toml
pct push 105 /tmp/meshcore-home-gateway-src.tar.gz /root/meshcore-home-gateway-src.tar.gz
pct enter 105
```

Inside the container:

```sh
apt-get update && apt-get install -y --no-install-recommends python3 python3-paho-mqtt \
  ca-certificates unattended-upgrades && apt-get clean
mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=100M\n' >/etc/systemd/journald.conf.d/meshcore-home-gateway.conf
systemctl try-restart systemd-journald
useradd --system --user-group --groups dialout --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin meshcore-home-gateway
mkdir -p /root/src /usr/local/lib/meshcore-home-gateway
tar -C /root/src -xzf /root/meshcore-home-gateway-src.tar.gz
python3 /root/src/tools/build_pyz.py --source /root/src/src --interpreter '/usr/bin/python3 -I' \
  --output /usr/local/lib/meshcore-home-gateway/meshcore-home-gateway-<version>.pyz
ln -sfn meshcore-home-gateway-<version>.pyz /usr/local/lib/meshcore-home-gateway/current.pyz
ln -sfn /usr/local/lib/meshcore-home-gateway/current.pyz /usr/local/bin/meshcore-home-gateway
install -m 0644 /root/src/deploy/systemd/meshcore-home-gateway.service /etc/systemd/system/
systemctl daemon-reload
meshcore-home-gateway probe --serial /dev/serial/by-id/usb-<radio>-if00
install -D -m 0640 -g meshcore-home-gateway /root/src/deploy/config.example.toml \
  /etc/meshcore-home-gateway/config.toml
editor /etc/meshcore-home-gateway/config.toml && meshcore-home-gateway check-config
systemctl enable --now meshcore-home-gateway
```

The script writes the configuration from its answers instead (`meshcore-home-gateway config render
--answers FILE --output /etc/meshcore-home-gateway/config.toml --group meshcore-home-gateway`, with
the keys of the next section), which gives the same file with the same mode.

* **Unprivileged and with nesting, both set explicitly:** on Proxmox VE 8, `pct create` makes a
  privileged container unless `--unprivileged 1` is given, and on both versions only the web
  wizard ticks *nesting* by default. Debian 13's systemd needs nesting for its own services
  (credentials, namespaces) and for the gateway's sandboxing; without it, units fail with
  `243/CREDENTIALS` or `226/NAMESPACE`
  ([pct.conf(5)](https://pve.proxmox.com/pve-docs/pct.conf.5.html), *nesting*;
  [Proxmox forum](https://forum.proxmox.com/threads/lxc-debian-13-with-nesting-disabled-no-console.173418/)).
* **Device passthrough:** `dev0` creates a device node at the same path inside the container (a
  device, not a link) with the group as seen inside the container and mode 0660, and allows
  exactly this device; the service user is in `dialout`. Proxmox resolves the path when the
  container starts, which has two consequences:
  * the container does not start while the radio is unplugged, also not at host boot;
  * if the radio comes back with a different device number after re-plugging (for example
    `ttyACM1` instead of `ttyACM0`), the container keeps the old one until it restarts. The
    simple rule: after re-plugging the radio, `pct reboot 105`. Until then the gateway reports the
    radio as disconnected and keeps retrying, and its log says so when the host no longer has
    the old number: `radio: cannot connect ([Errno 19] the radio's device 166:0 is no longer on
    the host: it was plugged in again as ttyACM1 (166:1), which the container gets when it
    starts again (pct reboot on the Proxmox host) ...)`.

  The script writes `path=` explicitly because device names may contain `=`. It refuses a radio
  that another container of the host already passes through (a `devN` entry or an
  `lxc.mount.entry` of `pct config`, compared after following links, so `/dev/ttyACM0` and its
  `/dev/serial/by-id/` name are the same radio): a radio takes one client at a time, and the
  container that opens it second could not use it. With dialogs it says so and offers the
  radios again. A container that gets serial devices by their kernel names counts too
  ([Install](#install) says how to take them out).
* **Updates of the container:** the script installs `unattended-upgrades`, which installs
  Debian's updates every day (see [Operations](#4-operations)), and empties the package cache
  afterwards (`apt-get clean`). It limits the journal to 100 MB of the container's disk.
* **Clean environment:** `pct exec` passes the host's environment (locale, `PATH`) into the
  container; the script runs every command with `env -i` and a fixed `PATH`. When the host's
  `PATH` lacks `/usr/local/bin`, `pct exec 105 -- meshcore-home-gateway` fails with "Failed to
  exec"; name the program with its path, `pct exec 105 -- /usr/local/bin/meshcore-home-gateway
  check-config`, as the final message does.

### Unattended installation

`--answers FILE` skips all dialogs. The file has one `key=value` per line; empty lines and lines
starting with `#` are ignored. There are two kinds of keys:

* **Answers for the installer:** `setup` (`default` or `advanced`), `ct.id`, `ct.hostname`,
  `ct.storage`, `ct.disk_gb`, `ct.memory_mb`, `ct.bridge`, `ct.ip`, `ct.gateway`,
  `ct.template_storage`, `radio.choice` (a device path, such as the radio's in
  `/dev/serial/by-id/`, whose name the radio menu shows, or `tcp`; required, the script never
  guesses a device), `targets.channels` and
  `targets.contacts` (comma-separated indices and keys as offered by `meshcore-home-gateway probe
  --list`). An unknown key of this kind, or a malformed index or key, stops the script before it
  creates anything. An index or key that the radio does not offer becomes a target all the same,
  with a warning in the log.
* **Answers to the settings review** of `--update`, `--review` and `--reconfigure`
  ([below](#update-reconfigure-remove)): `review` (`recommended`, `keep` or `later`) for every
  item, and `review.<key>` with the same words for one, such as
  `review.messages.clean_received=recommended`; `meshcore-home-gateway config review` prints
  each item's line ([configuration.md](configuration.md#recommended-values-and-changed-defaults)).
  Another word stops the script before it does anything; a key that is no item of the review
  stops it before anything is written.
* **Every other key is a configuration setting** (`radio.host`, `mqtt.host`, `mqtt.password`,
  `airtime.budget_s_per_hour`, `commands.senders`, `commands.words`, …; see configuration.md) and
  goes into the configuration as given. The configuration check refuses unknown settings and
  invalid values: when the script installs a clone, before anything is created; otherwise in the
  new container right after the program is installed, before the radio is read (the message says
  how to remove the container). `homeassistant.language` sets the language of the names in Home
  Assistant (`en` when missing); a version before 1.1.0a4 refuses it.

Missing keys take the defaults above; without a broker address (or a radio address for TCP) the
script stops before it creates anything. Without `mqtt.username` the gateway logs in without a
user name, and `mqtt.password` alone is refused. The script logs in to the broker before it reads
the radio; a refused login is a warning, since the broker may be down meanwhile and the service
keeps trying. Keep the file private; it may contain the broker password. From a URL the file goes after `--`: `bash -c "$(wget -qO- URL)" -- --answers FILE`.

TLS without own files uses the container's system CA store. A file (`mqtt.ca_file`,
`mqtt.cert_file`, `mqtt.key_file`) must exist in the container when the configuration is written,
which a new container cannot: install first, then copy the files in (for example `pct push 105
ca.pem /etc/meshcore-home-gateway/ca.pem`) and set them with
`bash -c "$(wget -qO- URL)" -- --reconfigure 105 --answers FILE`.

### Update, reconfigure, remove

```sh
installer=https://github.com/dkuenzel/meshcore-home-gateway/releases/latest/download/meshcore-home-gateway-lxc.sh
# new version, same configuration
bash -c "$(wget -qO- $installer)" -- --update 105
# the settings the installed version recommends, asked again
bash -c "$(wget -qO- $installer)" -- --review 105
# dialogs again
bash -c "$(wget -qO- $installer)" -- --reconfigure 105
# an earlier release again (X.Y.Z is its version)
bash -c "$(wget -qO- $installer)" -- --release X.Y.Z --update 105
# roll back to an earlier version that is still installed
pct exec 105 -- ls /usr/local/lib/meshcore-home-gateway/ /etc/meshcore-home-gateway/
pct exec 105 -- ln -sfn meshcore-home-gateway-<old version>.pyz \
  /usr/local/lib/meshcore-home-gateway/current.pyz
# only if the update wrote a new configuration: the one before is config.toml.<old version>
pct exec 105 -- cp -p /etc/meshcore-home-gateway/config.toml.<old version> \
  /etc/meshcore-home-gateway/config.toml
pct exec 105 -- systemctl restart meshcore-home-gateway
# remove: first out of Home Assistant and off the broker, then the container
pct exec 105 -- systemctl stop meshcore-home-gateway
pct exec 105 -- meshcore-home-gateway retire --yes
pct stop 105 && pct destroy 105
```

* **Update** downloads (or builds) the new zipapp under a temporary name next to the old one and
  checks the current configuration with it; only then it moves it to
  `meshcore-home-gateway-<version>.pyz`, switches the `current.pyz` link and restarts the service. If the configuration does not pass, the old
  version stays active, also when the version string did not change. A newer version can refuse
  a configuration that an older one accepted (see the changelog); fix the setting it names, for
  example with `--reconfigure`, and update again (a setting the installed version does not know
  yet: see the next point). The `latest` address serves the latest release,
  never a pre-release (`a`, `b`, `rc`, `dev`): it does not find one, or installs an older release
  over it. Install or update to a pre-release with its own installer
  (`releases/download/vX.Y.Zrc1/meshcore-home-gateway-lxc.sh`) or with `--release X.Y.Zrc1`; the
  final message of a pre-release names its own installer. An update also installs the packages
  and the journal limit of [What the script does](#what-the-script-does) again, so an older
  installation gets `unattended-upgrades` with it. After the restart it runs the same self-test
  as an installation; with problems the new version keeps running, and the log shows the report
  and points to [Roll back](#update-reconfigure-remove). Last, every update names what to do
  after it, whether or not its review asked anything: with a topic ACL on the broker, the lines
  Home Assistant's user needs since the old version (`meshcore-home-gateway broker acl --since
  <old version>` prints them), and the dashboard to make again. The log lists them; in a
  terminal with whiptail a last box shows the version that runs, the self-test's result and these
  notes, in the language of `[homeassistant] language` (the new version's `config review
  --notes`). An installation whose version cannot be read (`meshcore-home-gateway --version`
  fails in the container) gets no settings review and no notes: the box shows the version and the
  self-test only.
* **The settings review** (from 2.3.0,
  [ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)):
  before the switch, the new version reads the configuration and lists what it changed since the
  installed version and what it recommends otherwise
  ([configuration.md](configuration.md#recommended-values-and-changed-defaults)). In a terminal,
  each setting whose change gives a right, shares more or deletes stored data, and each
  recommendation, gets a menu in the language of `[homeassistant] language`, with the answer chosen
  that leaves the value in effect, unless taking the recommended one changes none of these; a final
  screen lists the changes and the answers, with *Update now*, *Go through the changes one by one*
  and *Cancel*, which leaves the old version running. Without whiptail the same texts come as
  numbered prompts. Without a terminal, or with `--answers`, a changed default applies unless it
  gives a right or shares more (then its old value is written), and only the answers' `review`
  lines decide the rest; the log names what was left open. A new configuration is checked with the
  new version and put in place after the program, the old one kept as `config.toml.<old version>`.
  `--review 105` asks the same with the installed version and keeps the old file as
  `config.toml.<version>.review`; `--reconfigure` ends with it. Configuration settings in an
  answers file are ignored by `--update`, with a line in the log.
* **A setting that only the new version knows:** from 1.x to 2.0, a radio over TCP needs
  `tcp_unauthenticated = true` in `[radio]`, and commands over a broker connection without a user
  name, or without TLS to a broker beyond the gateway's host, need `insecure = true` in `[mqtt]`.
  `--reconfigure` cannot write them: it asks with the installed version, which does not know
  them, and `--update` asks nothing. Read first what each one accepts
  ([configuration.md](configuration.md#radio),
  [mqtt-api.md](mqtt-api.md#securing-the-broker)); a radio over USB, or a broker with credentials
  and TLS, needs neither. Then add the line by hand and update at once, because the installed
  version refuses the unknown setting at its next start:

  ```sh
  pct exec 105 -- sed -i '/^\[radio\]/a tcp_unauthenticated = true' /etc/meshcore-home-gateway/config.toml
  pct exec 105 -- sed -i '/^\[mqtt\]/a insecure = true' /etc/meshcore-home-gateway/config.toml
  bash -c "$(wget -qO- $installer)" -- --update 105
  ```

* **The privacy defaults after an update to 2.0.0:** only the messages of the channels that are a
  target are published, of other people's radios only their keys and types, and telemetry asks
  only the companions the household includes, and the contact targets and command senders, at
  once. Switch *Telemetry* on for each of the household's
  companions (or `meshcore-home-gateway contacts telemetry KEY on`); the changelog's
  **Breaking:** entries name the settings that keep the old behaviour. The messages that 1.x
  received on other channels stay in the history database (and in `history export` and `backup`)
  until they are `messages_days` old, 30 days by default; since 2.1 the `history` document and
  Home Assistant's *Message history* leave them out, and since 2.2 the start deletes them (below).
  To be rid of them at once with 2.0 or 2.1, stop the service and delete
  `/var/lib/meshcore-home-gateway/history.sqlite3` with its `-wal` and `-shm` files: the gateway
  starts a new history, without the rest of the old one.
* **The history after an update to 2.2:** with `[messages] publish_channels = "targets"`, the
  default, every start deletes from the history database, for good, the messages received on a
  channel that is no target's or that `ignore_channels` names: those that 1.x kept of every
  channel, and those kept while `publish_channels` was `"all"`. The gateway's own messages stay.
  The log says how many went (`history: received messages of channels not published deleted`).
  Check the targets' `channel_index` before the update: a mistyped one deletes the messages of
  the channel meant. To keep a copy, export the messages in the container before the update
  (`meshcore-home-gateway history export > messages.jsonl`;
  [privacy.md](privacy.md#other-people)).
* **The heard nodes after an update to 2.2:** a configuration that does not set `[contacts]
  heard_nodes` keeps and publishes of other people's radios their names, when they were heard and
  their signal again (`"full"`,
  [ADR 0032](decisions/0032-heard-nodes-kept-with-name-signal-and-time-by-default.md)); a node
  kept under 2.0's or 2.1's default gets its name back with its next advert. A configuration that
  sets `heard_nodes` keeps its value; one that set `"full"` can drop the line. To keep what 2.0
  and 2.1 kept, add `heard_nodes = "keys"` to `[contacts]` in
  `/etc/meshcore-home-gateway/config.toml` before the update: both know the setting
  ([privacy.md](privacy.md#other-people)).
* **The advert button after an update to 2.2:** Home Assistant gets *Send advert nearby*, which
  anyone who uses it can press ([home-assistant.md](home-assistant.md#advert-nearby)). With a
  broker ACL, Home Assistant's user needs `topic write <base_topic>/<node_id>/advert/send` for it
  ([mqtt-api.md](mqtt-api.md#securing-the-broker)): the example ACL of earlier versions lacks it,
  and without it the button does nothing. To keep it from Home Assistant's users, add
  `radio_controls = false` to `[homeassistant]` in `/etc/meshcore-home-gateway/config.toml` right
  before the update and update at once: the installed 2.0 or 2.1 does not know the setting and
  refuses it at its next start.
* **Telemetry after an update** from 1.0.0, or from 1.1.0a1 with telemetry off, with
  `[telemetry] ask = "all"`: telemetry is on from 1.1.0a2 on, and the first time it runs on the
  state directory it asks nobody for an hour
  after the radio connects (*Telemetry status* `paused`, reason `first_start`; the log names the
  number of companions it will ask). Exclude every companion that is not the household's in that
  hour ([companions.md](companions.md)). With a broker ACL, Home Assistant's user needs
  `topic write <base_topic>/<node_id>/contacts/+/telemetry` for the switch *Telemetry*
  ([mqtt-api.md](mqtt-api.md#securing-the-broker)): the example ACL of earlier versions lacks it,
  and without it the switch does nothing. To update from 1.0.0 without any request, switch
  telemetry off right before the update; 1.0.0 refuses the `[telemetry]` table when it starts, so
  update at once:

  ```sh
  pct exec 105 -- sh -c 'grep -q "^\[telemetry\]" /etc/meshcore-home-gateway/config.toml || printf "\n[telemetry]\nenabled = false\n" >> /etc/meshcore-home-gateway/config.toml'
  bash -c "$(wget -qO- $installer)" -- --update 105
  ```

  A configuration copied from the 1.1.0a1 example says `enabled = false`: remove that line to follow
  the new default.
* **Reconfigure** reads the current configuration (`meshcore-home-gateway config answers`) and
  offers its values as defaults: an empty password keeps the current one while the user name stays
  the same (with a new user name it means no password, so an answers file that changes
  `mqtt.username` gives `mqtt.password` too; an empty user name removes both), and settings the
  dialogs do not ask for are kept. The broker login is checked before the service is stopped, with
  the version installed in the container (one from before the check skips it). Selected targets keep
  their aliases, all of them when several aliases name the same channel or contact. Targets and
  command senders that the radio does not offer (a contact that is not a chat contact, a channel
  slot without a name) are kept as well, and the log names them. Unticking a sender with a code
  secret leaves the secret in the codes file, where the gateway ignores it: until
  `meshcore-home-gateway commands revoke <key>` in the container and a restart, the commands of the
  senders without a secret are refused as `code_missing`, and the self-test's report names them
  ([configuration.md](configuration.md#commands)). The service is stopped while the script reads the
  radio and started again afterwards, also when a step fails or the script is interrupted (Ctrl-C, a
  closed SSH session). Until the settings review at its end is done, the configuration and the
  password file before stay as `config.toml.reconfigure` and `mqtt-password.reconfigure` next to
  them: a step that fails, *Cancel* on the review's final screen or an interruption puts them back
  before the service starts again. Meanwhile the radio keeps up to 16 received messages for the
  gateway; more are lost, so do not leave the dialogs open for long on a busy mesh. The container
  and the radio connection stay as installed: answers for them (`radio.choice`, `ct.*`) stop the
  script. A TCP radio's address changes with the settings `radio.host` and `radio.port` in an
  answers file; a serial radio under a new name is passed through again by hand (see
  Troubleshooting).
* **Roll back** works for versions that are still in `/usr/local/lib/meshcore-home-gateway/`.
  An update keeps the files of other versions, but replaces the file of its own version: after an
  update with an unchanged version string (a checkout of `main` between two releases) there is
  nothing to roll back to. The unit file is not rolled back: the one the update installed stays;
  a release's unit names its version in its second line
  (`pct exec 105 -- head -2 /etc/systemd/system/meshcore-home-gateway.service`).
  Check the configuration with the old version first (`pct exec 105 -- python3 -I
  /usr/local/lib/meshcore-home-gateway/meshcore-home-gateway-<old version>.pyz check-config`):
  settings added later are refused by older versions, and a refused file keeps the service
  stopped. Since 2.3 an update that wrote a new configuration kept the one before as
  `config.toml.<old version>` (the log of the update says so): put it back before the restart,
  as above, because a version before 2.3 refuses what the review writes (`[settings]`,
  `[telemetry] last_known_days`, `[updates] check`). Changes made since the update, with
  `--review` or `--reconfigure`, go with it.
* **Roll back to 2.2** from 2.3: put back the configuration the update kept, as above; 2.2
  refuses the settings 2.3 added, such as the table `[updates]`. The daily update check's timer stays
  and stops checking: its unit runs only while the gateway's runtime directory holds
  `/run/meshcore-home-gateway/update-check`, which 2.2 never writes and systemd removes when the
  gateway stops; after `--release 2.2.1 --update`, which installs 2.2's unit before the restart,
  only once the container restarted, and until then 2.2's program fails the check each day
  without sending anything. The roll back leaves three retained topics on the broker that 2.2
  neither publishes nor clears: `counts`, `update` and `findings`. Once 2.2 runs, clear them with
  an empty retained message on each; for node `radio1`, with the broker's address and a user
  that may write them (`-h`, `-u`, `-P`):

  ```sh
  mosquitto_pub -r -n -t meshcore/radio1/counts
  mosquitto_pub -r -n -t meshcore/radio1/update
  mosquitto_pub -r -n -t meshcore/radio1/findings
  ```

  Then make the dashboard again with 2.2's `meshcore-home-gateway dashboard` and paste it
  ([home-assistant.md](home-assistant.md#dashboard)): the dashboard of 2.3 names entities that
  2.2 does not announce. A later update to 2.3 installs the check again.
* **Roll back to 2.1** from 2.2 leaves the retained topic `refused_commands` on the broker, which
  2.1 neither publishes nor clears. Once 2.1 runs, clear it with an empty retained message, as
  the changelog of 2.2 gives it; for node `radio1`, with the broker's address and a user that may
  write it (`-h`, `-u`, `-P`):

  ```sh
  mosquitto_pub -r -n -t meshcore/radio1/refused_commands
  ```

  Then make the dashboard again with 2.1's `meshcore-home-gateway dashboard` and paste it
  ([home-assistant.md](home-assistant.md#dashboard)): the dashboard of 2.2 reads the refusals
  from *Refused commands*, which 2.1 removes from Home Assistant as it removes every entity its
  discovery no longer has. The refusals stay in the state file, where 2.2 finds them again. The
  history database keeps working; 2.1 leaves the column `nonce` empty in the rows it adds, and
  the dashboard of 2.2 shows those as it shows a message of 2.1: it cuts their delivery code by
  the setting of `confirm_nonce` of the time it shows them.
* **Roll back to 2.0** from 2.1 leaves three kinds of retained topics on the broker that 2.0
  neither publishes nor clears: `pending`, `config` and the drafts of Home Assistant's chats,
  `homeassistant/draft/<kind>/<chat>`, which the stop of 2.1 empties but leaves retained. Once 2.0
  runs (2.1 would publish them again), clear them with an empty retained message on each, as the
  changelog of 2.1 gives them; for node `radio1`, with the broker's address and a user that may
  write them (`-h`, `-u`, `-P`):

  ```sh
  mosquitto_pub -r -n -t meshcore/radio1/pending
  mosquitto_pub -r -n -t meshcore/radio1/config
  mosquitto_sub -t 'meshcore/radio1/homeassistant/draft/#' --retained-only --remove-retained -W 2
  ```

  Then make the dashboard again with 2.0's `meshcore-home-gateway dashboard` and paste it
  ([home-assistant.md](home-assistant.md#dashboard)): the dashboard of 2.1 names entities that
  2.0 does not announce, and its version card asks to update the gateway. An entity of 2.1 that
  Home Assistant keeps afterwards can be deleted under *Settings → Entities*. The history
  database keeps working; 2.0 leaves the columns 2.1 added empty.
* **Roll back to 1.x** from 2.0 or later keeps the state directory, which 1.x reads in its own
  way (#95). 1.x knows no inclusions (`[telemetry] ask` is 2.0's): it asks every companion that
  is not excluded, other people's too. And the first exclusion made under 1.x writes
  `telemetry-excluded.json` without the household's inclusions, so that 2.0, back again, asks
  none of the household's companions (*Telemetry* off on each). Before the roll back, keep a
  copy of the file and switch telemetry off for 1.x (`enabled = false` in `[telemetry]`, removed
  again after the return; 1.0.0 refuses the table, and has no telemetry):

  ```sh
  pct exec 105 -- cp -p /var/lib/meshcore-home-gateway/telemetry-excluded.json /root/
  ```

  Back on 2.0 or later, with the service stopped, put the copy back (`cp -p
  /root/telemetry-excluded.json /var/lib/meshcore-home-gateway/`) if 1.x changed the file; an
  exclusion made under 1.x is gone then, and a companion the household did not include is not
  asked anyway.
  Messages that the stop kept for the next start (`outbox` in `state.json`, with their texts)
  stay there while 1.x runs, which ignores them; the next start of 2.0 or later ends those whose
  `queue_ttl_s` has passed, `expired` or `failed`, as their final delivery event.

## 3 Other Linux systems

Requirements: systemd, Python 3.11 or newer, paho-mqtt 2.x. On Debian 13 both come from the
distribution; on older systems install paho-mqtt from PyPI in a virtual environment and adjust the
interpreter line. Run the steps as root in a clone of this repository (at the tag of the release
you install, so that the unit and the example configuration match).

The zipapp comes from a release or from the clone. A release file can be verified before it is
installed: `SHA256SUMS` shows that the download is complete, the attestation that this repository's
release workflow built it from the tag (the command checks both, `--repo` alone would accept any
workflow and branch of the repository)
([ADR 0013](decisions/0013-signed-releases-with-github-artifact-attestations.md)). The second
command needs the GitHub CLI `gh`, logged in (`gh auth login`); the release also carries the
attestation as a Sigstore bundle (`meshcore-home-gateway-X.Y.Z.sigstore.json`) for other Sigstore
clients.

```sh
# either: the release file, verified (X.Y.Z is the version)
sha256sum --check --ignore-missing SHA256SUMS
gh attestation verify meshcore-home-gateway-X.Y.Z.pyz --repo dkuenzel/meshcore-home-gateway \
  --signer-workflow dkuenzel/meshcore-home-gateway/.github/workflows/release.yml \
  --source-ref refs/tags/vX.Y.Z --deny-self-hosted-runners
# or: built from the clone
python3 tools/build_pyz.py --interpreter '/usr/bin/python3 -I' \
  --output meshcore-home-gateway-X.Y.Z.pyz
```

```sh
apt install python3 python3-paho-mqtt
install -d /usr/local/lib/meshcore-home-gateway
install -m 0755 meshcore-home-gateway-X.Y.Z.pyz /usr/local/lib/meshcore-home-gateway/
useradd --system --user-group --groups dialout --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin meshcore-home-gateway
install -D -m 0640 -g meshcore-home-gateway deploy/config.example.toml \
  /etc/meshcore-home-gateway/config.toml
python3 -I /usr/local/lib/meshcore-home-gateway/meshcore-home-gateway-X.Y.Z.pyz install switch \
  --unit deploy/systemd/meshcore-home-gateway.service
editor /etc/meshcore-home-gateway/config.toml && meshcore-home-gateway check-config
systemctl enable --now meshcore-home-gateway
```

`install switch` makes the file the installed program (`current.pyz` and
`/usr/local/bin/meshcore-home-gateway` point at it), installs the unit and the two units of the
daily update check, which the program carries ([configuration.md](configuration.md#updates)),
reloads systemd and starts the check's timer. The check runs only while the service has
written that `[updates] check` is on.

To update, check the configuration with the new version first, then switch to it with the unit
of its tag. The unit changes with releases: since 2.0 it gives a stop 90 s
(`TimeoutStopSec`), which the gateway needs to wait for the acknowledgement of a message in
flight; the unit of 1.x gives 20 s.

```sh
install -m 0755 meshcore-home-gateway-X.Y.Z.pyz /usr/local/lib/meshcore-home-gateway/
python3 -I /usr/local/lib/meshcore-home-gateway/meshcore-home-gateway-X.Y.Z.pyz check-config
python3 -I /usr/local/lib/meshcore-home-gateway/meshcore-home-gateway-X.Y.Z.pyz install switch \
  --unit deploy/systemd/meshcore-home-gateway.service
systemctl restart meshcore-home-gateway
```

The command line's texts follow `LANGUAGE`, `LC_ALL`, `LC_MESSAGES` and `LANG`
([configuration.md](configuration.md#language-of-the-command-line)); `LANGUAGE=en` keeps them
English. The service's log is always English.

On a desktop distribution, ModemManager may probe a serial device that appears, and brltty may
claim some USB-UART bridges: either keeps the radio from answering the gateway. Remove them where
nothing needs them, or tell ModemManager to leave the radio alone with the udev property
`ID_MM_DEVICE_IGNORE=1` in a rule for its vendor and product. Where two boards share one `by-id`
name, a udev rule that matches the USB port path gives each a fixed name of its own; set that
name as `device` in `[radio]` ([Boards](#boards)).

## 4 Operations

| Task | Command (inside the container) |
| --- | --- |
| Logs | `journalctl -u meshcore-home-gateway -f` |
| Status | `systemctl status meshcore-home-gateway` (shows radio state and queue) |
| What the gateway reports | `meshcore-home-gateway status` (its retained documents; `--json`) |
| Check everything | `meshcore-home-gateway doctor` (configuration, broker, gateway, this host) |
| Check the configuration | `meshcore-home-gateway check-config` |
| Check the broker login | `meshcore-home-gateway check-config --broker` |
| Check for a new version now | `systemctl start meshcore-home-gateway-update-check; journalctl -u meshcore-home-gateway-update-check -o cat --since -5min` (while `[updates] check` is on; not `update check` as root, whose files the gateway cannot read): the check's line names the newest release and the installed version, or why it failed; Home Assistant shows the result within the hour, when the gateway next reads it |
| Watch the bus | `meshcore-home-gateway listen` |
| Send a test message | `meshcore-home-gateway send --wait 60 <alias> "test"` |
| Inspect the radio | `systemctl stop meshcore-home-gateway && meshcore-home-gateway probe --serial <device>` |
| Change the radio's settings | stop the service, use MeshCore's command line client, start the service ([below](#changing-the-radios-settings)) |
| Back up | `meshcore-home-gateway backup /root/gateway-$(date +%F).tar.gz` (below) |
| Export the history | `meshcore-home-gateway history export --format csv > messages.csv` for a spreadsheet (Excel may drop the `'` before a text that reads as a formula when it saves the file as CSV and opens it again); programs read the default, `--format jsonl`, which keeps every text exact |
| Forget a contact | `meshcore-home-gateway contacts remove --forget <key>` ([what goes](privacy.md)); without `--forget` the contact's chat, positions and readings stay until they age out |
| Before the container goes | `systemctl stop meshcore-home-gateway && meshcore-home-gateway retire --yes` |

`status` exits with 1 while the gateway is offline or its health section degraded, `doctor` when
a check finds a problem; both suit a monitoring script. `doctor` checks what is easily missed:
the broker login and whether the broker takes clients without one,
TLS, a radio over TCP, the radio's clock, a contested TCP link, firmware the gateway is not
tested with, the health section, the free space, automatic security updates and a restart that
updates wait for. From the gateway's findings it also names what only the running gateway
knows: a radio plugged in again under another device number, a radio in its download mode, the
gateway's own restart that an update waits for, and a daily update check that has not succeeded
for three days.

* **Service:** `Type=notify` with a 60 s watchdog; restart after 5 s on failure, not on
  configuration errors (exit code 78). Each further automatic restart waits longer, up to 5
  minutes from the seventh on, and systemd never gives up: a crash loop does not end in the
  `failed` state, and Home Assistant shows the gateway unavailable meanwhile
  ([home-assistant.md](home-assistant.md)). The count begins again only when the service is
  started by hand (`systemctl restart`, as the installer's `--update` and `--reconfigure` do, and
  `--review` when it changed the configuration), when the container restarts, and at
  `systemctl reset-failed meshcore-home-gateway`, which does not restart it;
  `systemctl show -p NRestarts meshcore-home-gateway` shows it. The service may use 192 MB of
  memory (`MemoryMax=`): a leak ends with the service restarted, not with another process of the
  container killed. A stop waits up to a minute for the acknowledgement of a message in flight
  (`TimeoutStopSec=90`) and keeps the queued messages for the next start.
  `systemd-analyze security meshcore-home-gateway` rates the unit's exposure at 1.6 (lower is
  better).
* **The daily update check:** `meshcore-home-gateway-update-check.timer` starts
  `meshcore-home-gateway-update-check.service` once a day at a random hour, and after a day the
  container was off. The service runs only while `/run/meshcore-home-gateway/update-check`
  exists, which the gateway writes at its start while `[updates] check` is on, in its runtime
  directory, which systemd removes when the gateway stops: a stopped gateway checks nothing
  ([configuration.md](configuration.md#updates)). It runs as the gateway's user, without the
  radio, the devices and the configuration, and writes only `update/` of the state directory.
  `systemctl list-timers meshcore-home-gateway-update-check.timer` shows the next run,
  `journalctl -u meshcore-home-gateway-update-check` why a check failed (`update check failed:
  network`).
* **Updates of the container:** the container is a Debian system and needs Debian's updates;
  `--update` updates only the gateway. The installer installs `unattended-upgrades`, which
  installs the updates of Debian's security archive and point releases every day, as its
  default configuration in `/etc/apt/apt.conf.d/50unattended-upgrades` says, and never reboots
  (the kernel is the host's). A running service keeps the Python, paho-mqtt and libraries it
  started with, and so notices when an update replaced them, as `needrestart` does: a file it
  started with (the interpreter, the standard library, paho-mqtt) that has another inode or is
  gone, and a library it loaded, such as OpenSSL, that `/proc/self/maps` marks as deleted. Once
  no message is queued or being delivered it stops as at any stop, keeping what a stop keeps, and
  exits with status 75, which systemd answers with a start (`Restart=on-failure`); the journal
  says what was replaced (`an update replaced …`). systemd counts that start as an automatic
  restart, as after a crash (*Service*, above): the first comes after 5 s, and with each further
  one since the last start by hand the gateway stays away longer, up to 5 minutes from the
  seventh on. After several such updates, `systemctl reset-failed meshcore-home-gateway` starts
  the count again without a restart (`systemctl show -p NRestarts meshcore-home-gateway` shows
  it). Started by hand,
  without systemd, it goes on with the old ones. `systemctl list-timers
  apt-daily-upgrade.timer` shows the next run, and `apt-config dump APT::Periodic` must show
  `APT::Periodic::Update-Package-Lists` and `APT::Periodic::Unattended-Upgrade` with `"1"` (the
  package switches itself on when it is installed without dialogs); `doctor` warns when either
  is `"0"` or missing. An installation from before this version gets the package with its
  next `--update`.
* **Disk:** the container has 2 GB. The installer limits the journal to 100 MB
  (`/etc/systemd/journald.conf.d/meshcore-home-gateway.conf`; Debian's default is a tenth of the
  file system); the history is bounded by its own limits ([configuration](configuration.md#history)),
  and the `health` section of `state` reports the free space (`disk_free_mb`).
* **Hardening further:** where the broker has a fixed address, a drop-in can limit the service
  to it (`systemctl edit meshcore-home-gateway`: `[Service]`, `IPAddressDeny=any`,
  `IPAddressAllow=<broker address>` and, for a radio over TCP, the radio's address). It needs
  systemd to load a BPF program, which an unprivileged container cannot where the host forbids
  unprivileged BPF; systemd then goes on without the filter and says so only at debug level
  ([platform notes](platform-notes.md#debian-systemd-and-linux)). Check that it holds:
  `systemd-run --wait -p IPAddressDeny=any python3 -c "import socket;
  socket.create_connection(('deb.debian.org', 80), 5)"` must fail. It suits a virtual machine
  or a host of its own better than the container.
* **State and backup:** `meshcore-home-gateway backup FILE` writes all of it into one archive
  (tar.gz, mode 0600) while the service runs: the configuration, the three files of
  `/var/lib/meshcore-home-gateway/` (the history copied with SQLite's online backup) and
  `MANIFEST.json`, which names the version and where each file came from. The configuration goes
  without the broker password, and the archive without the command senders' code secrets, unless
  `--with-secrets` (which also takes the file `password_file` names and the one `codes_file`
  names, as `password` and `command-codes`); without it, set the password again after a restore
  and enrol the senders anew. To restore, in the container as root: stop the service, unpack
  the archive into a private directory, and put each file back with its owner, group and mode.
  The archive holds every file as `root` with mode 0600; a file copied so cannot be read by the
  service, which then stops with a configuration error. The configuration and the secrets are
  `root:meshcore-home-gateway` 0640, so that the service's group reads them, and the state is the
  service's own. The secrets go where `MANIFEST.json` says they came from (`password_file`,
  `codes_file`), here the usual paths; leave out the line of a file the archive does not hold
  (`files` in `MANIFEST.json`). The history uses SQLite's write-ahead log: a stop that was cut
  short (the stop timeout, the watchdog, a crash) leaves `history.sqlite3-wal` and
  `history.sqlite3-shm` beside it. Remove both before the restore, or SQLite applies the old log
  to the restored history at the next start, and the history is the old one:

  ```sh
  systemctl stop meshcore-home-gateway
  rm -f /var/lib/meshcore-home-gateway/history.sqlite3-wal /var/lib/meshcore-home-gateway/history.sqlite3-shm
  mkdir -m 0700 /root/restore && tar -xzf FILE -C /root/restore && cd /root/restore
  install -m 0640 -o root -g meshcore-home-gateway config.toml /etc/meshcore-home-gateway/config.toml
  install -m 0640 -o root -g meshcore-home-gateway password /etc/meshcore-home-gateway/mqtt-password
  install -m 0640 -o root -g meshcore-home-gateway command-codes /etc/meshcore-home-gateway/command-codes
  install -m 0600 -o meshcore-home-gateway -g meshcore-home-gateway state/* /var/lib/meshcore-home-gateway/
  systemctl start meshcore-home-gateway
  ```

  By hand: back up
  `/etc/meshcore-home-gateway/` (`config.toml`, and `mqtt-password` where the installer wrote it,
  and the file `codes_file` names) and the three files of
  `/var/lib/meshcore-home-gateway/`. Stop the service for the copy (`systemctl stop
  meshcore-home-gateway`), or use a Proxmox backup of the whole container (`vzdump`): a backup of
  the running container holds the files as a power cut would leave them, which both survive
  (`state.json` is replaced atomically, the history uses SQLite's write-ahead log). Keep backups
  private and encrypted: `mqtt-password` (or, on an installation from before 2.0, the
  configuration) holds the broker password, `state.json` and `history.sqlite3` hold positions of
  the household's companions and message texts, and the history also other people's names, keys
  and channel texts
  ([what the gateway keeps](privacy.md)). Restore the three state files together and with the
  service stopped, and remove the old history's `-wal` and `-shm` first, as above; a Proxmox
  backup brings back the whole container, the log with its history. The service holds
  `state.json` in memory and writes it whole while it runs,
  over a copy restored meanwhile; an older `state.json` beside
  a newer `telemetry-excluded.json` brings back documents of companions excluded since, and an
  older `telemetry-excluded.json` asks companions excluded since.
  * `state.json` holds the newest accepted command time per sender (without it a restored system
    accepts older recorded commands again until a sender sends a new one, within `max_age_s`),
    and for a sender with a code secret the time step of its last accepted code (without it, a
    code seen in the last 90 seconds would serve once more) and the times of its wrong codes
    within the last hour (`command_code_failures`; without them a restored system gives a
    guesser up to 5 new guesses); the latest five refused commands (`command_refusals`, without
    their words: what `refused_commands` publishes);
    the Home Assistant components last announced; the contacts whose documents are published;
    the last document of each companion whose answers are current, with its position and
    readings, so that they still expire after a restart without the radio (kept in its latest
    state, also once expired, until the radio's table is read again); the last checked advert of
    each companion (its time and whether it carried a position, no position); the radio
    profile's memory; the telemetry schedule: per companion when it is next due, its unanswered
    requests, when it last answered, was asked and flooded, how long its answers count and when
    one last carried a position, and whether it was last moving, no positions; and what is left
    of the first-start hour; the airtime budget's level; from the start of a stop, the
    messages on their way, the one in flight included, until the next start takes them; and the
    contacts whose forget has not ended (`forget`, their keys and when it began; the next start
    finishes it, [ADR 0037](decisions/0037-forgetting-a-contact.md)); and the activity counters
    (`counts`, without them they start again from 0). A backup from before a
    forget brings the contact's data back: forget it again after the restore.
  * `telemetry-excluded.json` holds the companions the household excluded from telemetry, and
    with `[telemetry] ask = "household"` those it included: without it a restored system asks the
    excluded ones again, or no longer the included ones. An exclusions file that cannot be parsed
    is left as it is and pauses telemetry: fix it (`{"excluded": [keys], "included": [keys]}`,
    `included` optional) or delete it, then
    restart the service.
  * `history.sqlite3` holds the history: messages, positions, the companions' readings and the
    nodes heard ([configuration](configuration.md#history)); copy it only with the service
    stopped, or with `sqlite3 history.sqlite3 ".backup copy.sqlite3"`.
* **Broker password:** the installer keeps it in `/etc/meshcore-home-gateway/mqtt-password` (0640
  `root:meshcore-home-gateway`), which `[mqtt] password_file` names; `--reconfigure` moves a
  password that is still in the configuration there. To keep it from the service user too, hand it
  to the service as a systemd credential: a drop-in (`systemctl edit meshcore-home-gateway`) with
  `[Service]` and `LoadCredential=mqtt-password:/etc/meshcore-home-gateway/mqtt-password`, then
  `chmod 0600` the file. The service reads systemd's copy of a credential named like the file,
  the command line (as root) the file itself. `--reconfigure` writes the file with mode 0640
  again; set 0600 after it. The file `codes_file` names works the same way
  (`LoadCredential=command-codes:/etc/meshcore-home-gateway/command-codes`); `commands enrol`
  keeps its mode. The installer sets up neither credential.
* **Times:** the gateway's documents and events give times in UTC; the journal shows the
  container's local time, which the installer takes from the host (`--timezone host`).
* **Retained documents** stay on the broker after the gateway is removed, and its devices in Home
  Assistant. `meshcore-home-gateway retire --yes`, with the service stopped and Home Assistant
  running, removes the devices (each bound first, so that Home Assistant also drops what earlier
  versions announced), clears every retained document under the gateway's topics and every
  retained message of its Homie device, also with `[homie]` off now while the broker still lets
  the gateway's user read and write `homie/meshcore-<node_id>/#`, and leaves its availability
  `offline`. Then it looks again: a retained message left is an error. Without `--yes` it counts
  what it would do. By hand: for example,
  `mosquitto_sub -t 'meshcore/radio1/#' -t 'homie/meshcore-radio1/#' --retained-only
  --remove-retained -W 2` (Mosquitto 2.0), or one by one with `mosquitto_pub -r -n -t <topic>`.
* **Logs contain no message texts** at the default level; set `log_level = "debug"` temporarily to
  see them.
* **Metrics for Prometheus** come from an exporter beside the gateway, which has no listener of
  its own: [`contrib/mqtt2prometheus`](../contrib/mqtt2prometheus/README.md) has configurations
  for mqtt2prometheus that read `state`, `stats` and the contacts' documents.

### What the gateway does by itself, and what is left to you

The gateway keeps running without the household. Some steps stay with people on purpose: they
grant a right, give consent, delete data, or touch the radio's identity. A few others are left
to the administrator for now.

**By itself:**

* **The radio's clock** follows the host's: moved forward at connect and every minute, and set
  back by a restart of the radio when it is a minute to an hour ahead
  ([`[radio]`](configuration.md#radio)).
* **The radio's profile** is compared at every connect and set back where the radio drifted; the
  contact targets and command senders stay on the radio as favourites
  ([`[radio.profile]`](configuration.md#radioprofile)).
* **Asking for position and battery:** the companions the household includes, and the contact
  targets and command senders, are asked on a schedule, in airtime lanes of their own; their
  values expire when they stop answering ([`[telemetry]`](configuration.md#telemetry)).
* **Retries and reconnects:** a direct message is sent up to `max_attempts` times until it is
  acknowledged, and flooded after `flood_after` unacknowledged attempts
  ([`[messages]`](configuration.md#messages)). The radio and the broker are reconnected without a
  restart, systemd restarts a crashed or hung service, and a stop keeps the queue for the next
  start ([Operations](#4-operations)). After an update replaced Python, paho-mqtt or a library
  the service loaded, it restarts itself once no message is on its way (above).
* **Warnings** go to the log, to `state` and to Home Assistant (*Gateway degraded*, and the
  problems on the dashboard's *Overview*); `doctor` checks what is easily missed. At every connect
  the log says when the burst cannot hold an alert and an advert at the radio's preset: a
  `[airtime] burst_s` set too small, or the derived one held at its cap at the slowest presets
  ([Radio presets](configuration.md#radio-presets)).
* **Cleanup:** the history ages out by its limits ([`[history]`](configuration.md#history)); a
  draft unchanged for 15 minutes is emptied
  ([Writing and sending](home-assistant.md#writing-and-sending)); a retained document that
  another client overwrites is put back ([Securing the broker](mqtt-api.md#securing-the-broker));
  the entities come back after Home Assistant restarts
  ([How discovery behaves](home-assistant.md#how-discovery-behaves)); and the installer's
  container installs Debian's security updates every day (above).

**Left to you:**

* **Rights at the broker.** The gateway holds none. The broker's owner gives it a user and, with
  commands, an ACL ([Securing the broker](mqtt-api.md#securing-the-broker)); Home Assistant needs
  its MQTT integration once ([add it](https://my.home-assistant.io/redirect/config_flow_start/?domain=mqtt)).
  With Home Assistant's Mosquitto add-on, a Home Assistant user, by its login name, can be the
  gateway's user ([users](https://my.home-assistant.io/redirect/users/)). With an ACL, the
  add-on's documentation says that Home Assistant expects its users `homeassistant` and `addons`
  to read and write every topic, and asks for `topic readwrite #` for both
  ([Access Control Lists](https://github.com/home-assistant/addons/blob/master/mosquitto/DOCS.md#access-control-lists-acls),
  read on 2026-11-15). With that ACL, Home Assistant and every add-on that logs in as `addons`
  can write what only the gateway should: the `command` events, which trigger the automations,
  the other event topics and the documents
  ([Securing the broker](mqtt-api.md#securing-the-broker); T6 and B3 in the
  [threat model](threat-model.md#b3-the-gateway-and-the-broker)). The limits that the example
  ACL puts on Home Assistant's user, and the lines a release adds, do not apply there; they
  matter for another broker, or for a Home Assistant that logs in with a user of its own. What
  remains: the gateway puts back a document that another client overwrites while it runs. A
  code secret does not help here: it checks a command that comes over the mesh, not a `command`
  event written to the broker. So trust every add-on that uses the broker as you trust Home
  Assistant, or use another broker, where the example ACL applies.
* **Rights in Home Assistant and over the mesh.** What Home Assistant's users may change
  (`[homeassistant] controls`, `radio_controls`), who may command (`[commands] senders` and
  `words`, chosen at installation, changed with `--reconfigure`), and each sender's code secret
  (`commands enrol` and `commands revoke` in the container, then a restart)
  ([`[commands]`](configuration.md#commands)). Neither Home Assistant nor the mesh can change
  them.
* **Consent.** A person allows the gateway to ask for their position on their own device, in the
  MeshCore app; the gateway can neither read nor set that
  ([companions.md](companions.md#on-each-companion)). Whom it asks is the household's switch
  *Telemetry* on each companion
  ([Telemetry](home-assistant.md#telemetry-of-the-households-companions)).
* **Deleting.** Removing a contact keeps its chat and the history of it;
  `contacts telemetry --forget KEY off` deletes its readings and its positions from telemetry at
  once ([what the gateway keeps](privacy.md)). Home Assistant keeps a record of its own
  ([Privacy](home-assistant.md#privacy)).
* **The radio's identity, firmware and settings.** The gateway never replaces or exports the
  radio's key and never flashes firmware: a factory reset gives the radio a new key, which every
  companion must add again, and firmware goes on by cable ([Boards](#boards)). The preset, the
  transmit power and the channels are set with MeshCore's tools: the preset and the transmit
  power by the rules for your band, the channels as the household needs
  ([below](#changing-the-radios-settings), [Local rules](configuration.md#local-rules)). After
  the radio was plugged in again, restart the container
  ([What the script does](#what-the-script-does)).
* **Updates.** `--update` runs on the Proxmox host
  ([Update, reconfigure, remove](#update-reconfigure-remove)); a new major version names its
  steps in the changelog. After an update whose changelog says so (each minor and major version,
  and each patch that changes the dashboard), after a new target and after contacts got a
  device, make the dashboard again and paste it into Home Assistant
  ([Dashboard](home-assistant.md#dashboard)). Making the dashboard again and updating recur with
  releases; #169 (the
  dashboard) and #185 (fewer manual steps) track taking them off the administrator.

### Changing the radio's settings

The gateway writes only what its managed profile names ([`[radio.profile]`](configuration.md#radioprofile));
the radio's preset, its transmit power, its channels and its other settings are set with
MeshCore's own tools. The radio serves one client at a time, and the service holds its port for
itself, so the service stops first. Without unplugging the radio, MeshCore's command line client
`meshcore-cli` reaches it from inside the container, as root, at the device of `[radio]`:

```sh
systemctl stop meshcore-home-gateway
apt install python3-venv                                   # once
python3 -m venv /root/meshcore-cli                         # an environment of its own
/root/meshcore-cli/bin/pip install meshcore-cli==1.6.10
/root/meshcore-cli/bin/meshcli -s /dev/serial/by-id/usb-<radio>-if00 infos
/root/meshcore-cli/bin/meshcli -s /dev/serial/by-id/usb-<radio>-if00 set tx 14
systemctl start meshcore-home-gateway
```

The gateway restricts none of these settings by region or law: set the preset and the transmit
power by the rules for your band ([Local rules](configuration.md#local-rules)), the channels as
the household needs.
`set tx 14` above is an example, not a recommendation.

A radio over TCP is reached the same way from the gateway's container, the only host that should
reach it ([`[radio]`](configuration.md#radio)), with
`/root/meshcore-cli/bin/meshcli -t <address> -p 5000 infos`. Stop the service first here too:
else the gateway takes the link back within a second. Another computer that reaches the radio's
port could read its private key, so do not open the radio's network to one for this. This page
was written against meshcore-cli 1.6.10 from its source; the project does not test it.

* **Where it comes from.** meshcore-cli is not in Debian 13. It comes from PyPI with MeshCore's
  Python library `meshcore` and their dependencies (`bleak`, `prompt_toolkit`, `requests`,
  `pycryptodome`, `pyserial-asyncio-fast`, `pycayennelpp`), unpinned by hash, without
  provenance on PyPI and without tests in their CI. Whatever runs in that environment controls
  the radio, its private key included. So install it on your own responsibility, at a version
  you chose, never into the system's Python or beside the gateway, and remove the environment
  when you are done (`rm -r /root/meshcore-cli`). This is why the gateway does not depend on it
  ([ADR 0005](decisions/0005-runtime-dependencies-from-the-distribution.md)).
* **Give it its commands on its command line.** Started without one, `meshcli` opens its
  interactive mode, which fetches the messages waiting in the radio (`meshcore_cli.py` lines 625-639,
  1141 and 5828 at `v1.6.10`), as do its commands `recv`, `wait_msg`, `sync_msgs` and
  `msgs_subscribe`: a message it takes never reaches the gateway, nor does a command in it. It
  also keeps a log of messages in `~/.config/meshcore/` when that directory exists (line 5796):
  leave it absent.
* **What the gateway sets back.** Its next start reads the radio again: its settings, contacts
  and channels. The managed profile writes back what it manages, with a warning in the log:
  manual adding and the node types added automatically, the telemetry permissions, the position
  in adverts, and the duty cycle in 869.40–869.65 MHz; it adds the contact targets and command
  senders back as favourites. Change those in the configuration, not on the radio. A name changed
  on the radio is kept and reported. The preset, the transmit power and the channels stay as set:
  a new preset changes every time on air the gateway counts; unset, the burst follows it at the
  next connect, and the log of the connect says whether a `[airtime] burst_s` set in the file
  still holds an alert and an advert ([Radio presets](configuration.md#radio-presets));
  a channel a target names must still be there. `probe --config` before the start shows what
  the profile will write.
* **What to leave alone.** Send no adverts with it (`advert`, `floodadv`): they pass none of the
  gateway's checks; *Send advert nearby* does ([ADR 0033](decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)).
  Set no clock ahead (`time`): the gateway sets it from the host and takes a time ahead back only
  by restarting the radio (step 62 of the [hardware checklist](testing.md#hardware-checklist)
  does it on purpose). Export or import no private key, do no factory reset (the radio then
  has a new key, and every companion must add it again), and do not switch it off from its
  command line: it stays off until its reset button or a power cycle wakes it
  ([ADR 0020](decisions/0020-managed-radio-profile-for-the-observer.md)). Set no flood scope
  (`scope`, `set default_scope`): the gateway sets, reads and resets none, so every later flood
  of the radio, the gateway's alerts included, would stay inside that region, until the radio
  restarts (`scope`) or for good (`set default_scope`)
  ([platform notes](platform-notes.md#meshcores-command-line-client-and-python-library)). A new
  preset with `set radio f,bw,sf,cr` also switches the radio's client repeat off; where the radio
  repeats, give `on` as a fifth value (`set radio f,bw,sf,cr,on`, `meshcore_cli.py` lines
  2617-2626 at `v1.6.10`).

## 5 Troubleshooting

| Symptom | Cause and remedy |
| --- | --- |
| `pct start` fails: `Device /dev/serial/by-id/... does not exist` | The radio is unplugged or has a different name (another radio, other firmware): plug it in, or pass the new path with `pct set <id> --dev0 path=<path>,gid=20,mode=0660` and set the same path as `device` in `[radio]` of `/etc/meshcore-home-gateway/config.toml` |
| Installer: `… is already passed through to another container (ID …)` | That container can open the radio: often one made by a setup script that gets every `/dev/ttyACM*` and `/dev/ttyUSB*` by name. If it needs none, take those lines out of its configuration ([Install](#install)) |
| `radio: cannot connect (... No such file or directory)` | Device not passed through: check `pct config <id>` for `dev0` |
| `radio: cannot connect (... the radio's device ... is no longer on the host ...)` | The radio was unplugged, or plugged in again and numbered anew by the host's kernel; the container keeps the number it got at its start. Plug it in, and restart the container on the Proxmox host: `pct reboot <id>` ([device passthrough](#what-the-script-does)) |
| `radio: it restarted into its download mode (...)` | An ESP32 radio was reset while its BOOT button was held, or something on the board held that pin low: it waits for a firmware upload and answers nothing. Press its reset button, or switch it off and on, without holding BOOT; the gateway connects again by itself once it answers |
| `radio: it restarted (reset reason ...)` | An ESP32 radio restarted while the gateway held its port, after a firmware crash or a brown-out, for example at high transmit power. The gateway goes on with it, or connects again when it does not answer; if it repeats, check the power supply and the cable |
| `radio: cannot connect (no answer from the radio)` | Another program or the phone app holds the radio, or wrong firmware: a BLE-only build, or a USB build made without its USB interface (four of the release builds, among them the T-Echo Lite's with display: [platform-notes.md](platform-notes.md#meshcore-companion-firmware)); close the app, check the firmware type |
| State `disconnected` after re-plugging the radio | The device number changed: `pct reboot <id>` |
| State `disconnected`, log shows `connection lost` every few minutes | USB power or cable; check `dmesg` on the host |
| `delivery: failed`, reason `unknown_contact` | The contact is not in the radio's contact table or has a different key; `meshcore-home-gateway probe` shows the table |
| `delivery: failed`, reason `channel_not_configured` | The channel index has no name on the radio |
| `delivery: expired`, reason `airtime_budget` | More messages than the budget allows; see the airtime entity, raise `budget_s_per_hour` only within the rules for your band ([Local rules](configuration.md#local-rules)) |
| `delivery: failed`, reason `exceeds_airtime_burst` | One long message needs more airtime than the burst at the radio's settings (a `burst_s` set too small at a slow preset; the log says so at each connect); shorten messages, raise `burst_s` or remove it, so that the gateway derives it ([Radio presets](configuration.md#radio-presets)) |
| `advert: refused`, reason `airtime_budget`, also with a full budget | The budget keeps one long message for an alert beside the advert, and the two do not fit into the burst together: a `burst_s` set too small at a slow preset, or the derived burst at its cap, `budget_s_per_hour`, at the slowest. At each connect the log says so and names the `burst_s` that holds both (`… set burst_s to N`), and so does `probe`; set it, or remove a smaller one ([Radio presets](configuration.md#radio-presets)). Right after the first start the burst has 10 s: a derived burst grows without adding airtime, which the budget refills at its hourly rate |
| Commands rejected with `too_old` / `from_the_future` | The sender's clock or the gateway host's clock is wrong: the check compares the time the sender's device stamped on the message (the phone app sets a companion's clock) with the host's clock; the clock of the gateway's own radio does not enter it. Set the wrong clock right, or set `max_age_s = 0` |
| Log: `radio clock left ... behind the host's` | The host's time was not written to the radio: it is before this release, more than ten years after it, or more than `set_clock_max_days` (30) ahead of the radio's clock. A time written cannot be taken back without a restart of the radio, so check the host's clock first (`timedatectl`; in a container the Proxmox host's, `chronyc tracking` there). If it is right (the radio lay unused for a long time), raise `set_clock_max_days` or set it to 0 for one start |
| Log: `radio clock is ... ahead of the host's: restarting the radio to set it back` | Expected now and then: the firmware sets its clock back only at a start, to its newest contact time, after the gateway wrote back the contact times the clock stamped ahead (`radio: ... contact times the clock stamped ahead set back`). The gateway connects again a few seconds later and moves the clock forward (`radio clock moved forward`). Over USB the radio is gone for a moment and comes back under the same device. A clock that runs fast is set back at most once a day. After `... times the jump MeshCore's clock makes on nRF52 boards without a clock chip every 48.5 days of uptime` (MeshCore #3565), it is set back at once: nodes that took the radio's adverts in between ignore its adverts until real time passes them |
| Log: `radio clock is ... ahead of the host's and not set back (...)`, or *Radio clock offset* far above 0 | The reason in brackets: `more than an hour` (a wrong time was written to the radio earlier, or the host's clock went back; nodes and repeaters would ignore the radio as long after a restart: let real time catch up; whole jumps of MeshCore's nRF52 clock are set back all the same), `a contact time ahead was not set back` (the radio refused to write back a time its clock stamped ahead; tried again at every heartbeat), `a restart would leave it at its newest contact time, ..., and the next connect would not move it forward` (no contact changed for longer than `set_clock_max_days`, or the host's clock is wrong: a restart would leave the radio that far behind; a contact's advert makes the restart possible, and if the host's clock is right, `set_clock_max_days` raised for one start does too), `once no message is being delivered, at most once a day` (it waits), `without contacts` or `set_clock = false`. The radio keeps working: its adverts and its contacts' last-modified times carry the later time, the gateway's messages the host's. Fix the host's time first. At boot the service waits for a synchronised clock only where `systemd-time-wait-sync` or `chrony-wait` is enabled, outside a container; in a container the clock is the Proxmox host's |
| Commands rejected with `replay` although they are new | The sender's clock went backwards (reset, battery change): its timestamps are older than its last accepted command. Set the clock right; or, with the service stopped, remove the sender's key from `command_timestamps` in `/var/lib/meshcore-home-gateway/state.json` |
| Commands rejected with `sender_ambiguous` | Another key with the sender's first 6 key bytes is on the radio or was seen there in the last 24 hours (`meshcore-home-gateway probe` lists the table): remove the stray contact and switch off automatic adding (configuration.md, `[commands]`); a service restart forgets keys that are no longer in the table |
| Commands rejected with `code_locked` | The sender sent 5 wrong codes within the last hour (`code_invalid`, with the exception in [mqtt-api.md](mqtt-api.md#commands-command); a command without a code does not count); the log says `sent 5 wrong command codes`. Someone may be guessing its codes: if that is likely, remove the sender ([configuration.md](configuration.md#commands)). Otherwise check its secret and the phone's clock, then wait until the first of them is an hour old, or stop the service, remove the sender's key from `command_code_failures` in `/var/lib/meshcore-home-gateway/state.json` and start it again |
| Commands rejected with `code_missing` from a sender without a code secret | The codes file holds the secret of a key that is not in `[commands] senders` (the start's log, `check-config` and `doctor` name it): while it is there, senders without a secret cannot command. Give the sender a secret with `meshcore-home-gateway commands enrol <key>`, which a key corrected by hand needs; or remove the ignored secret with `meshcore-home-gateway commands revoke <key>`, after which every sender without a secret commands without a code (`revoke` names them). Then restart the service ([configuration.md](configuration.md#commands)) |
| Commands rejected with `sender_unverified` | The gateway fetched the command while connecting: it waited in the radio (restart, update, unplugged radio) or arrived during the connection setup. Or the contact table could not be read (see the log). Send it again |
| `MQTT: connection refused: Not authorized (user '…')` | The broker refuses the login. Mosquitto gives this one answer for a wrong password, an unknown user and missing credentials alike, so check each: `meshcore-home-gateway check-config --broker` tries the login once. A standalone Mosquitto reads its `password_file` only when it starts or reloads: after `mosquitto_passwd`, run `systemctl reload mosquitto` (and add further users without `-c`, which replaces the file). `password_file` must be set (with `per_listener_settings true`: after the `listener` line it belongs to). The Home Assistant Mosquitto add-on takes a Home Assistant user by its login name, not the display name (the Supervisor log names the user it refused: `Unauthorized login for '…'`), or a `logins` entry (read when the add-on starts); it remembers a refused login for about 5 minutes, so restart the add-on after a fix. The broker's own log names the client (`meshcore-home-gateway-radio1-` and a random part), not the user |
| `MQTT: connection refused: Unsupported protocol version: the broker does not speak MQTT 5` | `[mqtt] protocol = "5"` and a broker that speaks MQTT 3.1.1 only. Set `protocol = "3.1.1"` (the default) or remove the line, or update the broker; the login has nothing to do with it. `meshcore-home-gateway check-config --broker` names the setting too ([configuration.md](configuration.md#mqtt)) |
| `MQTT: cannot reach …` | No broker answered at that name or address and port: check `mqtt.host` (a host name or IP address, no `mqtt://`) and `mqtt.port`, the network and the firewall |
| `MQTT: … closed the connection without answering` | Something answered but closed the connection before accepting it: TLS expected (port 8883 with `tls = false`), or the broker refuses a feature such as retained messages |
| `MQTT: another client wrote …; restoring the gateway's payload` | Another client wrote one of the gateway's retained topics, and the gateway wrote its own again ([mqtt-api.md](mqtt-api.md#securing-the-broker)). A second gateway with the same `node_id` and `base_topic` (an old container, a test install), a tool that cleared retained messages, or a client whose ACL lets it write below the gateway's topics: only the gateway's user may. Once for `availability` as the broker stops is harmless: the broker sends the gateway its own last will ([platform-notes.md](platform-notes.md#mosquitto)) |
| `MQTT: the broker refused the subscription to …` | The broker's ACL does not let the gateway's user read these topics: requests there do not arrive, and what other clients write on its documents stays. Give the gateway's user `readwrite` below its topics ([mqtt-api.md](mqtt-api.md#securing-the-broker)) |
| ``MQTT: the gateway's `online` on … did not come back within 10 s`` | The same with Mosquitto's `acl_file`, which grants every subscription and leaves out what the user may not read: give the gateway's user `readwrite` below its topics, not only `write` |
| `radio.tcp_unauthenticated: the radio's TCP interface has no authentication` | A radio over TCP needs `tcp_unauthenticated = true` in `[radio]` since 2.0: read what the interface exposes ([configuration.md](configuration.md#radio)), then add the setting, or connect the radio over USB. After an update from 1.x, add it by hand ([Update](#update-reconfigure-remove)) |
| `mqtt.insecure: commands are configured and the broker connection has no credentials` (or `no TLS`) | Since 2.0, commands (`[commands] senders`) need a broker connection with a user name, and TLS to a broker beyond the gateway's host: any client that reaches the broker could publish command events. Add credentials and TLS, or read [Securing the broker](mqtt-api.md#securing-the-broker) and set `insecure = true` in `[mqtt]`. After an update from 1.x, add it by hand ([Update](#update-reconfigure-remove)) |
| `radio: the radio closed the TCP connection and kept running` | Another client connected to the radio's TCP port, and the gateway took the link back (`radio_link_contested` in `state`, *Radio link taken over* in Home Assistant, for an hour). If it was you (the phone app over WiFi, `meshcore-cli`), stop the gateway first next time, or use USB. If not, treat the radio's private key as read: put the radio in a network of its own, give it a new key (a factory reset formats its storage, and at the next start it makes a new key, without its contacts, channels and settings), re-add the gateway on every companion, and set the radio up again. Nothing protects the direct messages recorded before (no forward secrecy) |
| `radio: the radio closed the TCP connection, then restarted` | The same as the line above, and the radio restarted before the gateway took the link back. A restart does not close the link: another client did, and any client can restart the radio, also to hide that it read the key (`radio_link_contested` is on for an hour). If you restarted it yourself after connecting another client, nothing more is wrong; if not, do what the line above says |
| Commands rejected with `broker_unavailable` | The gateway could not reach the broker when the command arrived; check the broker connection (`availability`, the log), then send the command again |
| Commands rejected with `state_unwritable` | `/var/lib/meshcore-home-gateway/state.json` cannot be written (disk full, permissions); fix it, then send the command again |
| *Telemetry status* `paused`, reason `exclusions_unreadable` | `/var/lib/meshcore-home-gateway/telemetry-excluded.json` cannot be parsed (the log names it): fix it or delete it, then restart the service; without the file every companion not excluded again is asked |
| *Telemetry status* `paused`, reason `first_start` | Telemetry runs for the first time on this state directory: it asks nobody for an hour after the radio connects. Exclude the companions that are not the household's meanwhile |
| *Gateway degraded* on, or `degraded` in `systemctl status` | Its attributes (the `health` section of `state`, [mqtt-api.md](mqtt-api.md#state-state)) name the part: `history` `broken` (the journal says why; it is off until the next start: check the disk, `history.sqlite3`), `state_file` `unwritable` (a full or read-only disk: `df -h /var/lib/meshcore-home-gateway`), `exclusions` (as `exclusions_unreadable` above, or `unsaved`: the disk again), `errors_1h` above 0 (a bug: the journal has its traceback, `journalctl -u meshcore-home-gateway -p err`; please report it), `loop_lag_max_s` from 1 s (the host gives the container no CPU or its disk is slow: a backup, swapping; give it more CPU or move the backup), `disk_free_mb` below 100 (free space). It clears an hour after the last error or stall |
| Blank container console; units fail with `243/CREDENTIALS` or `226/NAMESPACE` | Container without nesting: `pct set <id> --features nesting=1` and restart it |
| The dashboard has no chat page for a target or a contact | It was made before the target was added, before the contact got a device that takes texts, or before the service wrote its state with that contact: make it again ([home-assistant.md](home-assistant.md#dashboard)). Besides the contact targets, at most 30 contacts get a page; `meshcore-home-gateway dashboard` says on standard error how many contacts have none and which pages it skipped because a name does not fit a page's address, and *Chats* lists the contacts without a page |
| A chat's message field is empty after a restart | The gateway keeps the drafts in memory only: a stop or restart of the gateway empties every field, as does a draft left unchanged for 15 minutes. Nothing was sent; the thread shows what was. After a restart of the broker or of Home Assistant, the field shows the draft the gateway kept, not what was typed meanwhile ([Writing and sending](home-assistant.md#writing-and-sending)) |
| Home Assistant's controls to add and remove contacts unavailable after a firmware update of the radio; log: `radio: firmware … is not tested with this version of the gateway` | The gateway writes nothing to firmware it is not tested with ([ADR 0020](decisions/0020-managed-radio-profile-for-the-observer.md)): the radio profile is only observed and add and remove requests are refused; forgetting a contact removed before still works, as it writes nothing to the radio. The *Contacts* sensor's attribute `manage_reason` says `untested_firmware`, and so does `meshcore-home-gateway contacts list`. Update the gateway once a version tested with that firmware is out ([testing.md](testing.md#testing-another-firmware-release) says how soon the project aims to test one), or set `manage = "always"` in `[radio.profile]` to write to it anyway, at your own risk |
| Installer: `… is already passed through to another container (ID …)` | Another container of the host has the same radio: take it out there (`pct set <ID> --delete dev0`, or remove its `lxc.mount.entry`), or choose another radio |
| `systemctl status` shows `activating (auto-restart)`, with longer pauses each time | A crash loop: the service fails at every start, and systemd waits longer each time, up to 5 minutes. `journalctl -u meshcore-home-gateway -p err` shows why; after the fix, `systemctl restart meshcore-home-gateway` starts it at once |
