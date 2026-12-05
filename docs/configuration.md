# Configuration

One TOML file, by default `/etc/meshcore-home-gateway/config.toml`, owner `root`, group
`meshcore-home-gateway`, mode 0640 (it contains the broker password, unless `password_file` names
a file of its own). Unknown keys are errors, so a typo never falls back to a default silently. Check a file with `meshcore-home-gateway check-config
--config <file>`; the service exits with code 78 on configuration errors and systemd does not
restart it then.

Public interface: see [compatibility](development.md#compatibility).

A complete example: [`deploy/config.example.toml`](../deploy/config.example.toml).

## `[radio]`

| Key | Default | Meaning |
| --- | --- | --- |
| `transport` | required | `serial` (USB) or `tcp` (WiFi companion firmware) |
| `device` | – | serial device, an absolute path; use the stable `/dev/serial/by-id/...` path. Required for `serial`, an error with `tcp` |
| `host` | – | radio address (host name or IP address, without port). Required for `tcp`, an error with `serial` |
| `port` | `5000` | TCP port; only with `tcp` |
| `tcp_unauthenticated` | `false` | required as `true` with `tcp`, an error with `serial`: says that you know what the TCP interface exposes (below) |
| `set_clock` | `true` | keep the radio clock on the host's: move it forward when it is behind, at connect and every minute, when the host's clock is plausible (`set_clock_max_days`); restart the radio when it is 1 minute to 1 hour ahead, or ahead by whole jumps of MeshCore's clock on nRF52 boards without a clock chip (100,663 s every 48.5 days of uptime), which sets it back to its newest contact time once the contact times the clock stamped ahead are written back (at most once a day, when no message is being delivered, and only when the next connect may move it forward from there by `set_clock_max_days`) |
| `set_clock_max_days` | `30` | the largest step, in days, by which `set_clock` moves a radio clock that was set, 0–3650; a host clock further ahead, before the gateway's release or more than ten years after it is not written (a warning says why). A radio without a clock chip restarts at the newest time it wrote to a contact, so a radio that lay unused needs a larger step once. `0`: no limit |

The serial port always runs at 115200 baud with DTR asserted; 1200 baud is refused because it
would put nRF52 radios into their bootloader.

The TCP interface of the WiFi companion firmware has no authentication: whoever reaches the
radio's port controls the radio. The release firmware also hands out the radio's private key to
any client and takes a new one (`ENABLE_PRIVATE_KEY_EXPORT` and `_IMPORT` in its build flags), and
MeshCore's direct messages have no forward secrecy: with the key, every direct message of the
radio can be decrypted, also those recorded from the air before; the household's commands, the
alerts and the companions' positions are direct messages. Prefer USB. For TCP, put the radio in a
network that only the gateway's host reaches (a VLAN of its own, or a second SSID with client
isolation), never the household's WiFi, and if you build the firmware yourself, leave the two
flags out, as their own comment in `platformio.ini` suggests. The gateway tells when another
client took the link while it was connected, as a best effort: a client that connects while the
gateway is stopped leaves no trace (`radio_link_contested` in [`state`](mqtt-api.md#state-state);
[deployment.md](deployment.md#5-troubleshooting) says what to do then).

## `[radio.profile]`

The gateway keeps its radio set as an *observer*
([ADR 0020](decisions/0020-managed-radio-profile-for-the-observer.md)): it adds contacts only on
request (manual adding, no contact type added automatically), denies telemetry to everyone, puts
no position into its adverts, and in the EU band 869.40–869.65 MHz limits itself to the 10 % duty
cycle (airtime factor 9). At every connect, before it reads the contact table, it compares the
radio with this profile and writes only what differs, one command per setting; the radio rewrites
its preferences file for each. Nothing else is ever written: frequency, bandwidth, spreading
factor, coding rate, transmit power and the radio's keys stay as they are. The 10 % is a default
that `duty_cycle_percent` can change (10–100); the gateway sets no legal limit
([Local rules](#local-rules)).

| Key | Default | Meaning |
| --- | --- | --- |
| `manage` | `auto` | `auto` writes on tested firmware only (companion 1.18) and only reports on other firmware; `observe` never writes; `always` writes on any firmware. Where it writes, the gateway also sends one advert of its own after the radio's name changed ([after a new name](mqtt-api.md#after-a-new-name-after-a-new-key)) |
| `name` | as found | the radio's name in the mesh, 1–31 bytes of UTF-8. Written when this setting changes; a name changed on the radio later (the phone app) is kept and reported. Either way, where the profile writes to the radio (`manage`), one advert then takes the new name to the companions in range that have this home as a contact |
| `duty_cycle_percent` | 10 in 869.40–869.65 MHz, else as found | the radio's own transmit limit, 10–100 (the firmware cannot limit below 10 %; the gateway's own budget is `[airtime]`); the default follows the band, the value set here wins ([Local rules](#local-rules)) |
| `protect_contacts` | `true` | keep the contact targets and command senders on the radio as favourites; a missing one is added, named after its alias (a command sender without one `sender-` and its first four key digits) until its next advert names it |

At the first connect of a radio its differences are written: a new or replaced radio, the first
run with the profile, or a radio after a factory reset, which gives it a new key, so the gateway
takes it for a new radio and says so (the finding `radio_key_changed`). Later, a setting changed
on the radio (the phone app) is set back with a warning in the log, except the name, which is kept
and reported; a changed configuration is written. A value that does not read back as written is
reported (`not_taken`); after three connects in a row that sent it, it is no longer written to
that firmware version
(`not_converging`) until the configuration asks for another value, the radio has it, or the
firmware changes; a setting the firmware does not know is skipped on that firmware
(`unsupported`), and so is one whose command is compiled out of the firmware the radio runs
(`disabled`). What the radio has, what the profile wants and what
happened is in the `settings` document ([mqtt-api.md](mqtt-api.md#radio-profile-settings-and-setting))
and in Home Assistant (*Radio profile*).

`meshcore-home-gateway probe --config /etc/meshcore-home-gateway/config.toml` shows what the
service will do at its next connect: it reads the service's state (`--state-dir`, by default
`$STATE_DIRECTORY` or `/var/lib/meshcore-home-gateway`) without changing it and runs the service's
own comparison; each difference is set, kept (the name, changed on the radio), given up,
unsupported or only reported, and each contact target or command sender that is missing or no
favourite is added or made a favourite (or only reported). Stop the service first: the radio
takes one client. Without `--config` it compares with the plain observer profile, without
contacts. When it cannot read the state file (run it as root), it says so and assumes a first
connect.

## `[mqtt]`

| Key | Default | Meaning |
| --- | --- | --- |
| `host` | required | broker address: a host name or IP address, without `mqtt://` and port |
| `port` | `1883` | broker port (8883 is usual with TLS) |
| `username`, `password` | – | broker credentials; `password` needs `username` |
| `password_file` | – | instead of `password`: the absolute path of a file that holds it (one line break at its end is not part of it), so that the configuration, `config answers`, a backup or a screenshot of it carry no secret. The service and the command line read it at start (mode 0640 `root:meshcore-home-gateway`, as the configuration); one that cannot be read, or is empty, is a configuration error. The installer writes `/etc/meshcore-home-gateway/mqtt-password` ([deployment.md](deployment.md#4-operations)) |
| `tls` | `false` | TLS with certificate and host name verification |
| `ca_file` | system store | CA certificate file for TLS, an absolute path; only with `tls = true` |
| `cert_file`, `key_file` | – | client certificate and key for TLS authentication, absolute paths; only with `tls = true`. `key_file` needs `cert_file` and can be left out when the certificate file holds the key |
| `client_id` | `meshcore-home-gateway-<node_id>-<8 random hex digits>` | MQTT client identifier. The default changes at every start: a broker drops a client when another connects with its id, and a fixed one is easy to read off the topics. A broker ACL that names clients can use the prefix `meshcore-home-gateway-` |
| `keepalive_s` | `60` | keep-alive interval, 10–3600 |
| `base_topic` | `meshcore` | first topic levels; segments of `A-Z a-z 0-9 - _` separated by `/` |
| `node_id` | required | this gateway's name in topics and in Home Assistant; 1–32 of `a-z 0-9 - _`, starting with a letter or digit, not ending with `-` or `_`, no two of them in a row (Home Assistant would merge those). Only the entity IDs have `_` for `-` ([home-assistant.md](home-assistant.md#entities)) |
| `insecure` | `false` | accept a broker connection without a user name, or without TLS to a broker that is not on this host or the link (loopback, link-local address). Commands (`[commands] senders`) need it then: any client that reaches the broker could publish command events. It also silences the warnings about it at start and in `check-config` ([mqtt-api.md](mqtt-api.md#securing-the-broker)) |
| `protocol` | `"3.1.1"` | the MQTT version of the gateway's connection: `"3.1.1"` or `"5"`. With 5 its messages say who published them and when, its events expire, and the delivery events of a send request carry its correlation data ([mqtt-api.md](mqtt-api.md#mqtt-5)); a broker that does not speak 5 refuses the connection, and the log says `Unsupported protocol version: the broker does not speak MQTT 5`. Clients of either version share a broker |

A TLS file that cannot be loaded (missing, unreadable, not a certificate or key) is a
configuration error: `check-config` and `config render` load the files, and the service exits with
code 78. The paths must be absolute, like `radio.device`: the service runs in `/`, not in the
directory where `check-config` is started.

## `[homeassistant]`

| Key | Default | Meaning |
| --- | --- | --- |
| `discovery` | `true` | publish the discovery document and follow Home Assistant's birth message |
| `prefix` | `homeassistant` | discovery prefix (as set in Home Assistant's MQTT options); one topic level of `A-Z a-z 0-9 - _` |
| `device_name` | `MeshCore radio` | name of the device in Home Assistant (the default is translated, see `language`) |
| `status_topic` | `homeassistant/status` | topic of Home Assistant's birth message (MQTT options, *birth message*); it does not follow `prefix`. Segments of `A-Z a-z 0-9 - _` separated by `/` |
| `contact_devices` | `50` | contacts that get a device of their own, 0–1000; `0` removes them ([home-assistant.md](home-assistant.md#contacts)) |
| `language` | `en` | language of the names the gateway sends to Home Assistant (entities, devices, models), also of the dashboard (`meshcore-home-gateway dashboard`): `en` or `de` ([more by contribution](translations.md#adding-a-language)); any other value is an error that lists the choices. A change renames the display names at the next start; entity IDs, automations and names you changed stay. The default `device_name` (`MeshCore radio`) is shown in this language; a name you set is kept (write another name to keep it English) |
| `controls` | `true` | with `false`, Home Assistant shows the controls that change the radio or the telemetry unavailable, so no user of it can operate them: *Add heard node*, *Add contact (key or link)*, *Show hidden contacts*, *Send advert nearby*, *Enrolling*, *Enrolling: 30 minutes more*, and each contact's *Remove from radio*, *Remove and delete* and *Telemetry*. The requests on MQTT and the command line keep working ([shared households](home-assistant.md#shared-households)) |
| `radio_controls` | `true` | with `true`, anyone who can use this Home Assistant instance can make the radio send its advert to the radios in direct range: once with *Send advert nearby*, at most once every 10 minutes ([advert nearby](home-assistant.md#advert-nearby)), and every 10 minutes while they keep the switch *Enrolling* on, at most 12 times a day ([Enrolling](home-assistant.md#enrolling)). With `false`, Home Assistant shows *Send advert nearby*, *Enrolling* and *Enrolling: 30 minutes more* unavailable, so no user of it can use them, and the dashboard hides the advert's row; `controls = false` does the same. `advert/send` on MQTT, `meshcore-home-gateway advert` and `meshcore-home-gateway enrolling` keep working. The one advert the gateway sends by itself after the radio's name changed follows `[radio.profile] manage` instead |
| `hidden_targets` | `[]` | aliases of targets without a notify entity in Home Assistant, such as an alarm channel only automations should use; `send/<alias>` keeps working. Each must be a target |
| `contact_entity_prefix` | `mesh` | how the entity IDs of the contacts' devices begin (`device_tracker.mesh_alice`); a second gateway takes another, such as `mesh_2`. Lower-case letters and digits, words joined by single underscores, at most 20 characters. A change applies to new entities; Home Assistant keeps the IDs of those it has ([second gateway](home-assistant.md#a-second-gateway)) |

## `[targets.<alias>]`

Named destinations; publish to `send/<alias>`. Channels can be reached only through a target;
companions in the radio's contact table also through `contacts/<key>/send`
([mqtt-api.md](mqtt-api.md#sending-sendalias)). The alias is 1–32 of
`a-z 0-9 - _`, starting with a letter or digit. Two aliases that differ only in `-` and `_`, such
as `a-b` and `a_b`, are both valid, but Home Assistant makes the same entity IDs of them and
numbers the later ones (`_2`), so nothing tells which is which: the gateway warns at the start and
in `check-config`, the dashboard gives their chat pages no message field and says why, and
`meshcore-home-gateway dashboard` names the pair. Rename all but one. Set exactly one of:

| Key | Meaning |
| --- | --- |
| `channel` | channel index on the radio (0–255). The channel must be configured on the radio; `meshcore-home-gateway probe` lists them |
| `contact` | the contact's full public key, 64 hex digits. The radio addresses contacts by the first 6 bytes; the gateway refuses to send if those match another contact too |

Optionally also:

| Key | Default | Meaning |
| --- | --- | --- |
| `prefix` | none | text put in front of every message to this target, spaces included, such as `"Shed: "`: printable characters, at most 32 bytes |
| `suffix` | none | text put after every message to this target, such as `" #home"`; the same rules |

The prefix and suffix count toward the radio's limit and stay whole when a text is cut
(`truncate`); `ascii_only` transliterates them with the text. A request whose text is empty stays
rejected (`empty`). The delivery events and the history carry the text as sent, and duplicates
are judged on it. A message to `contacts/<key>/send` gets neither: that recipient is no target.
With [`confirm_nonce`](#messages), only the final delivery event and the history carry the random
suffix of a direct message too, and duplicates are judged on the text without it.

## `[messages]`

| Key | Default | Meaning |
| --- | --- | --- |
| `ascii_only` | `false` | transliterate to ASCII (ä → ae, typographic quotes, accents); for handhelds without Unicode fonts |
| `truncate` | `true` | cut texts above the radio limit between whole characters (flags and emoji sequences included) and mark them with `...`; `false` rejects them |
| `dedup_window_s` | `300` | the same text to the same target is sent once per window, 0–86400; `0` disables. A message that ended `failed` or `expired` does not count |
| `queue_size` | `20` | waiting messages, 1–1000; more are rejected. A stop keeps the waiting messages in `state.json` for the next start, which queues them again with their `id` ([ADR 0028](decisions/0028-outgoing-queue-kept-across-restarts.md)) |
| `queue_ttl_s` | `600` | time to live of a message, 1–86400: no attempt starts after it. Never sent within it, it expires; sent but not acknowledged, it fails when the acknowledgement wait of its last attempt ends (up to 60 s after the time to live) |
| `max_attempts` | `3` | sends of a direct message until acknowledged, 1–4 (the radio's attempt counter) |
| `flood_after` | `2` | unacknowledged attempts after which the stored path is reset, so the next attempt floods; 1 to `max_attempts` (equal to it: never floods) |
| `ignore_channels` | `[]` | channel indices (0–255) whose messages are not published (busy public channels); they do not hold telemetry back |
| `publish_channels` | `targets` | `targets`: only the messages of channels that are a [target](#targetsalias) are published and kept in the history, the others are dropped like those of `ignore_channels` (the *Public* channel's key is in the firmware: there, most messages are strangers'); at every start the gateway deletes from the history, for good, the messages received on the other channels that an earlier version or `all` kept, and those of the ignored ones; its own messages stay, and a mistyped `channel_index` of a target deletes the received messages of the channel it was meant to name ([privacy](privacy.md#other-people)); `all`: every channel's, and the start deletes nothing. The update review recommends `targets` to a file with `all` and says how many messages the next start would delete; for a copy of them, answer *Decide later*, run `meshcore-home-gateway history export --table messages > messages.jsonl` in the container, then take it with the installer's `--review CTID` |
| `clean_received` | `true` | make received texts canonical before they are published and kept in the history, as outgoing ones always are, and so the name a channel message claims; also the names of contacts and heard nodes, on one line, wherever the gateway publishes or keeps them (documents, events, the history, Home Assistant's device names and labels, Homie); the radio's table keeps them as they came. Canonical ([text from the mesh](development.md#text-from-the-mesh-and-the-bus)): without control, escape and direction characters (escape sequences, the right-to-left override), without Unicode tags outside the three subdivision flags, with at most 30 marks on a letter and a character that draws as nothing (a zero-width space, a joiner) only alone between two visible ones; emoji and every script stay. The `history` document also shows the messages received before canonical; the history's rows stay as they came. Off, texts and names are data and stay as they came ([mqtt-api.md](mqtt-api.md#received-messages-received)). An update asks about it where the file sets `false`, and one from a version with another default also where the file leaves it unset ([changed defaults](#recommended-values-and-changed-defaults), [ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)). With `heard_nodes = "full"`, the default, strangers' names reach Home Assistant, and off, a right-to-left override in a contact's name can make its device name read as another contact's ([names and texts from the mesh](home-assistant.md#names-and-texts-from-the-mesh)) |
| `confirm_nonce` | `false` | end every direct message with a random suffix, ` #` and 8 hex digits, the same on each attempt, which the recipient sees: the acknowledgement is a hash of the text, so then only a radio that received the message can send it, not one that guesses a fixed text such as an alarm's ([mqtt-api.md](mqtt-api.md#what-confirmed-proves)). A direct text is then limited to 150 bytes. The suffix is the only secret of the acknowledgement, so the gateway publishes it only once the delivery ended: in the final delivery event and the history, which carry the text as sent; `queued`, `sent` and `pending` show the text without it. Each entry of the history says whether its message got the suffix (`nonce`, [mqtt-api.md](mqtt-api.md#history-history)): the dashboard cuts it there and nowhere else, so switching the setting leaves the messages sent before as they were sent (a message kept from a version before 2.2, which does not say, goes by the setting of now). Duplicates are judged without the suffix |
| `alert_targets` | `[]` | [targets](#targetsalias) whose messages leave before the others: an alert overtakes the waiting messages, also one taken out of the queue that waits for the radio or for airtime before its first attempt, and goes between two attempts of one in flight, which continues after it. A request chooses by its target, so a second target for the same recipient gives a client both ([design §6.2](design.md#62-outbound-path)) |

## `[airtime]`

| Key | Default | Meaning |
| --- | --- | --- |
| `budget_s_per_hour` | `36` | seconds of transmission per hour for the gateway's messages (1 % of the hour), 0.001–3600; telemetry has its own lanes (`[telemetry]`) |
| `burst_s` | derived | seconds that may be spent at once, 5–3600. Unset, the default, the gateway derives it at each connect from the radio's settings: an advert with a 31-byte name and a long flooded message beside it, rounded up, at least 10 and at most `budget_s_per_hour` (10 if that is less): 10 at EU/UK Narrow and every faster preset, more at slower ones ([Radio presets](#radio-presets)). Before the radio connects, a start takes the burst of the last run, else 10. Set, it stays exact. An update asks about it where the file sets it, and one from a version with another default also where the file leaves it unset and the derived burst differs from that default ([changed defaults](#recommended-values-and-changed-defaults), [ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md#the-derived-burst-181)). `state` publishes the burst in effect and whether it was set or derived ([mqtt-api.md](mqtt-api.md#state-state)) |

The airtime the gateway counts over any interval *T* stays below
`burst_s + budget_s_per_hour × T / 3600`. The count is exact for direct sends and for flooded
sends to recipients up to 4 path bytes away; a flooded attempt to a more distant recipient takes
up to about 1 s more at EU/UK Narrow ([protocol.md §6](protocol.md#6-on-air-sizes)). The budget's
level is kept in `state.json` across restarts, with the burst in effect and the radio's
modulation: a start takes it back, refilled for the time
stopped, but at least what a long direct message needs at the radio's settings, so that the first
alert after a restart goes out at once; a restart adds at most that much, not a burst. A burst
derived again at a connect keeps the level, at most the new burst: a reconnect adds nothing.
The radio's own traffic (acknowledgements it sends, adverts) is not counted; in the EU band
869.40–869.65 MHz the device limit is 10 % of every hour, and other bands have other rules
([Local rules](#local-rules)). The radio has its own limiter, the *airtime factor*, which the
firmware sets to 50 % and the managed profile to 10 % in that band (`[radio.profile]`,
protocol.md section 7).

## Radio presets

How long a packet takes on air depends on the radio's preset: its bandwidth, spreading factor
(SF) and coding rate (CR). Two rules of the gateway depend on it:

* A message that needs more airtime than `[airtime] burst_s` fails at once
  (`exceeds_airtime_burst`): the budget could never pay it.
* An advert sent on request goes only while the budget still holds one long message beside it,
  so that an alert after the advert goes out at once
  ([ADR 0033](decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)). Where the
  advert and a long message do not fit into `burst_s` together, no advert can go
  (`advert` refused with `airtime_budget`, also with a full budget).

Unset, `burst_s` holds both: the gateway derives it from the radio's settings at each connect
([`[airtime]`](#airtime)), and only its cap, `budget_s_per_hour`, can leave it short. At each
connect the gateway computes both at the radio's settings, with the radio's name as it is, and
warns in its log when the burst is too small: "a long direct message takes … s", and "an advert
nearby and a long direct message take … s …; set burst_s to N", N the burst that holds both,
rounded up. `meshcore-home-gateway probe` prints the same on its line `burst`, against the
`burst_s` of the file `--config` names, or the burst the gateway derives without one.
`check-config` does not read the radio and cannot say it.

The table gives the times for some presets: a long message is 160 bytes, flooded, with the path
packet the radio sends back after its acknowledgement; the advert carries a name of 31 bytes,
the longest (a shorter name takes a little less). The last column gives the burst the gateway
derives at the default budget of 36 s an hour; a smaller burst set in the file lets no advert
through, and one smaller than a long message no long message either. `tests/test_docs.py`
computes every number with the gateway's own functions (`core/airtime.py`), so the table follows
the code.

| Preset | A long message | The advert | Both | Derived `burst_s` |
| --- | --- | --- | --- | --- |
| 62.5 kHz, SF 7, CR 4/5 | 0.82 s | 0.49 s | 1.31 s | 10 s |
| 62.5 kHz, SF 7, CR 4/8 | 1.20 s | 0.73 s | 1.93 s | 10 s |
| 62.5 kHz, SF 8, CR 4/8 (EU/UK Narrow) | 2.13 s | 1.30 s | 3.43 s | 10 s |
| 250 kHz, SF 11, CR 4/5 | 2.06 s | 1.26 s | 3.32 s | 10 s |
| 62.5 kHz, SF 9, CR 4/8 | 3.61 s | 2.20 s | 5.81 s | 10 s |
| 62.5 kHz, SF 10, CR 4/5 | 5.35 s | 3.25 s | 8.60 s | 10 s |
| 62.5 kHz, SF 10, CR 4/6 | 6.23 s | 3.81 s | 10.04 s | 11 s |
| 62.5 kHz, SF 10, CR 4/8 | 8.00 s | 4.92 s | 12.92 s | 13 s |
| 125 kHz, SF 11, CR 4/8 | 7.22 s | 4.40 s | 11.61 s | 12 s |
| 125 kHz, SF 12, CR 4/5 | 9.06 s | 5.35 s | 14.41 s | 15 s |
| 125 kHz, SF 12, CR 4/8 | 13.39 s | 8.00 s | 21.39 s | 22 s |
| 62.5 kHz, SF 11, CR 4/5 | 9.72 s | 5.84 s | 15.56 s | 16 s |
| 62.5 kHz, SF 11, CR 4/8 | 14.43 s | 8.79 s | 23.22 s | 24 s |
| 62.5 kHz, SF 12, CR 4/5 | 18.12 s | 10.70 s | 28.82 s | 29 s |
| 62.5 kHz, SF 12, CR 4/8 | 26.77 s | 16.01 s | 42.78 s | 36 s, the cap: no advert; `burst_s = 43` |

`burst_s` shapes only the short peaks of what the gateway asks the radio to send: over any time
*T* it sends at most `burst_s + budget_s_per_hour × T / 3600` ([`[airtime]`](#airtime)). A
larger burst lets a slow preset send an alert of 160 bytes and an advert at all; it does not
raise the hourly budget. The radio's own limiter, the airtime factor that the managed profile
sets to 10 % in the band 869.40–869.65 MHz, stays the bound of what the radio sends
([`[radio.profile]`](#radioprofile)).

## Local rules

The gateway restricts no radio setting by region or law: neither the preset, the frequency and
the transmit power, nor the share of each hour the radio may send. It is an international
project. The rules differ by country and band, and a limit such as 500 mW e.r.p. counts the
antenna's gain, which the gateway cannot know ([design §4.3](design.md#43-constraints)).
Whoever runs the gateway follows the rules for their band (#174, #175).

* **A default that comes from a band is a recommendation, not a limit.** In 869.40–869.65 MHz,
  whose 10 % duty cycle comes from ERC Recommendation 70-03
  ([design §4.3](design.md#43-constraints)), the managed profile sets the radio's own limit to
  10 %, unless `duty_cycle_percent` says otherwise ([`[radio.profile]`](#radioprofile)); in other
  bands it keeps what it finds. `[airtime] budget_s_per_hour` is the gateway's own pace, 1 % of
  the hour by default, not a legal figure ([`[airtime]`](#airtime)).
* **The gateway never writes the preset, the frequency or the transmit power**
  ([ADR 0020](decisions/0020-managed-radio-profile-for-the-observer.md)). They are set with
  MeshCore's own tools ([deployment.md](deployment.md#changing-the-radios-settings)). The power
  the radio reports is its radio chip's setting: a board with an amplifier sends more at the same
  number ([Boards](deployment.md#boards)).

## `[commands]`

| Key | Default | Meaning |
| --- | --- | --- |
| `senders` | `[]` | full public keys (64 hex digits) allowed to send commands |
| `words` | `[]` | command words, case-insensitive single words; the first word of a direct message |
| `max_age_s` | `900` | accept only commands whose sender timestamp is within this many seconds of the gateway clock, 0–86400; `0` disables the check, except that timestamps more than a day ahead are always refused (one of them would make every later command of that sender a replay); it also bounds when a replayed copy of a rejected command can still pass ([design §7.4](design.md#74-residual-risks)) |
| `codes_file` | none | absolute path of the senders' code secrets, which `meshcore-home-gateway commands enrol` writes (below); a file that cannot be read, also a missing one, is a configuration error. The secret of a key that is not in `senders` is ignored, with a warning; while one is, senders without a secret cannot command (below) |
| `reply` | `none` | answer the sender by direct message: `accepted`: `ok: <word>` when the command was published; `all`: also `rejected: <reason>` when the checks identified the sender but refused the command (`replay`, `too_old`, `from_the_future`, `code_missing`, `code_invalid`, `code_reused`, `code_locked`, `state_unwritable`, `broker_unavailable`); `none`: no answer (below) |

Commands also need a sender timestamp newer than that sender's last accepted command; the gateway
keeps these timestamps in `/var/lib/meshcore-home-gateway/state.json`.

What a household member needs to know to send a command, with examples, the answers and the
refusals: [home-assistant.md](home-assistant.md#commands-from-a-companion).

**A command word at the start of a chat.** The gateway takes every direct message whose first
word is a configured word as a command, also one meant as chat; a command needs no mark of its
own, and a slash before the word makes it another word (`/arm` is no command). From an allowed
sender, "Arm wrestling tonight?" is the command `arm` with `args` `wrestling tonight?`, and the
automations of `arm` run. The word must stand alone: `arm,` or `armchair` is no command. From a
sender with a code secret such a message ends in no code: it is refused as `code_missing` and
listed among the refused commands. It makes no guess at the code, so it counts toward no lock
and draws no warning of guessing, however often it comes (below). From a contact that is no
sender it is refused as `sender_not_allowed` and listed among the refused commands. The message
is published and kept as a chat message in each case ([mqtt-api.md](mqtt-api.md#commands-command)).
To keep chat from commanding:

* choose words nobody starts a sentence with, such as `gate-open` instead of `open`; a word may
  hold any character but a space or a line break;
* let each automation check `args` against the few values it expects (`args` empty, or `now`),
  as the strings they are, and do nothing for any other;
* give the senders code secrets: a chat message then commands nothing.

**Answers.** With `reply`, the sender learns on its phone whether the command reached the
automations, without an automation of its own. The answer goes to the sender's full key as any
message does: through the queue and the airtime budget, with `delivery` events (the `target` is
the key) and a history entry; the same command sent again later is answered again. An answer
says only that the command was published, not what the automation did; an automation that has
more to say sends it to `contacts/<key>/send`. A sender that the checks did not identify
(`sender_unknown`, `sender_ambiguous`, `sender_not_allowed`, `sender_unverified`) gets no answer:
it would tell a stranger which words exist and that its key is not allowed. Each answer costs
airtime; a replayed copy of an old command is answered with `rejected: replay` at most as often
as the rate limit of received messages lets it through ([mqtt-api.md](mqtt-api.md#received-messages-received)).

**Codes.** A sender with a code secret ends each command with the 6-digit code of an
authenticator app (TOTP, RFC 6238: SHA-1, 30 s), as in `arm now 492039`; the code is not part of
`args`. The gateway accepts the code of the current 30 seconds of its clock and of those before
and after, each code once (`code_missing`, `code_invalid`, `code_reused` otherwise,
[mqtt-api.md](mqtt-api.md#commands-command)). A code shows that the sender's authenticator app
made it in that time window, whatever reached the gateway: a node that shares an allowed sender's
key prefix, or a host that poses as a radio over TCP, cannot command without a current code. A
code does not bind the text: whoever reads a command before the gateway does, such as that host,
can send another text with its code, once, within about 90 seconds
([design §7.4](design.md#74-residual-risks)). Senders without a secret keep the rules above,
except while a secret is ignored (below).
After 5 wrong codes of a sender within an hour, the gateway refuses that sender's commands
without a look at the code (`code_locked`) until the first of them is an hour old, and its log
warns: someone may be guessing the codes. A restart does not end it. So a guess wins with at
most 3 in a million, and 5 guesses an hour are all there are
([design §7.4](design.md#74-residual-risks)). A command whose last word is no 6-digit code
(`code_missing`) is no wrong code: it makes no guess, as chat that starts with a command word
and ends in no 6-digit number makes none (#176); chat that ends in one is checked as a code. A
command that waited in the radio (a restart, an update, a re-plug) or in the mesh carries the
code of the time it was sent: it is refused as `code_invalid` when it comes too late, but it
does not count as a wrong code. To give one a secret (or a new one,
which ends the old):

```sh
# once: codes_file = "/etc/meshcore-home-gateway/command-codes" under [commands]
meshcore-home-gateway commands enrol <full key>   # prints an otpauth:// line
systemctl restart meshcore-home-gateway
```

The sender adds the line to an authenticator app: as text, as a QR code
(`qrencode -t ansiutf8 '<line>'` shows one in the terminal), or by typing in the secret that
`enrol` also prints. The file holds `<key> = "<base32 secret>"` lines; `enrol` writes it with
mode 0640 and the configuration's group, and keeps the mode and group of a file that exists. A
systemd credential of its name is read instead, as for the broker password
([deployment.md](deployment.md#4-operations)). The phone's clock and the host's must agree within
30 seconds; phones set theirs from the network. The code travels in the message's text: the
`received` event and the history show it, which is harmless once the code is used.

**A lost phone.** Remove its key from `senders`, remove its secret from the file, and restart
the service:

```sh
meshcore-home-gateway commands revoke <full key>
systemctl restart meshcore-home-gateway
```

`revoke` takes only a key that is no longer in `senders`: a sender without its secret would
command without a code. To keep the sender with a new phone, run `enrol` again instead; the new
secret ends the old one.

**An ignored secret.** The gateway ignores the secret of a key that is not a sender, and its
start, `check-config`, `doctor` and the installer's self-test warn about it. Such a secret may
be a sender's under its key before a correction by hand: the corrected key has none. So while a
secret is ignored, the commands of every sender without a secret are refused as `code_missing`,
and the warnings name each such sender. Senders with a secret command with their codes, and the
rest of the gateway keeps running. `enrol` gives the sender a secret; `revoke` removes the
ignored one, and once none is ignored, every sender without a secret commands without a code
again: `revoke` then names them. So enrol a key corrected by hand before its old secret is
revoked, or instead. The gateway reads the file only at its start: restart it after either.
These refusals do not count as wrong codes.

Commands that the gateway fetches while it connects are rejected: those that waited in the radio
while the gateway was not running (restart, update, unplugged radio), and those that arrive during
the few seconds of the connection setup. The sender sends them again
([ADR 0009](decisions/0009-inbound-commands-from-allowlisted-contacts.md)).

The managed profile (`[radio.profile]`) makes the radio add contacts manually, with every contact
type switched off in the auto-add settings. In manual mode the radio still adds the types enabled
there, and a contact of any type can send direct messages. A node that the radio adds with the
6-byte key prefix of an allowed sender blocks that sender's commands until 24 hours after it was
last seen; a node that only advertises is not added and does not count. When the profile only
observes, the gateway logs a warning at connect if the radio adds contacts on its own, and
`meshcore-home-gateway probe` shows the settings. Connect a radio that takes commands by USB: over
TCP it drops push frames while its send queue is full (the gateway warns about that too), and a
host that takes the radio's network address can pose as the radio and forge commands
([design §7.2](design.md#72-threats-and-mitigations)).

## `[history]`

The gateway keeps a history in `/var/lib/meshcore-home-gateway/history.sqlite3`: messages in and
out, positions of contacts (from their adverts and their telemetry, one row per change), the
readings of the companions' telemetry answers (one row per value: the contact, the gateway's time
of the answer, the reading's key such as `battery_v` or `ch2_temperature_c`, and the value), and
when each node was last heard
([ADR 0016](decisions/0016-history-in-a-local-sqlite-database.md)). It fills the `history`
document after a restart and gives each companion its newest readings back. Home Assistant draws
traces from its own recorder ([home-assistant.md](home-assistant.md#traces-on-the-map)); the
history keeps positions for later front ends. Positions and readings are kept only for contacts,
never for nodes the gateway merely heard. When each node was last heard is kept for the contacts
and for the heard nodes the gateway lists (the last 50 of the last 7 days,
[mqtt-api.md](mqtt-api.md#nodes-heard-nodes)), so they come back after a restart; the hourly
purge removes the rows of all other nodes, and every row after 7 days. This is not a setting: the
rows serve only the restart.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | keep the history; with `false` nothing is recorded, and a forget still deletes a contact's rows from a file an earlier run left (delete the file by hand to remove the rest) |
| `messages_days` | `30` | days messages are kept, 1–3650; at most 10 000 messages |
| `positions_days` | `30` | days positions are kept, 1–3650; beyond 100 000 positions the oldest go first, except each contact's newest, which only its age removes |
| `readings_days` | `30` | days readings are kept, 1–3650; beyond 200 000 readings the oldest go first, except each contact's newest answer, which only its age removes |

The file holds message texts, positions and readings of the household's people: it is readable
only by the service user. To delete one companion's readings and its positions from telemetry,
exclude it with `--forget` ([`[telemetry]`](#telemetry)); its advert positions and when it was last
heard stay. If the file cannot be opened or written, the gateway logs it and runs without a
history; a file that is not a database is moved aside to `history.sqlite3.corrupt`.

## `[contacts]`

| Key | Default | Meaning |
| --- | --- | --- |
| `manage` | `true` | add and remove contacts on request: from Home Assistant ([home-assistant.md](home-assistant.md#adding-and-removing-contacts)), the command line (`meshcore-home-gateway contacts`) and MQTT ([mqtt-api.md](mqtt-api.md#managing-contacts-add_contact-and-contactskeyremove)). A contact grants no rights; contact targets and command senders are never removed. With `false` the controls in Home Assistant are `unavailable` |
| `heard_nodes` | `"full"` | what the gateway publishes and keeps of the nodes it heard but did not add, other people's radios ([privacy.md](privacy.md)): `"full"` key, type, the name its owner chose, when each was first and last heard, how, and its hops, SNR and RSSI, also how many of its adverts were heard on the last 7 days and whether its newest carries a position, never a position (the default, [ADR 0032](decisions/0032-heard-nodes-kept-with-name-signal-and-time-by-default.md); 2.0 and 2.1 had `"keys"`); `"keys"` key and type only, also in the labels of *Add heard node*, and the history keeps besides them when each was first and last heard, how, and the time its last advert carried, never its name or signal; after a restart a heard node then has no name until its next advert, so until then a node named like a contact or the gateway is not flagged (`name_taken`), and an add from *Add heard node* writes the first 12 digits of its key as the contact's name; `"off"` nothing: no `nodes` entries, no `node` events, no history rows, nothing to add from the select, only the keys of look-alikes of contacts and protected keys, and of heard nodes whose name a contact, the gateway or another heard node has (`name_taken`) ([mqtt-api.md](mqtt-api.md#nodes-heard-nodes)). Rows of an earlier setting lose name and signal at the start with `"keys"`, and go with the next hourly purge with `"off"` |

Who may send the requests is the broker's ACL to decide ([mqtt-api.md](mqtt-api.md#securing-the-broker)).
Contacts are written only on tested firmware, like the managed profile; `radio.profile.manage =
"always"` allows any. `check-config` and the service warn when two contact targets or command
senders share their first 6 bytes: the radio names a sender by them only (ADR 0009). The managed
profile, when it writes, adds the lower key unless the other is on the radio, and never both;
with `protect_contacts = false` or `manage = "observe"` the gateway adds neither, and refuses
requests to add either. If both are on the radio, remove one.

## `[telemetry]`

The gateway asks the radio's companions for their telemetry: battery, readings and, with a GPS,
their position ([ADR 0018](decisions/0018-telemetry-pulled-from-the-households-companions.md)).
A companion answers only contacts it allows: set the household's companions up
([companions.md](companions.md)), and exclude every other one.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | ask the companions (chat contacts) of the radio's table that `ask` names, one at a time, after the messages; battery, readings and positions go to `contacts/<key>` and the contact's device in Home Assistant |
| `ask` | `"household"` | whom: `"household"` only the companions the household included (the switch *Telemetry*, `contacts telemetry KEY on`, `on` on `contacts/<key>/telemetry`) and the contact targets and command senders, unless excluded; `"all"` every companion not excluded |
| `ask_types` | `["chat"]` | which contacts are asked, by type: `"chat"` the companions, `"sensor"` also the sensors (MeshCore's sensor firmware), as companions are: excluded, included, `ask`, switch and state alike. A sensor answers only a radio in its access list ([companions.md](companions.md#sensors)). Repeaters and room servers are never asked |
| `last_known_days` | `7` | how many days a companion's position that nobody confirms any more (its answers stopped, its advert is over an hour old) stays *last known*: Home Assistant's *Last known position* shows it, with its age, to every user, and the map beside the tracker; `0` to `30`, `0` shows none. With the history on, never longer than its `positions_days`. A withdrawn position (an advert without one, answers without one for an hour, an exclusion, telemetry off) shows no last known one ([mqtt-api.md](mqtt-api.md#positions)) |
| `rest_radius_m` | `50` | the rest radius R of the movement rule, in metres, `25` to `500`: at rest a companion's published position stays while its fixes lie within R of it, and each answer refreshes only its time; a fix beyond R is asked again after the moving interval and published only when that answer is beyond R too (the move confirmed), then every fix of the trip; two answers within R of each other end the trip ([ADR 0035](decisions/0035-the-companion-state-model.md)). Larger: fewer points from a device whose fixes scatter; smaller: shorter moves draw a line |

**Household.** With `ask = "household"` a contact the radio adds is not asked until somebody
includes it: its switch *Telemetry* is off and its state `excluded`, there is no first-start
hour, and adding a neighbour's node to exchange messages does not track it. The inclusions are
kept beside the exclusions in `telemetry-excluded.json` (`"included"`); `off` turns an inclusion
into an exclusion. With `"all"` the inclusions are kept but do not count.

**Exclusion.** A companion's firmware refuses telemetry to everyone until its owner allows it; one
set to *Allow All* that has the gateway as a contact answers, and with `ask = "all"` would be
tracked like a household member. Exclude every companion that is not the household's: with the
switch *Telemetry* on its device in Home Assistant, `meshcore-home-gateway contacts telemetry KEY
off`, or `off` on `contacts/<key>/telemetry`
([mqtt-api.md](mqtt-api.md#excluding-a-contact-from-telemetry-contactskeytelemetry)). A full key
works also before the contact is on the radio. `--forget` (`"forget": true`) also deletes the
contact's readings and positions from telemetry from the history. The gateway keeps the
exclusions in `telemetry-excluded.json` in its state directory: also when the contact leaves the
radio, while telemetry is off, and across restarts. With `enabled = false` it asks nobody, and
the switches and the exclusions still work, so a household can exclude before it switches
telemetry on.

**The first-start hour.** With `ask = "all"`, the first time telemetry runs on a state directory (a
new installation, or one whose telemetry was always off), the gateway asks nobody for an hour after
the radio first connects: `state.telemetry` is `paused` with the reason `first_start`, and one
warning in the log names the number of companions it will ask. Exclude the strangers in that hour;
then the log says "telemetry resumed". What is left of the hour is saved, so a restart neither skips
nor extends it. An installation that already ran telemetry has no hold.

**Expiry** ([ADR 0024](decisions/0024-telemetry-values-in-home-assistant-expire.md)). A
companion's answers are current while at most one request in a row went unanswered and its last
answer is at most an hour old (three of its intervals, if that is longer); its position while an
answer within the last hour carried one. Otherwise its tracker and telemetry sensors in Home
Assistant are `unavailable`, and its state says why
([mqtt-api.md](mqtt-api.md#telemetry-states)).

Fixed by ADR 0018, not settings:

* **Lanes**, separate from `[airtime]`: 18 s per hour of the gateway's own transmit time (0.5 %)
  and 90 s per hour of estimated airtime in the mesh (every hop of request and answer, a flood as
  repeated by 20 repeaters: an estimate nothing measures). Over any interval *T* telemetry stays
  below 0.82 s + 18 s × *T* / 3600 of own transmit time and 20.4 s + 90 s × *T* / 3600 in the
  mesh at EU/UK Narrow, plus at most one request beyond. The lanes start empty at every start (a
  debt is carried over), so unlike `[airtime]` a restart adds no burst: the first request goes out
  about 76 s after the radio connects (EU/UK Narrow). Requests pause while the radio's own measured
  transmit time reaches 180 s in an hour.
* **Intervals**: 1 % of channel time per companion while it moves, 0.1 % at rest, at least 90 s
  and 15 minutes; once an hour without a position. A companion that stops answering is asked again
  after 30 s, then at least every 30 minutes for a day (or at its normal interval, if that is
  longer: an hour without a position), then up to every 6 hours.
* **Routes**: direct only. A companion without a stored path is asked by flood only when it was
  heard within 30 minutes when the flood is planned (an advert, a message, a path it sent; the
  flood may go out later while it waits for its airtime or the hourly limit, with several
  companions waiting an hour or more), at most 4 floods an hour and one per companion per
  30 minutes; one that has not answered within a day, once a day. The gateway
  never resets or writes a path for telemetry: a companion whose path a message's flood fallback
  (`flood_after`) reset is asked again once it advertises or sends something, then at once.

Needs: the radio adds contacts by hand only, no type automatically (the managed profile sets
that; otherwise requests pause, because a node the radio adds could take a companion's place in
its answers). Over TCP an answer can be lost while the radio's push queue is full; USB stays the
recommendation. The schedule (no positions) is kept in `state.json`, and with it the last document
of each companion whose answers are current, its position and readings included, also with the
history off. The exclusions are kept in `telemetry-excluded.json`; one that cannot be parsed
pauses telemetry until it is fixed or deleted and the service restarted
([deployment.md](deployment.md#4-operations)), and meanwhile no contact gets back its readings or
a position from telemetry from the history.

## `[diagnostics]`

| Key | Default | Meaning |
| --- | --- | --- |
| `publish_rx_log` | `false` | publish SNR, RSSI and raw bytes of every received packet on `rx` |
| `log_level` | `info` | `debug`, `info`, `warning`, `error`; message texts are logged only at `debug`, with positions, keys and every frame of the radio, which journald keeps for weeks: the service and `check-config` warn about it; set it back after the search |

## `[homie]`

The radio's contacts as a device of the Homie convention, for openHAB and the other Homie
controllers ([mqtt-api.md](mqtt-api.md#homie-homiehomie_device)). Off unless enabled; its
connection to the broker is a second one, with the settings of `[mqtt]`.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | publish the device `homie/meshcore-<node_id>` (`_` as `-`); the broker's ACL needs `homie/meshcore-<node_id>/#` for the gateway's user. A node ID with `_` shares the device with the node ID that has `-` for it (`radio_1` and `radio-1`: `homie/meshcore-radio-1`), so the service at every start, `check-config` and `doctor` warn about it. Switched off, the device stays on the broker until you clear it ([Homie](mqtt-api.md#homie-homiehomie_device)) |
| `contacts` | `50` | contacts with a node, 0 to 1000, chosen as for their devices in Home Assistant (`homeassistant.contact_devices`) |

## `[updates]`

The daily check for a new version
([ADR 0039](decisions/0039-the-daily-update-check-and-the-update-entity.md)). A timer unit of its
own runs `meshcore-home-gateway update check` once a day while the gateway runs, as the service's
user without the radio and without the configuration: it fetches the `release.json` of GitHub's
latest release, or while a pre-release is installed asks GitHub's API for the ten newest releases
and fetches the newest one's: codes and numbers that the gateway shows, never runs. GitHub sees
the container's public address, the time and, from what the check asks for, whether a pre-release
is installed; nothing else, not even the program's version. A pre-release is shown only while a
pre-release is installed. The gateway shows what the check found in the retained `update` document
([mqtt-api.md](mqtt-api.md#update-update)) and in Home Assistant's *Gateway update*
([home-assistant.md](home-assistant.md)), with whether it fixes a security problem and how many
new settings the update may ask about. When no check succeeds within 72 hours of the gateway
running, the finding `update_check_failing` says so on the dashboard and in `doctor`, with the
last check's error ([mqtt-api.md](mqtt-api.md#findings-findings)).

| Key | Default | Meaning |
| --- | --- | --- |
| `check` | `true` | check once a day; `false`: no request leaves the container for it from the gateway's next start (`systemctl restart meshcore-home-gateway`). An update asks before it turns the check on, and one without a person keeps it off |

## `[settings]`

What the update review remembers
([ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)). It
changes no behaviour of the gateway: it decides only what an update asks and what *Settings*
marks. Editing it by hand is safe.

| Key | Default | Meaning |
| --- | --- | --- |
| `kept` | `[]` | the recommendations answered with *Keep mine*, each as `"KEY@X.Y.Z"`, such as `"messages.clean_received@2.3.0"`: the key's recommendations up to that version are not asked again, a newer one is. While a pre-release of that version is installed, a mark does not hide a recommendation that grants or widens: the review asks again at the next pre-release and at the release ([ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md#pre-releases)). A key this version does not know is accepted, as a newer version may have written it |

## Recommended values and changed defaults

The keys whose default changed during 2.x, and those with a recommended value: the update review
asks about each where the file differs
([ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)). The
effect says what a change does: *deletes* stored data, *grants* a right, *widens* what is
published, kept or sent; *neutral* none of these. *Changed by* says who changes the key: a dialog
of the installer (`installer`), the file, by hand or through an answers file (`file`), or the
gateway, which decides unless the file sets the key (`gateway`). Written from the settings
registry (`core/settings.py`).

<!-- recommendations: tools/recommendations.py -->
| Key | Default | Changed by | History of the default | Recommended | Why |
| --- | --- | --- | --- | --- | --- |
| `[homeassistant] radio_controls` | `true` | file | `false` before 2.2.0, `true` (2.2.0, grants) | – | – |
| `[messages] publish_channels` | `"targets"` | file | – | `"targets"` since 2.0.0 (privacy) | Only the channels of this home's chats: on the Public channel most messages are strangers'. |
| `[messages] clean_received` | `true` | file | `false` (2.0.0), `true` (2.3.0) | `true` since 2.3.0 (security) | Removes control, direction and hidden characters from received names and texts; emoji stay. |
| `[airtime] burst_s` | derived | gateway | `10.0` (2.0.0), derived (2.3.0) | derived since 2.3.0 (reliability) | The gateway fits it to the radio's settings, so that an advert and an alert fit in together. |
| `[contacts] heard_nodes` | `"full"` | file | `"keys"` (2.0.0), `"full"` (2.2.0, widens) | `"full"` since 2.2.0 (feature) | Keeps the name, signal and time of each radio heard nearby, so Contacts can offer it to add. |
| `[telemetry] last_known_days` | `7` | file | `0` before 2.3.0, `7` (2.3.0, widens) | `7` since 2.3.0 (feature) | A device no longer heard stays on the map where it was last, with its age, for a week; every user of Home Assistant sees it. |
| `[diagnostics] publish_rx_log` | `false` | file | – | `false` since 2.0.0 (privacy) | Publishes every packet the radio hears, strangers' too, to the broker. |
| `[diagnostics] log_level` | `"info"` | file | – | `"info"` since 2.0.0 (privacy) | Debug writes texts, positions and keys into the journal. |
| `[updates] check` | `true` | file | `false` before 2.3.0, `true` (2.3.0, widens) | `true` since 2.3.0 (security) | Shows a new version, security fixes among them, in Home Assistant; GitHub sees this home's address once a day. |
<!-- end of the recommendations -->

`meshcore-home-gateway config review [--config FILE] [--from-version X.Y.Z] [--state-dir DIR]`
reports each such key where the file differs, with the line that settles it, such as
`review.messages.clean_received=recommended@2.3.0`: the line the installer's answers file takes
([deployment.md](deployment.md#unattended-installation)) and `--apply` too. After the `@` it names
the version of the question, the recommendation's or the changed default's, and the line answers
that question only (#281); the report gives every answer so. The command never connects to the
radio or the broker. `--from-version` names the installed version, so that the defaults changed
since then are reported too; a pre-release counts as its release, but as the release before it
for a default that grants or widens, so that such a change is asked about again. `--state-dir`
(read only) adds how many stored messages taking `publish_channels = "targets"` deletes at the
next start. `--json` prints the items for other tools, each with the version of its question
(`since`). `--apply DECISIONS --output FILE` writes the answers of
`review.KEY=recommended|keep|later` lines, each with `@X.Y.Z` or without (`review.` may be left
out; `-` reads them from the standard input), through the same round trip as `config answers` and
`config render`: *keep* records the key in `[settings] kept`, and for a changed default also
writes its old value; taking a value equal to the default removes the line. Only keys of the
review's open items are taken, a line with a version only for the question of that version;
anything else writes nothing, and answers that change nothing write no file. With
`--unattended`, DECISIONS holds an answers file's `review=recommended|keep|later` and
`review.KEY=…` lines, and the rules of an update without a person decide the rest: a changed
default applies, except one that grants or widens, whose old value is written (after a
pre-release that already had the new default, it stays);
`review=recommended` takes only the items that grant, widen and delete nothing; the log names each
item left open, and each `review.KEY` line for a key that the review asks about but not now, which
waits for a later update. A line without a version answers the key's next question then; one with
a version answers only the question of that version, and the rules decide another question about
its key as if the line were absent, with a line in the log. `--list` and `--plan DECISIONS` print
the Proxmox installer's dialogs and its final screen, in the language of
`[homeassistant] language`. `--notes` prints what to do after the update from `--from-version`, the
broker lines Home Assistant's user needs with a topic ACL and the dashboard to make again: `log`
lines in English, which the installer logs after every update, and `box` lines in the command line's
language, at most 13, which it shows in the update's last box in a terminal with whiptail. It exits
with 0 when done, 2 on a usage error or refused answers, 1 when `--apply` cannot write its output
(an unknown `--group`, a path it cannot write) and 78 for a file it cannot review.

## Installer answers

`meshcore-home-gateway config render --answers <file> --output <config> --group
meshcore-home-gateway` builds a configuration from `key=value` lines and validates it like
`check-config` does, TLS files included. With `--password-file <path>` the answer
`mqtt.password` goes into that file (mode 0640, the same group) and the configuration names it as
`password_file`; answers without a password remove a file the configuration no longer names. Keys are the dotted settings above (`mqtt.host=…`),
`target.<alias>=channel:<index>` or `target.<alias>=contact:<public key>`; lists are
comma-separated; empty values are skipped. The Proxmox installer uses it so that no shell code
writes TOML.

`meshcore-home-gateway config answers --config <config>` does the reverse: it prints the settings
present in a configuration file as answers, with public keys normalised. The installer's
`--reconfigure` uses them as defaults and passes on the settings it does not ask for. The output
includes the broker password when the file holds it, and only the path with `password_file`.

## Language of the command line

The command line's texts for people (help, errors, warnings, the summary of `check-config`, the
report of `probe`) are in English and German and follow the environment, as Python's gettext
reads it: the first of `LANGUAGE`, `LC_ALL`, `LC_MESSAGES` and `LANG` that is set and not empty
decides, so `LANG=de_DE.UTF-8` gives German. `LANGUAGE` may list several languages
(`LANGUAGE=pl:de`): the first of them that the gateway has its texts in, English included, wins;
with none of them, English. `LANGUAGE=en` gives English. `LC_ALL=C` (or `C.UTF-8`) gives English
only while `LANGUAGE` is unset: unlike GNU programs, which ignore `LANGUAGE` under `C`, Python
reads it first.

`run` and the service's log stay English, so the journal reads the same everywhere; so do the
outputs that programs read (`probe --list`, `--json`, `listen`, `send --wait`, the results of
`contacts add`, `remove` and `telemetry` with `--wait`, `contacts list`, `contacts link`,
`config answers`, `config review --notes`, `--version`), the names of commands, options and
settings, and the texts the system or the broker gives (a file's error, the broker's reason). Two
of those outputs carry texts for the installer's boxes, which follow the language as the other
texts for people do: the `plan box` lines of `probe --list profile` and the `box` lines of
`config review --notes`. The names sent to Home Assistant follow
[`[homeassistant] language`](#homeassistant), never the environment.
