# MQTT API

All topics hang below `<base_topic>/<node_id>`; with the defaults of the example configuration that
is `meshcore/radio1`. Everything uses QoS 1, except the `command` events (QoS 0, see there). The
API is a public interface under semantic versioning
([compatibility](development.md#compatibility)).

For machines, [mqtt-api.asyncapi.yaml](mqtt-api.asyncapi.yaml) is the API as an AsyncAPI 3.1
document: every topic the gateway publishes and reads, with QoS, retain flag and parameters, and
the keys of each document with the values the gateway uses (`x-values`). It is generated from
the interface snapshot, so it follows the code; each release attaches the document of its
version, `meshcore-home-gateway-X.Y.Z.asyncapi.yaml`, listed in `SHA256SUMS`. It gives no types
and no closed lists of values: this page stays normative.

| Topic | Direction | Retained | Payload |
| --- | --- | --- | --- |
| `availability` | gateway → | yes | `online` / `offline`; last will `offline` |
| `state` | gateway → | yes | JSON state document |
| `send/<alias>` | → gateway | must not be | UTF-8 text |
| `delivery` | gateway → | no | JSON, `event_type` = delivery state |
| `received` | gateway → | no | JSON, `event_type` = `contact` or `channel` |
| `command` | gateway → | no | JSON, `event_type` = command word |
| `rx` | gateway → | no | JSON per received packet, only with `publish_rx_log` |
| `stats` | gateway → | yes | JSON: the radio's own measurements |
| `counts` | gateway → | yes | JSON: what the gateway did, counted across restarts ([activity counters](#activity-counters-counts)) |
| `update` | gateway → | yes | JSON: the installed version and a newer one, which the daily check found ([update](#update-update)) |
| `findings` | gateway → | yes | JSON: what is easily missed, as codes, each with where to fix it ([findings](#findings-findings)) |
| `enrolling` | gateway → | yes | JSON: the window of *Enrolling* and the gateway's own adverts ([Enrolling](#enrolling-advertsend-with-enrolling-and-enrolling)) |
| `contacts` | gateway → | yes | JSON index of the radio's contact table |
| `contacts/<key>` | gateway → | yes | JSON per contact, `<key>` its full public key in lower-case hex; cleared (empty retained message) when the contact leaves the table |
| `contacts/<key>/send` | → gateway | must not be | UTF-8 text for a companion in the contact table |
| `contacts/<key>/remove` | → gateway | must not be | any payload, or JSON `{"id": "…", "forget": true}`: remove that contact from the radio, and with `forget` delete what the gateway keeps of it ([managing contacts](#managing-contacts-add_contact-and-contactskeyremove)) |
| `add_contact` | → gateway | must not be | a public key, contact link or contact card, or JSON `{"contact": "…", "id": "…"}`: add a contact to the radio |
| `contacts/<key>/telemetry` | → gateway | must not be | `on` or `off`, or JSON `{"telemetry": "off", "id": "…", "forget": true}`: ask a companion for its telemetry, or exclude it ([excluding](#excluding-a-contact-from-telemetry-contactskeytelemetry)) |
| `contacts/<key>/received` | gateway → | no | the `received` events of messages from that contact |
| `advert/send` | → gateway | must not be | any payload, or JSON `{"id": "…"}`: make the radio send its advert once to the radios in direct range, zero hop ([advert nearby](#advert-nearby-advertsend-and-advert)); JSON `{"enrolling": "on", "id": "…"}` (`on`, `extend` or `off`): open, extend or close the window of *Enrolling* ([Enrolling](#enrolling-advertsend-with-enrolling-and-enrolling)) |
| `nodes` | gateway → | yes | JSON: nodes heard but not added |
| `history` | gateway → | yes | JSON: the latest messages in and out |
| `pending` | gateway → | yes | JSON: the messages on their way, accepted and not final yet |
| `refused_commands` | gateway → | yes | JSON: the latest commands the gateway refused, without their words ([refused commands](#refused-commands-refused_commands)) |
| `settings` | gateway → | yes | JSON: the managed radio profile at the last connect |
| `config` | gateway → | yes | JSON: the settings of the configuration in effect, by an allowlist ([configuration](#configuration-config)) |
| `contact` | gateway → | no | JSON, `event_type` = `added`, `removed`, `forgotten`, `hidden`, `shown`, `excluded`, `included`, `refused`, `failed`, `position_in_advert` or `position_cleared` |
| `telemetry` | gateway → | no | JSON, `event_type` = `answered` or `unanswered`: a companion answers again or stopped answering ([telemetry events](#telemetry-events-telemetry)) |
| `advert` | gateway → | no | JSON, `event_type` = `sent`, `refused` or `failed`: what became of an advert request, of the gateway's own advert, or of a refused request for *Enrolling*; adverts heard are `node` events and the `nodes` document |
| `node` | gateway → | no | JSON, `event_type` = `new`: a node heard for the first time |
| `setting` | gateway → | no | JSON, `event_type` = `written`, `failed`, `not_taken`, `not_converging` or `drift`: a radio setting of the profile |
| `homeassistant/show_hidden` | → gateway | must not be | any payload: show the contacts deleted in Home Assistant again |
| `homeassistant/add_node` | → gateway | must not be | the label of a heard node, as Home Assistant's select offers it: add it to the radio ([managing contacts](#managing-contacts-add_contact-and-contactskeyremove)) |
| `homeassistant/draft/<kind>/<chat>` | gateway → | yes | JSON `{"text": "…"}`: the draft of a chat in Home Assistant, `<kind>` `target` (`<chat>` its alias) or `contact` (its key); cleared (empty retained message) when the chat goes ([drafts](#drafts-of-home-assistants-chats-homeassistantdraftkindchat)) |
| `homeassistant/draft/<kind>/<chat>/request` | → gateway | must not be | JSON `{"text": "…"}`: keep the text as the chat's draft, or `{"send": true}`: send the draft; QoS 0 from Home Assistant ([drafts](#drafts-of-home-assistants-chats-homeassistantdraftkindchat)) |
| `<prefix>/device/meshcore_home_gateway_<node_id>/config` | both | no | Home Assistant discovery; `<node_id>` as configured, `-` included; the gateway reads it to notice when Home Assistant clears it ([home-assistant.md](home-assistant.md#how-discovery-behaves)) |
| `<prefix>/device/meshcore_home_gateway_<node_id>/manage_contacts/config` | both | no | discovery of the controls that add contacts, on the gateway's device ([home-assistant.md](home-assistant.md#adding-and-removing-contacts)) |
| `<prefix>/device/meshcore_home_gateway_<node_id>/contact_<key>/config` | both | no | discovery of each contact's device ([home-assistant.md](home-assistant.md#contacts)); the gateway reads it to notice a device deleted in Home Assistant |

Times are ISO 8601 in UTC with seconds. Unknown values are `null`; keys are always present.

The retained JSON topics are the gateway's *documents* ([ADR 0015](decisions/0015-provider-neutral-documents-on-the-bus.md)):
every front end (Home Assistant through discovery, other home automation systems through their
MQTT bindings, later dashboards) reads the same ones. A document is published when it changes
and again after every reconnect to the broker. The gateway also reads its retained topics, to
undo what another client writes there ([securing the broker](#securing-the-broker)). Units are in
the key names, machine values are in lower case, and texts from the mesh (names, messages) are
plain data: never interpret them as markup. Lists are bounded in size and carry `total` and
`truncated`.

Within a major version topics, keys and values are only added. Ignore topics and keys you do not
know, and expect new values in every list of values below (`event_type`, `reason`, `state`,
`status`, `type`, `flags`, `errors` and the like): treat one you do not know as "other". Retained
flags, QoS and the topic layout stay as listed here. The size limits of requests only grow;
documents and list bounds grow only within the ceilings of
[ADR 0015](decisions/0015-provider-neutral-documents-on-the-bus.md): a document that Home
Assistant reads into attributes stays below 16 KiB, every document below 64 KiB. Raising a ceiling
is breaking.

## Sending: `send/<alias>`

The payload is the text, UTF-8, at most 1 KiB. Only aliases from `[targets.*]` in the
configuration exist. The gateway cleans the text (control characters, direction overrides, repeated spaces), optionally
transliterates it to ASCII, and truncates or rejects texts above the radio's limit: 160 bytes for a
direct message (150 with `[messages] confirm_nonce`, whose suffix takes the rest), `160 − (radio
name length + 2)` for a channel message. Before the radio has
connected once, its name is unknown: a channel text is then accepted up to 158 bytes and limited
when it is sent (truncated, or `failed` with `too_long`). A target's `prefix` and `suffix`
([configuration.md](configuration.md#targetsalias)) go around the text and count toward the
limit; the events carry the text with them.

```sh
mosquitto_pub -h broker.example.org -u client -P secret -q 1 \
  -t meshcore/radio1/send/alerts -m "Water pump stopped"
```

**To a contact**: `contacts/<key>/send` sends a direct message to a companion in the radio's
contact table, `<key>` its full public key in lower-case hex, with the same cleaning, queue,
airtime budget and duplicate check as a target
([ADR 0017](decisions/0017-contacts-on-the-radio-each-with-its-own-device.md)). The deliveries
name the key as `target`. A key that is not in the table as the gateway last read it is rejected
(`unknown_contact`, also for a key in upper case or a prefix), and so is a repeater, room server or
sensor (`not_a_companion`). Channels are
reached through targets only: a channel reaches everyone who has its secret. A broker ACL decides
who may write `contacts/+/send`.

Publish requests without the retain flag. The broker forwards a request published with it to the
running gateway like any other, so it is sent once; the copy the broker keeps would be delivered
again after every reconnect, so retained messages on these topics are rejected there
(`reason: retained`). Requests published while the gateway is offline are lost (clean session);
check `availability` first if it matters.

## Delivery: `delivery`

One event per step. While the gateway runs, every request ends with exactly one final event:
`rejected` or `duplicate` at once; otherwise `expired` or `failed`, or `sent` for a channel
message and `confirmed` for a direct message. A stop keeps the queued messages, and the one
whose acknowledgement does not come within a minute, for the next start: it publishes `queued`
again with the same `id` (and `attempt` the transmissions so far), then the rest of the steps, or
the final event the message would have had meanwhile
([ADR 0028](decisions/0028-outgoing-queue-kept-across-restarts.md)). Requests are taken until
the stop's last step, after the received messages the radio had handed over (with the answers to
their commands); one that comes later ends `rejected` with reason `stopping`, until the gateway
publishes `offline`, and one that comes after that gets no event. A crash drops the
queued messages without a final event, and so does a broker outage with more than 1000 events
waiting; wait for a final event with a timeout. Messages to `[messages] alert_targets` leave before the others. The `rejected` and `duplicate` events of
requests refused at once are limited to 20 per second, in bursts of up to 100: a client that floods
the send topics gets no event for the excess, which the log counts (at most once a minute).

```json
{"event_type": "confirmed", "id": "7f3a91c2", "target": "operator", "text": "Back online",
 "attempt": 2, "reason": null, "rtt_ms": 2300, "airtime_ms": null, "suspect": false}
```

| `event_type` | Meaning | `reason` values |
| --- | --- | --- |
| `queued` | accepted, waiting for the radio and for airtime; again after a restart that kept it | – |
| `sent` | handed to the radio; `attempt` numbers this transmission from 1, `airtime_ms` is the estimate | – |
| `confirmed` | the radio received the acknowledgement of an attempt, which proves less than it sounds ([below](#what-confirmed-proves)); `rtt_ms` is its round trip as the radio measured it, `suspect` `true` when that was shorter than the message's path allows (`null` in other events) | – |
| `failed` | given up | `no_acknowledgement` (sent, but not acknowledged in time), `unknown_contact`, `unknown_target` (kept by a stop, its target no longer configured), `ambiguous_target`, `channel_not_configured`, `too_long`, `exceeds_airtime_burst`, `contact_forgotten` (queued to a contact the gateway forgot, [ADR 0037](decisions/0037-forgetting-a-contact.md)), `internal_error` (a bug; see the log), the radio's refusals: `disabled` or an error name such as `not_found`, `table_full`, `error_<code>` |
| `expired` | never sent within `queue_ttl_s` | `no_radio`, `queue_ttl` (waited behind other messages), `airtime_budget` |
| `duplicate` | same target and text within `dedup_window_s`, unless that message ended `failed` or `expired`: one that never arrived can be sent again at once | – |
| `rejected` | not accepted | `unknown_target`, `unknown_contact`, `not_a_companion`, `retained`, `too_large`, `invalid_utf8`, `empty`, `too_long`, `queue_full`, `stopping` (the gateway stops and has kept its queue already) |

`id` is a random identifier per request. `text` is the text as it is sent, with the target's
prefix and suffix; with `[messages] confirm_nonce` the events before the final one leave out the
random suffix, which the final event carries ([below](#what-confirmed-proves)). A message a stop
kept goes by whether it got the suffix, not by the setting of the next start. In final events,
`attempt` is the number of transmissions so far (0 if the message never left). Retries of a direct message keep the radio
timestamp, so a recipient that got the message but whose acknowledgement was lost may show it
twice. An attempt that a radio disconnect interrupted after the radio had sent it is repeated as
the identical packet: nodes that saw the first copy drop it, so it earns no acknowledgement, and
the next attempt may show the message twice the same way.

### What `confirmed` proves

The recipient's radio answers a direct message with an acknowledgement: the first 4 bytes of a
SHA-256 hash of the message's timestamp, its attempt number, its text and the gateway radio's
public key, sent in the clear ([protocol.md §5](protocol.md#5-semantics)). `confirmed` means
that a packet with this code reached the gateway's radio. That proves that the recipient got the
message only if nobody else could compute the code: the key is public, the timestamp and the
attempt take a few guesses, and so does the text of an automation, usually a fixed one such as
"Smoke in the kitchen". A stranger in radio range who knows or guesses the text can send the
acknowledgement while the recipient is away or jammed: the gateway reports `confirmed` and sends
no further attempt. The weakness is the firmware's, which would have to authenticate the
acknowledgement with the secret the two radios share; the gateway can narrow it:

* **`[messages] confirm_nonce = true`** ([configuration.md](configuration.md#messages)) ends
  every direct message with ` #` and 8 random hex digits, the same on each attempt, which the
  recipient sees: 32 bits, as many as the code, so that guessing the text is no easier than
  guessing the code. Even sending nothing but guesses at the fastest LoRa settings during the
  longest wait, four attempts of 60 s, a forger succeeds about once in 160,000 messages. The
  suffix is the only secret of the code, so it stays off the broker until no acknowledgement
  counts any more: `queued`, `sent` and `pending` show the text without it, the final event and
  `history` with it; since 2.2 each entry of `history` says with `nonce` whether it got the
  suffix ([History](#history-history)). A reader of the gateway's topics with a board in range
  cannot compute the code before then; whoever reads the gateway's state directory can, while a
  stop keeps the message there.
* **`suspect`** is `true` in a `confirmed` event whose round trip is shorter than a genuine
  acknowledgement takes over the path the radio stored: the message on every hop through the
  repeaters and the acknowledgement on one, at the radio's modulation, without preamble so that
  any firmware's is longer. A forger beside the gateway's radio who answers at once is that fast,
  and the log warns. The bound takes every hop at the radio's coding rate. The LoRa header
  carries the coding rate, so the repeaters and the recipient may send at a faster one, 4/5
  where the radio uses 4/8: then a genuine acknowledgement of a long text can come sooner and
  read `suspect` (at SF 8, 62.5 kHz and 4/8, a text of 140 bytes over 2 hops: a bound of 4.5 s,
  a genuine answer in about 4.2 s). Set the gateway's radio, in the MeshCore app, to the fastest
  coding rate its mesh uses (#90). One who waits is not caught, nor anything sent to a
  neighbour or flooded, which a genuine acknowledgement can answer as fast as a forged one; nor
  an attempt repeated after the radio's link broke. `meshcore-home-gateway send --wait` exits 1
  on it.
* **An answer** is the proof an alert that must arrive deserves: the recipient sends a word back
  as a [command](#commands-command), which the gateway checks
  ([ADR 0009](decisions/0009-inbound-commands-from-allowlisted-contacts.md)), and the automation
  escalates when it does not come, not only on `failed`.

## Received messages: `received`

Every message the radio receives, after dropping exact repeats (same sender, timestamp and text,
which is how retries arrive). Channels listed in `ignore_channels` are skipped, and with
`publish_channels = "targets"` every channel that is no target
([configuration.md](configuration.md#messages)).

A sender or a channel that floods is cut off (SEC-012, SEC-013): beyond a burst of 10 direct
messages of one sender, one every 2 seconds is published, and beyond a burst of 20 messages on
one channel, one a second. Messages beyond that are judged as commands but neither published nor
kept in the history; the log counts them at most once a minute. An accepted command is always
published. The radio has acknowledged them all before the gateway sees them, which spends its
own transmit time ([design §7.4](design.md#74-residual-risks)).

Texts and names are published canonical by default (`[messages] clean_received`, on by default
since 2.3): without control, escape and direction characters, without tags outside the three
subdivision flags, and with a character that draws as nothing only alone between two visible
ones; emoji sequences and every script stay ([design §6.14](design.md#614-untrusted-text),
[configuration.md](configuration.md#messages)). That holds for a message's text and the name a
channel message claims, a command's `args`, and the names of contacts and heard nodes, on one
line, where the gateway takes them from the radio (#137): in `sender_name`, `command` events,
`refused_commands`, `history`, `pending`, the contacts' documents, `nodes`, the `node`, `contact`
and `telemetry` events, the device names in Home Assistant and Homie. The `history` document
shows the messages the history kept before canonical too; the history's rows keep them as they
came. Commands are judged on the text as it came. With `clean_received = false`, texts and names
are published as they came, control and direction characters included, and a contact's name
stays as its adverts gave it: consumers treat them as data, which a terminal, a file or a page
must not take for instructions ([development.md](development.md#text-from-the-mesh-and-the-bus)).
A right-to-left override in a name can then make it read as another, and Home Assistant shows
device names, attributes and events as they come
([names and texts from the mesh](home-assistant.md#names-and-texts-from-the-mesh)). Either way the
command line prints such characters escaped in JSON and as spaces in lists and CSV, and keeps
emoji sequences whole (#114, #179).

Since 2.3 a name is at most the 31 bytes the radio keeps of one, cut between whole characters
where the gateway reads it: the radio's own (`radio_name`), a contact's, a heard node's from its
advert, and the sender a channel text claims (`sender_name`), which the text may give at up to
32 characters (#199). A name the radio's table never held, such as a claimed sender's, may so
lose its end. A claim whose first character alone takes more than 31 bytes, such as a long
joined emoji, is none: `sender_name` is `null`, and `text` keeps the claim. With
`clean_received` a claimed name is canonical after its cut, which may leave a character that
draws as nothing at its end.

```json
{"event_type": "contact", "text": "status please", "text_type": "plain",
 "sender_key": "a1b2…64 hex digits", "sender_prefix": "a1b2c3d4e5f6", "sender_name": "Alice",
 "target": "operator", "channel_index": null,
 "sent_at": "2026-10-18T09:00:00+00:00", "received_at": "2026-10-18T09:00:02+00:00",
 "snr_db": 7.25, "hops": 2,
 "command": {"word": "status", "accepted": true, "reason": null}}
```

| Key | Meaning |
| --- | --- |
| `event_type` | `contact` (direct message) or `channel` |
| `text` | message text; for channels without the `"name: "` prefix |
| `text_type` | `plain`, `cli_data`, `signed_plain` (room server post), `cli_command` |
| `sender_key` | full public key if the 6-byte prefix matches exactly one contact in the radio's contact table as the gateway last read it, else `null` |
| `sender_prefix` | first 6 bytes of the sender's key, hex (direct messages) |
| `sender_name` | contact name from the same table; for channels the **claimed** name from the text, not authenticated |
| `target` | alias of a configured target matching the sender or channel, else `null` |
| `channel_index` | channel messages only |
| `sent_at` | sender's clock; `received_at` the gateway's clock when it took the message from the radio: for one that waited in the radio while the gateway was away, the time of the connect ([`history`](#history-history)) |
| `snr_db` | signal-to-noise ratio of the last hop, 0.25 dB steps; `null` for legacy frames |
| `hops` | repeaters a flooded message passed; `null` if it arrived by direct route |
| `command` | `null` unless the first word is a command word; then `accepted` and `reason` |

A message frame names its sender only by the 6-byte prefix, so `sender_key`, `sender_name` and
`target` are informational: a contact with the same prefix that the radio added or dropped since
the gateway last read the table is not reflected there. Base decisions on the `command` topic,
whose sender the gateway verifies.

## Commands: `command`

Only accepted commands ([ADR 0009](decisions/0009-inbound-commands-from-allowlisted-contacts.md)):
a plain direct message whose first word (ended by any whitespace, also a line break) is in
`commands.words`, from a contact whose full key is
in `commands.senders`, newer than the last accepted command of that sender and within
`max_age_s` of the gateway clock; from a sender with a code secret, also ending with a fresh code
([configuration.md](configuration.md#commands)), which `args` then leaves out. Any such message
is a command, also one meant as chat ("Arm wrestling tonight?" is `arm` with `args`
`wrestling tonight?`): see [a command word at the start of a chat](configuration.md#commands).

```json
{"event_type": "arm", "args": "now", "sender_key": "a1b2…", "sender_name": "Alice",
 "sent_at": "2026-10-18T09:00:00+00:00", "received_at": "2026-10-18T09:00:02+00:00"}
```

Treat `args` as untrusted input. With `[messages] clean_received` (the default) `args` is
canonical, as the text in `received` is; the command is judged on the text as it came. Rejected
attempts never reach `command`: they appear on
`received`, with `command.accepted` false and one of these reasons, and the latest of them,
without their words, in [`refused_commands`](#refused-commands-refused_commands):

| `command.reason` | Meaning |
| --- | --- |
| `sender_unknown` | the sender prefix matches no contact on the radio |
| `sender_ambiguous` | it matches several contacts, or another key with this prefix was a contact on the radio in the last 24 hours |
| `sender_not_allowed` | the contact's full key is not in `commands.senders` |
| `sender_unverified` | the gateway fetched the command while connecting (it waited in the radio, or arrived during the connection setup), or the contact table could not be read (also when the radio connection ended first); the sender can send it again |
| `state_unwritable` | the state file could not be written, so the replay protection could not be kept; the sender can send it again |
| `broker_unavailable` | the gateway knew the broker was unreachable: the command event would have reached the automations only after the reconnect, at any later time; the sender can send it again |
| `replay` | not newer than the last accepted command of this sender |
| `too_old`, `from_the_future` | outside `max_age_s` of the gateway clock; with `max_age_s = 0`, more than a day ahead |
| `code_missing` | the sender has a code secret, and the last word is no 6-digit code; or the sender has none while the gateway ignores the code secret of a key that is no sender. Neither is a wrong code: it makes no guess ([configuration.md](configuration.md#commands)) |
| `code_invalid` | not the sender's code for the gateway clock, nor for the 30 seconds before or after (a wrong secret, the phone's clock or the host's off, or a command that came late: it waited in the radio or the mesh) |
| `code_reused` | a code of 30 seconds whose code this sender already used, or of earlier ones: a code serves once |
| `code_locked` | this sender sent 5 wrong codes within the last hour (`code_invalid`, except the sender's code of the time it sent a command that came late): its commands are refused without a look at the code until the first of them is an hour old, also across a restart ([configuration.md](configuration.md#commands)) |

An identical copy of a command's packet, also of a rejected one, is dropped as a repeat: it is
the sender's retry after a lost acknowledgement or a replay, which cannot be told apart. To have
a rejected command judged again, the sender sends it anew, with a newer timestamp. The repeat
memory lasts an hour, or twice `max_age_s` and a minute if that is longer; after
`broker_unavailable` the gateway has also stored the timestamp, so a later copy is a `replay`.
After `sender_unverified` (the sender was not verified) and `state_unwritable` it has not: a copy
that arrives after a restart of the gateway is judged afresh and accepted if it is still within
`max_age_s`, and with `max_age_s = 0` also one after the hour
([design §7.4](design.md#74-residual-risks)).

With `[commands] reply` the gateway answers the sender: `ok: <word>` after publishing the
command, and with `all` also `rejected: <reason>` for the reasons from `state_unwritable` on in
the table above, never for those of a sender it did not identify
([configuration.md](configuration.md#commands)). An answer is a message to the sender's key: it
has `delivery` events with the key as `target`, as one to `contacts/<key>/send`.

## Refused commands: `refused_commands`

Since 2.2, the latest five commands the gateway refused, the newest first (#141): each refusal
that `received` publishes, also of a sender the gateway could not identify. A refusal that the
rate of received messages leaves out ([received messages](#received-messages-received)) is
neither published nor kept. The document never has the command's word, its arguments or its
code: only the household's automations need to know the words, as in
[`config`](#configuration-config). The gateway keeps the refusals in its state file, so they
survive a restart; it writes the file at least once a minute and at the stop, so a crash can
lose the newest. The document goes out at the start, at every connect to the broker and after each
refusal; a message that is no command and an accepted command leave it as it is. It is published
also without command words, then with what an earlier run refused, or none.

```json
{"total": 2, "truncated": false,
 "commands": [{"at": "2026-10-18T09:00:32+00:00", "sender_key": null,
               "sender_prefix": "c3d4e5f6a7b8", "sender_name": null,
               "reason": "sender_unknown"},
              {"at": "2026-10-18T09:00:02+00:00", "sender_key": "a1b2…",
               "sender_prefix": "a1b2c3d4e5f6", "sender_name": "Alice",
               "reason": "code_invalid"}]}
```

| Key | Meaning |
| --- | --- |
| `at` | the gateway's clock when it took the message from the radio, as `received_at` of its `received` event |
| `sender_key`, `sender_prefix`, `sender_name` | as in its `received` event: the full key and name of the one contact with the prefix, else `null`; with `[messages] clean_received` the name cleaned, on one line, where the gateway takes it from the radio, and at the start in the refusals a run with it off kept ([received messages](#received-messages-received)) |
| `reason` | why, one of the reasons of [`command`](#commands-command); expect new ones |

`total` counts the refusals kept (at most five); the whole document stays within 15 KiB, which
five refusals never reach, and `truncated` is `true` when the oldest were left out. A gateway
before 2.2 neither publishes nor clears it: after a downgrade, an empty retained message clears
it, such as `mosquitto_pub -r -n -t meshcore/radio1/refused_commands`
([deployment.md](deployment.md#update-reconfigure-remove)).

## State: `state`

Retained; published at start, on every change of the radio link or of `telemetry` and its
reason, and every 60 s.

```json
{"radio": "connected", "battery_v": 4.012, "airtime_1h_s": 3.2, "airtime_available_s": 9.4,
 "airtime_budget_s_per_hour": 36.0, "airtime_burst_s": 10.0, "airtime_burst_source": "derived",
 "queue": 0, "radio_name": "Gateway",
 "public_key": "…", "model": "…", "firmware": "v1.18.0", "frequency_mhz": 869.618,
 "bandwidth_khz": 62.5, "spreading_factor": 8, "coding_rate": 8, "tx_power_dbm": 22,
 "contact_link": "meshcore://contact/add?name=Gateway&public_key=…&type=1",
 "version": "0.1.0", "telemetry": "on", "telemetry_reason": null, "telemetry_airtime_1h_s": 4.5,
 "telemetry_mesh_airtime_1h_s": 10.6, "radio_clock_offset_s": 0, "radio_link_contested": null,
 "health": {"degraded": false, "history": "ok", "state_file": "ok", "exclusions": "ok",
            "errors_1h": 0, "loop_lag_max_s": 0.004, "events_dropped_1h": 0,
            "disk_free_mb": 5120}}
```

`queue` counts the messages waiting behind the one being sent, not that one: 0 while a single
message waits for the radio, for airtime or for its acknowledgement. [`pending`](#messages-on-their-way-pending)
lists them all (#112).

`airtime_burst_s` is the airtime the gateway may spend at once, in seconds, and
`airtime_burst_source` where it comes from (since 2.3, #181): `configured`, the file's
`[airtime] burst_s`, or `derived`, fitted by the gateway to the radio's settings at each connect;
before the radio connects, the burst of the last run, else 10
([configuration.md](configuration.md#airtime)).

`radio_clock_offset_s` is how far the radio's clock is ahead of the host's, in seconds (negative:
behind), as last read: at connect and with every heartbeat (60 s); `null` while the radio is not
connected. A change of a second or two is the reading's resolution and is not reported. With
`set_clock` the gateway moves a clock behind forward and sets one up to an hour ahead, or whole
jumps of MeshCore's nRF52 clock ahead, back by restarting the radio
([design §6.1](design.md#61-radio-session)): far from 0 it needs attention
([deployment.md](deployment.md#5-troubleshooting)).

`radio_link_contested` is `true` for an hour after another client took the radio's TCP link: the
radio closed the gateway's connection, which it does only when another client connects, whether
it kept running or restarted since (any client can restart it, also to hide what it did), and
such a client can control the radio and read its private key
([configuration.md](configuration.md#radio)). `false` while the gateway saw no such close: it is
a best effort, not proof. A client that connects while the gateway is stopped or away from the
radio leaves no trace. `null` over USB, while the radio is not connected, and when its firmware
reports no uptime.

`contact_link` adds the gateway in the MeshCore app, for example as a QR code (`null` until the
radio is known). It carries no position.

`telemetry` says whether the gateway asks the companions for their telemetry
([configuration.md](configuration.md#telemetry)): `off`, `on`, `paused` or `unsupported` (its
firmware does not take the request, until it reconnects); `null` if it cannot be told. While it
is `paused`, `telemetry_reason` says why, else it is `null`:

| `telemetry_reason` | Meaning |
| --- | --- |
| `first_start` | telemetry runs for the first time on this state directory: nobody is asked for an hour after the radio first connected, so the household can exclude strangers first |
| `no_radio` | the radio is not connected |
| `exclusions_unreadable` | `telemetry-excluded.json` cannot be parsed: fix or delete it, then restart the gateway ([excluding](#excluding-a-contact-from-telemetry-contactskeytelemetry)) |
| `auto_add` | the radio adds contacts of some type on its own |
| `radio_airtime` | the radio transmitted 180 s in the last hour |

`telemetry_airtime_1h_s` is the gateway's own transmit time for telemetry in the last hour,
`telemetry_mesh_airtime_1h_s` the estimated airtime its requests caused in the mesh (every hop
both ways); both `null` with telemetry off.

`health` says how the gateway itself is doing. Its parts keep messages going whatever happens to
the others ([design §6.6](design.md#66-observer-documents-and-history)); this tells what the journal says
in detail. `degraded` is `true` while any of the following is not as it should be, which Home
Assistant shows as the problem sensor *Gateway degraded* ([what to do](deployment.md#5-troubleshooting)):

| Key | Meaning | Degraded when |
| --- | --- | --- |
| `history` | `ok`, `off` (`[history] enabled = false`), `broken`: it could not be opened or a write failed, and it is off until the next start | `broken` |
| `state_file` | `ok`, or `unwritable`: the last write of `state.json` failed (a full or read-only disk); the gateway tries again within a minute, also when nothing else changed, and it is `ok` again once a write succeeds | not `ok` |
| `exclusions` | `ok`, `unsaved`: an exclusion from telemetry waits to be written to `telemetry-excluded.json`, or `unreadable`: that file cannot be parsed and telemetry is paused | not `ok` |
| `errors_1h` | bugs that a part caught and logged with their traceback in the last hour; the journal shows each place at most once a minute, with how many came since | above 0 |
| `loop_lag_max_s` | the longest the gateway's event loop was held up in the last hour: a host that gives it no CPU or a slow disk (a backup, swapping); `null` in the first second | 1 s or more |
| `events_dropped_1h` | events that were dropped in the last hour because the broker was unreachable for more than 1000 of them | never: the broker was away |
| `disk_free_mb` | free space in MB where the state and the history are kept; `null` if it cannot be told | below 100 |

## Radio statistics: `stats`

Retained; from the radio's own counters (`GET_STATS`), read with the battery every 60 s. `null`
while the radio has not reported them, or when its firmware does not have them.

```json
{"read_at": "2026-10-18T09:00:00+00:00", "uptime_s": 3600, "queue_length": 0, "errors": [],
 "noise_floor_dbm": -118, "last_rssi_dbm": -97, "last_snr_db": 6.5, "tx_airtime_s": 41,
 "rx_airtime_s": 300, "tx_airtime_1h_s": 12, "tx_airtime_window_s": 3600,
 "packets_received": 120, "packets_sent": 30, "packets_sent_flood": 10,
 "packets_sent_direct": 20, "packets_received_flood": 70, "packets_received_direct": 50,
 "receive_errors": 2, "storage_used_kb": 12, "storage_total_kb": 976, "airtime_factor": 9.0,
 "duty_cycle_percent": 10.0}
```

| Key | Meaning |
| --- | --- |
| `uptime_s`, `tx_airtime_s`, `rx_airtime_s`, `packets_*`, `receive_errors` | since the radio booted; `tx_airtime_s` counts everything the radio sent: messages, acknowledgements, adverts, repeats |
| `tx_airtime_1h_s` | the radio's time on air within the last hour (or within `tx_airtime_window_s`, while the gateway has watched for less than an hour; a restart of the radio is bridged): its real duty cycle, unlike the gateway's own estimate `airtime_1h_s` in `state` |
| `errors` | the radio's error flags: `queue_full`, `cad_timeout`, `start_rx_timeout` |
| `airtime_factor`, `duty_cycle_percent` | the radio's own transmit limit, `1 / (1 + factor)` ([protocol.md §7](protocol.md#7-radio-parameters-and-time-on-air)); `null` on firmware without `GET_TUNING_PARAMS` |
| `receive_errors` | `null` before firmware 1.18 |

## Activity counters: `counts`

Retained; what the gateway did since `since`, counted across its restarts in `state.json` (#170).
It goes out at the minute's tick when a counter changed, and with every document after a connect
to the broker. It holds no keys, names or texts, only how many.

```json
{"since": "2026-12-01T09:00:00+00:00", "received_direct": 12, "received_channel": 40,
 "sent_direct": 5, "sent_channel": 3, "commands": 2, "commands_refused": 0, "adverts": 310,
 "telemetry_answers": 96}
```

| Key | Counts |
| --- | --- |
| `since` | when the gateway began to count: its first start with the counters, or the first after `state.json` lost them |
| `received_direct`, `received_channel` | the messages from a contact and on a channel that the gateway published as `received` events; those left out (a channel not published, a sender's repeat, a flood held back) are not counted |
| `sent_direct`, `sent_channel` | the messages the radio sent, each once at its first attempt; a repeat is not counted again, and whether a message arrived is in `delivery` |
| `commands` | the commands accepted, each a `command` event |
| `commands_refused` | the commands refused, each an entry in `refused_commands` |
| `adverts` | the adverts the radio reported, of contacts and of other nodes |
| `telemetry_answers` | the answers to the gateway's telemetry requests |

The counters only grow, by whole numbers from 0, and are never reset by the gateway. A value
smaller than before is a new start, after `state.json` was lost or replaced; a front end that
keeps statistics takes it as one (Home Assistant's `total_increasing`). The counts of a day are
the difference of two values. What the radio holds while the gateway is stopped is counted when
the gateway fetches it.

## Update: `update`

Retained; what the daily update check found
([ADR 0039](decisions/0039-the-daily-update-check-and-the-update-entity.md)). The check runs in a
unit of its own and writes `update/` in the state directory; the gateway reads that at its start
and each hour, and publishes the document at the minute's tick when it changed, and with every
document after a connect to the broker. The gateway itself fetches nothing. Home Assistant's
update entity *Gateway update* reads it. While `[updates] check` is `false` the gateway publishes
none, and clears the document an earlier run left.

```json
{"installed_version": "2.3.0a2", "latest_version": "2.3.0", "title": "meshcore-home-gateway",
 "release_url": "https://github.com/dkuenzel/meshcore-home-gateway/releases/tag/v2.3.0",
 "release_summary": "The update may ask about 1 new setting. Make the dashboard again after it.",
 "checked_at": "2026-12-21T04:12:09+00:00"}
```

| Key | Meaning |
| --- | --- |
| `installed_version` | the version that runs |
| `latest_version` | the newest release the check found, when it comes after the installed version; a pre-release only while a pre-release is installed. Otherwise the installed version: no update. Also before a first check ([configuration](configuration.md#updates)) |
| `title` | `meshcore-home-gateway` |
| `release_url` | the release page of `latest_version`, made from the version, never taken from what the check fetched |
| `release_summary` | `null` without an update; else at most 255 characters in `[homeassistant] language`: first, when a version after the installed one fixed a security problem, that it fixes one; how many new settings the update's review may ask about, those the release brings after the installed version (a recommendation the configuration follows or kept is not asked; the review may also ask again about an earlier recommendation the configuration differs from, which the count leaves out), with a topic ACL on the broker, the new lines Home Assistant's broker user needs (`meshcore-home-gateway broker acl`), the radio's firmware when the release is not tested with its code and takes no contact requests from it (with `[contacts] manage` on and `[radio.profile] manage` not `always`), and the dashboard to make again, with the Home Assistant it needs when that is newer than the installed version's. A sentence that does not fit is left out whole, with those after it |
| `checked_at` | when a check last succeeded: when what the document shows was learned; `null` before a first success |

A failed check keeps the release it found last; the check's own journal says why it failed
(`journalctl -u meshcore-home-gateway-update-check`). When no check succeeds for 72 hours of the
gateway running, the finding `update_check_failing` says so ([findings](#findings-findings)).

## Findings: `findings`

Retained; what is easily missed, as codes, each saying where to fix it
([ADR 0040](decisions/0040-findings-as-codes-where-the-household-is.md)). The same checks as
`meshcore-home-gateway doctor`, which prints them in the command line's language; a front end
words each code in its own. `doctor` runs the checks itself, except those only the running
service can make (`radio_replugged`, `radio_download_mode`, `update_waits_for_restart`,
`update_check_failing`, `radio_key_changed`), which it reads from this document. The
configuration's findings are found at the start, the host's and the update check's at the start
and then hourly, the radio's with each `state` document, a new radio key at each connect to the
radio; the document goes out when it changed, and with every document after a connect to the
broker. `doctor` alone checks what needs a login of its own: whether the broker takes clients
without a user name.

```json
{"checked_at": "2026-12-03T09:00:00+00:00", "total": 1, "truncated": false,
 "findings": [{"code": "updates_off", "level": "warning", "where": "host",
               "since": "2026-12-03T09:00:00+00:00",
               "values": {"setting": "APT::Periodic::Unattended-Upgrade"}}]}
```

| Key | Meaning |
| --- | --- |
| `checked_at` | when the host was last checked |
| `total` | how many findings there are; `findings` lists at most 32, within 15 KiB, the problems first, and `truncated` is `true` when it lists fewer |
| `findings[].code` | what was found (below); a code keeps its meaning within a major version, and new ones come |
| `findings[].level` | `warning` or `problem` |
| `findings[].where` | where to fix it, so that the household knows whom to ask: `gateway` (its configuration, `config review` or `config.toml` and a restart), `installer` (the installer on the Proxmox host: `--update`, `--reconfigure`), `host` (the container's system, also a restart of the gateway or of the container), `radio` (the radio itself: its firmware, its reset button) or `meshcore_app` (a companion's app) |
| `findings[].since` | when this run of the gateway first found it; a number it names may change meanwhile |
| `findings[].values` | only what the code's text names, never more of a key than its first 12 digits, no password, host or address |

| Code | Where | Values | Found |
| --- | --- | --- | --- |
| `codes_ignored` | gateway | `key` | a code secret of a key that is no command sender ([commands](configuration.md#commands)) |
| `sender_without_code` | gateway | `key` | a command sender without a code secret while one is ignored |
| `protected_look_alike` | gateway | `key` | two protected contacts with the same first 6 bytes |
| `alias_pair` | gateway | `aliases` | target aliases that differ only in `-` and `_` |
| `homie_device_name` | gateway | `node_id` | a node ID with `_` while Homie is on |
| `mqtt_without_user` | gateway | | a broker connection without a user name |
| `mqtt_without_tls` | gateway | | a broker connection without TLS to another host |
| `log_level_debug` | gateway | | `log_level = "debug"` |
| `radio_over_tcp` | gateway | | a radio over TCP, which has no authentication |
| `update_waits_for_restart` | host | | an update replaced what the service loaded; it restarts by itself once nothing is on its way |
| `updates_not_installed` | installer | | unattended-upgrades is not installed: `--update` installs it |
| `disk_low` | host | `free_mb` | less than 100 MB free where the state is kept (a problem) |
| `updates_off` | host | `setting` | apt's setting that keeps the security updates from being installed |
| `updates_unknown` | host | | apt's settings could not be read |
| `reboot_required` | host | | an update waits for a restart of the container |
| `update_check_failing` | host | `error` | while `[updates] check` is `true`: no daily update check succeeded within 72 hours of the gateway running, counted from its start or the last success, whichever is later; `error` is the last check's code (`network`, `http_403`, `invalid`, …), or `not_run` when the last check did not fail, as when its timer never fires |
| `radio_untested_firmware` | radio | `firmware` | firmware the gateway is not tested with: it takes no contact requests |
| `radio_clock_ahead`, `radio_clock_behind` | radio | `seconds` | the radio's clock more than 60 s off the host's |
| `radio_link_contested` | radio | | another client took the radio's TCP link in the last hour |
| `radio_replugged` | host | | the radio was plugged in again and got another device number, which the container gets when it starts again (a problem) |
| `radio_download_mode` | radio | | an ESP32 radio restarted into its download mode and waits for a firmware upload, until it answers again (a problem) |
| `radio_key_changed` | meshcore_app | `key` | the radio has another key than at its last connect, `key` its first 12 digits: a factory reset, a replaced radio, or a host that poses as the radio over TCP. The household's companions know the old key: each adds this home again during *Enrolling* ([below](#after-a-new-name-after-a-new-key)). No advert announces the new key by itself. Until a window of *Enrolling* opens, at most 7 days from the change, also across a restart |

## Contacts: `contacts` and `contacts/<key>`

The radio's contact table, as the gateway last read it: an index, and one document per contact
([ADR 0017](decisions/0017-contacts-on-the-radio-each-with-its-own-device.md)). Subscribe to
`contacts/+` for all contacts. When a contact leaves the table, its topic is cleared with an
empty retained message, also if that happened while the gateway was stopped.

```json
{"total": 2, "max": 350, "manage": true, "manage_reason": null, "remote_cli": [],
 "remote_cli_total": 0,
 "advert_position": [], "advert_position_total": 0, "advert_carries_position": [],
 "advert_carries_position_total": 0, "advert_carries_position_recent": [],
 "advert_carries_position_recent_total": 0, "telemetry_excluded": ["c3d4…"],
 "telemetry_excluded_total": 1, "truncated": false,
 "contacts": [{"key": "a1b2…", "name": "Alice", "type": "chat",
               "heard_at": "2026-10-18T09:00:02+00:00", "protected": true}]}
```

The index lists the contacts most recently heard first, up to 32 KiB. `max` is the radio's table
size; `manage` whether the gateway takes add and remove requests: `[contacts] manage`, and,
once the radio is known, firmware the gateway is tested with or `radio.profile.manage = "always"`.
`manage_reason` says why a request sent now would be refused, `null` while they are taken:
`management_off`, `no_radio` (the radio is not connected; `manage` keeps its value meanwhile)
or `untested_firmware` (a remove with `forget` of a former contact is taken still), the reasons of [the request's result](#managing-contacts-add_contact-and-contactskeyremove);
Home Assistant shows it as an attribute of *Contacts*. `remote_cli` lists (up to 16) contacts that may run the radio's command line over the air
(flag 0x10; the gateway never sets it, remove such contacts), `advert_position` companions whose
record on the radio holds a position from their adverts. `advert_carries_position` lists (up to
16, sorted) the companions not excluded from telemetry whose `advert_carries_position` is `true`:
the household's companions whose adverts carry their position, which everyone in range can read;
`advert_carries_position_total` counts them all. `advert_carries_position_recent` lists (up to
16, sorted) those of them that are `recent` (heard within the last day, [presence](#presence)),
whose broadcast position matters now; `advert_carries_position_recent_total` counts them all.
`telemetry_excluded` lists (up to 16, sorted) the
keys excluded from telemetry, also those not on the radio, and with `[telemetry] ask =
"household"` the contacts not included; `telemetry_excluded_total` counts them
all ([excluding](#excluding-a-contact-from-telemetry-contactskeytelemetry)).

```json
{"key": "a1b2…", "prefix": "a1b2c3d4e5f6", "name": "Alice", "type": "chat",
 "flags": ["favourite"], "favourite": true, "remote_cli": false, "protected": true,
 "removable": false, "verified": true, "path_known": true, "path_hops": 2, "last_advert_at": "2026-10-18T08:55:00+00:00",
 "first_heard_at": "2026-10-11T18:00:00+00:00", "heard_at": "2026-10-18T09:00:02+00:00",
 "heard_via": "message", "hops": 2, "snr_db": 7.25, "rssi_dbm": null,
 "presence": "heard", "recent": true,
 "latitude": 53.55, "longitude": 9.99, "altitude_m": 12.0,
 "position_at": "2026-10-18T08:40:05+00:00", "position_source": "telemetry",
 "position_accuracy_m": 15, "position_received_at": "2026-10-18T09:00:05+00:00",
 "position_state": "current", "position_reported_at": "2026-10-18T09:00:05+00:00",
 "advert_heard_at": "2026-10-18T08:55:01+00:00",
 "motion": "resting", "motion_since": "2026-10-18T08:40:12+00:00",
 "advert_position": false, "advert_carries_position": false,
 "advert_checked_at": "2026-10-18T08:55:00+00:00", "telemetry_state": "answering",
 "telemetry_excluded": false,
 "telemetry_current": true, "position_current": true, "readings_at": "2026-10-18T09:00:05+00:00",
 "battery_v": 4.12, "mcu_temperature_c": 23.4,
 "readings": {"ch2_temperature_c": 21.3, "ch2_humidity_percent": 55.5,
              "ch2_barometric_pressure_hpa": 1013.2, "ch2_altitude_m": 120.0}}
```

| Key | Meaning |
| --- | --- |
| `type` | `chat` (a companion: someone's radio), `repeater`, `room`, `sensor` |
| `flags` | `favourite`, `telemetry_base`, `telemetry_location`, `telemetry_environment` (what this contact may request from the gateway's radio), `remote_cli`; unknown bits as one hex value |
| `protected` | a configured contact target or command sender ([ADR 0017](decisions/0017-contacts-on-the-radio-each-with-its-own-device.md)) |
| `removable` | a remove request would be taken: `manage` of the index, and this contact is not protected |
| `verified` | the radio holds the time of a signed advert of this key, so name and type are the key holder's own: a node the gateway heard advertising is `true` at once; one it had not heard (added from a link, a card or a bare key) is `false` until its first advert |
| `path_known`, `path_hops` | whether the radio has a direct path, and its repeaters; without one it floods. After a path reset (a message's flood fallback) `false` at once |
| `last_advert_at` | the contact's clock at its newest advert |
| `heard_at`, `heard_via`, `hops`, `snr_db`, `rssi_dbm` | when and how the gateway last heard from it (`advert`, `message`, `telemetry`, `path`: a path it sent, not the path of the gateway's own flood): its telemetry answers move `heard_at` at most once an hour, and once it is no longer `heard` ([presence](#presence)) `heard_at` catches up to its last report; `hops`, `snr_db` and `rssi_dbm` are those of its last advert or message (an answer or a path reports none), `hops` `null` for a direct route, `rssi_dbm` only from adverts. For an advert, while the radio's receive delay is 0 (its default), they come only from its own log, all three `null` without it; with a delay above 0, or one the radio does not report, from a log of its key within 10 s ([design §6.6](design.md#66-observer-documents-and-history)) |
| `presence` | whether the gateway heard from it lately: `heard`, `quiet`, `long_quiet` or `never` ([presence](#presence)); `null` in a document of an earlier version |
| `recent` | heard within the last day, the telemetry day, whether it is asked or not; `null` in a document of an earlier version |
| `latitude`, `longitude`, `altitude_m`, `position_at`, `position_source` | its newest known position: from its adverts (`advert`) while the radio's record holds one and its last checked advert, if any, carried one (`null` after a checked advert without one, unless telemetry gives one; before a first check, and for repeaters, room servers and sensors, which are not checked, the record's position), or reported by itself (`telemetry`). `position_at` is when the position last changed (for telemetry: a move the movement rule published, beyond `[telemetry] rest_radius_m` and confirmed by the next answer, then each fix of the trip, [ADR 0035](decisions/0035-the-companion-state-model.md); from adverts: at a run's first table read, at an exclusion that drops one from telemetry, and when a checked advert brings it back after one without, the time of the newest advert; the time of the table read when it replaces one from telemetry, or appears or moves while the last check carries or before a first check), never when the companion took it: a position in an advert or an answer can be one the companion saved long ago, and neither carries the fix's age. A position from telemetry expires (`position_current`); the document keeps it. A latitude outside ±90° or a longitude outside ±180°, which the firmware passes on unchecked, is no position from either source |
| `position_accuracy_m` | 15 for a position from telemetry (the 0.0001° cell it is sent in, and the receiver's own error), else `null` |
| `position_received_at` | the newest telemetry answer that carried a position (also when it did not move); after a restart from the saved schedule (`null` if the clock went back meanwhile) |
| `position_state` | whether the gateway still stands behind the position ([positions](#positions)): `current`, `ageing`, `last_known`, `fixed`, or `null` (none, withdrawn, past the horizon); `null` in a document of an earlier version too |
| `position_reported_at` | when the contact last reported the position, on the gateway's clock: `position_received_at` for one from telemetry, `advert_heard_at` for one from adverts; where that is `null`, `position_at` |
| `advert_heard_at` | the gateway's time of the newest advert it heard from the contact, for every contact type and whatever the position's source; kept across a restart (saved as its age with the companions' ages); `null` before an advert is heard, and after a restart while the clock is behind the time of the save |
| `motion`, `motion_since` | while the position is from telemetry: `resting` or `moving`, by the movement rule ([ADR 0035](decisions/0035-the-companion-state-model.md); `[telemetry] rest_radius_m`), and since when; a fix beyond the radius that the next answer has not confirmed yet counts as `resting`, and the minutes after a trip, while the requests slow down again, as `moving`. `null` for a position from adverts or none, before the first fix, and in a document of an earlier version. A later value is a compatible addition |
| `advert_position` | the radio's record of the contact holds a position from one of its adverts (within ±90° and ±180°: the gateway takes any other pair for none). The radio keeps it after the contact stops sharing, until an advert with another one; an advert that shares 0, 0 (a companion that never had a position) clears it, and a contact just added by the gateway has none until its next advert. Whether the newest advert carries one is `advert_carries_position` |
| `advert_carries_position` | for a companion: its newest advert carries its position (flag 0x10, also 0, 0 from a companion that never had one), which everyone in range can read, as the gateway checked it ([ADR 0025](decisions/0025-positions-in-adverts-checked-from-the-packet-log.md)). While its newest advert is not checked (before the first check, or an advert the gateway missed: `advert_checked_at` is `null` or older than `last_advert_at`), the last check's flag, or `true` when the radio's record holds a position from an earlier advert: it errs to warn. `null` for repeaters, room servers and sensors, which share theirs by design |
| `advert_checked_at` | the contact's clock at the newest advert the gateway checked (for a companion it added after hearing it: that advert); `null` before a check, and for repeaters, room servers and sensors. Older than `last_advert_at` when a newer advert could not be checked (its report or log lost, or the gateway stopped) |
| `telemetry_state` | its telemetry state ([below](#telemetry-states)); `null` for a repeater or room server, which are never asked, and for a sensor unless `[telemetry] ask_types` names sensors |
| `telemetry_excluded` | it is not asked for telemetry: the household excluded it, or with `[telemetry] ask = "household"` did not include it ([excluding](#excluding-a-contact-from-telemetry-contactskeytelemetry)); `false` for other types |
| `telemetry_current` | its answers are current: `telemetry_state` is `answering` or `no_position`; `null` for other types |
| `position_current` | a position from telemetry that is current (`telemetry_state` `answering`); `false`: from telemetry, no longer confirmed; `null`: no position, or one from adverts, whose currency `position_state` tells; a checked advert without a position ends one from adverts |
| `readings_at` | the gateway's time of the answer that the next three keys come from (never the companion's); after a restart the newest answer the history kept, unless telemetry is on and its saved schedule knows a later one the history missed, does not know it ([positions](#positions)), or cannot date it after the clock went back while the gateway was stopped (then `null`, and no values) |
| `battery_v` | its battery: the answer's first value if it is the channel 1 voltage; the companion truncates it to 0.01 V (4.20 V reads 4.19) |
| `mcu_temperature_c` | its processor's temperature: the answer's last value if it is a channel 1 temperature (on a board without a processor sensor, a channel 1 sensor that comes last is named so) |
| `readings` | the answer's other values by [key](#reading-keys), in the answer's order; `{}` without; a key the newest answer lacks is absent. Bounded by the answer, so without `total` |

The values stay when the answers are no longer current (the two `_current` keys say so), and are
cleared when the contact is excluded.

### Telemetry states

`telemetry_state`, the first that applies from the top (Home Assistant lists them as `waiting`,
`answering`, `no_position`, `away`, `no_answer`, `no_path`, `look_alike`, `excluded`, `off`):

| State | Meaning |
| --- | --- |
| `excluded` | the household excluded it, or with `ask = "household"` did not include it |
| `off` | telemetry is off in the configuration |
| `look_alike` | another contact or the radio itself has its first 6 key bytes, so an answer could not be told apart: it is not asked |
| `answering` | its answers are current and carry a position (or one did within the last hour) |
| `no_position` | its answers are current, without a position: no GPS, GPS off, no fix, or location not allowed |
| `away` | it answered within the day, not lately: out of range, switched off, or not asked meanwhile (telemetry paused, the radio away, no path) |
| `no_path` | not asked: the radio has no path to it, and the gateway floods only a companion heard within 30 minutes; a message from it or its advert brings it back |
| `no_answer` | asked, no answer within a day: it does not allow the gateway, does not have it as a contact, or is out of range (the gateway cannot tell which) |
| `waiting` | not asked yet, or not since its last answer more than a day ago |

Answers are current while at most one request in a row went unanswered and the last answer is at
most an hour old, or three of the contact's intervals if that is longer
([ADR 0024](decisions/0024-telemetry-values-in-home-assistant-expire.md)). The position counts
while the answers are current and the newest answer, or one within the last hour, carried one. A
restart of the gateway changes no state: the schedule is saved with how long ago each answer came.
When the radio does not come back after a restart, a companion's answers and its position still
expire at their bound: the gateway keeps the last document of each companion whose answers are
current and publishes it again with its new state, within a minute of the bound. It keeps that
document in its latest state until the radio's table is read again, also across further
restarts; an exclusion or inclusion meanwhile changes it too.

### Presence

`presence` says whether the gateway heard from a contact lately, the same for every contact of
the radio ([ADR 0035](decisions/0035-the-companion-state-model.md)). Every report counts: an
advert, a message, a telemetry answer (with or without a position), and a path the contact sent
(not the path of the gateway's own flood). Its silence is the time since its last report while
the radio was connected: time with the gateway stopped or the radio away is no silence, as the
gateway heard nothing then.

| Value | Meaning |
| --- | --- |
| `heard` | silent for less than W, and, while the gateway asks it for telemetry, fewer than two requests in a row unanswered since its last report. For a contact the gateway asks, W is the bound of its answers, the longer of an hour and three of its intervals; for any other contact a day |
| `quiet` | not `heard`, silent for less than a day if the gateway asks it, else for less than 7 days |
| `long_quiet` | silent for longer |
| `never` | no report since it became a contact |

A contact counts as asked while the gateway asks it now: not while telemetry is off or paused,
and not while it is excluded or a look-alike. `recent` is `true` while the contact is silent for
less than a day, whether it is asked or not: a companion the gateway asks is `quiet` from W on and
still `recent` until the day is over.

A restart changes nothing: the gateway saves each contact's silence and its unanswered requests
in the state file (no time, no position). At the first start of a version with presence, and
for a contact that has no saved silence (one added while the gateway was stopped), the last
report is the newest the gateway kept: when it last heard the contact (the history), its last
telemetry answer (the saved schedule), and the time of its newest advert on the radio, unless
that lies in the future. Its silence counts to the last stop of the gateway, or, without a saved
stop, to the start. An advert of a contact with a saved silence that came while the gateway was
stopped is a report too.

### Positions

`position_state` says whether the gateway still stands behind a contact's position
([ADR 0035](decisions/0035-the-companion-state-model.md)); `position_reported_at` says when the
contact last reported it.

| Value | Meaning |
| --- | --- |
| `current` | from telemetry: its answers are current ([telemetry states](#telemetry-states), `answering`) and a fix came within two of its intervals; from a companion's adverts: reported less than an hour ago |
| `ageing` | from telemetry: its answers are still current, but no fix came for two of its intervals or longer |
| `last_known` | not current any more because the reports stopped (two requests unanswered, the bound of its answers, telemetry paused, the radio away, its advert over an hour old), and reported less than the horizon ago: `[telemetry] last_known_days`, 7 by default, with the history on at most its `positions_days` ([configuration.md](configuration.md#telemetry)) |
| `fixed` | the position in the adverts of a repeater, room server or sensor: a site, which does not expire |
| `null` | no position; withdrawn: a checked advert without one, answers without one for over an hour (`no_position`), an exclusion, telemetry off in the configuration; or past the horizon |

The coordinate keys keep their rule: the document still carries a position from telemetry that
expired, in `last_known` and past the horizon, as before 2.3. Every front end follows
`position_state`: Home Assistant's tracker is available while it is `current`, `ageing` or
`fixed`, and *Last known position* shows the position while it is `last_known`.

With telemetry on, a start of the gateway takes a position from telemetry from the history only
for a contact whose saved schedule knows its newest answer with a position, and readings only
for one whose newest answer it knows, and neither from before the schedule last forgot the
contact's answers (an exclusion, an inclusion, a removal and an add). So values that an
exclusion or a removal withdrew do not come back until an answer brings new ones. Fewer values,
never more: a start that cannot use the saved schedule, or whose schedule dropped the contact
after a day as no candidate, takes neither, nor does a start after the clock went back while the
gateway was stopped, when no answer can be dated. With telemetry off the start still takes them
as before (#292); their `position_state` is `null` then.

### Reading keys

`ch<channel>_<type>[_<n>][_<unit>]`, such as `ch2_temperature_c`: the channel (1 to 255), the
type's name in the CayenneLPP library, `_<n>` from 2 for a further reading of that channel and type
in one answer (counted without battery and MCU temperature: `ch1_temperature_2_c`), and the unit.
Channel 1 holds the companion's own readings; channels 2 and up the sensors it found at boot, in
that order, so a sensor missing at one boot moves the later ones and the old key goes absent. The
values are the integers sent divided as the type says, never rounded again.

| LPP type | `<type>` | Unit suffix |
| --- | --- | --- |
| 116 | `voltage` | `_v` |
| 117 | `current` | `_a` |
| 128 | `power` | `_w` |
| 103 | `temperature` | `_c` |
| 104 | `humidity` | `_percent` |
| 115 | `barometric_pressure` | `_hpa` |
| 121 | `altitude` | `_m` |
| 101 | `luminosity` | none: lux on most boards, 0–100 % on the T1000-E, which the gateway cannot tell apart |
| 100 | `generic` | none |
| 2 | `analog_input` | none |
| 120 | `percentage` | `_percent` |
| 118 | `frequency` | `_hz` |
| 130 | `distance` | `_m` |

GPS is the position, never a reading; other types are not published.
## Nodes heard: `nodes`

Nodes the radio heard advertising but did not add (it adds contacts only on request), most
recently heard first: the last 50 of the last 7 days, at most 15 KiB. A contact that leaves the
table is listed again while it counts as heard (among the last 50, within 7 days), so it can be
added back. **No positions**: the gateway does not keep where strangers are, only whether a
node's newest advert carries one (`shares_position`). When 50 are listed,
a node heard once makes room before one heard again (a newer advert, or a former contact), so a
flood of adverts with invented keys does not push out the nodes the household knows. The
document goes out at once when a contact joins or leaves the table; while only heard nodes
change, at most every 30 seconds (up to a minute later than the advert).

```json
{"total": 1, "truncated": false, "look_alike": [], "look_alike_total": 0,
 "name_taken": [], "name_taken_total": 0,
 "nodes": [{"key": "c3d4…", "prefix": "c3d4e5f6a7b8", "name": "Hilltop", "type": "repeater",
            "first_heard_at": "2026-10-17T20:00:00+00:00", "look_alike": false,
            "name_taken": false, "heard_at": "2026-10-18T09:00:00+00:00", "heard_via": "advert",
            "hops": 3, "snr_db": 5.5, "rssi_dbm": -95, "adverts_7d": 4,
            "shares_position": false}]}
```

`look_alike` marks a node whose 6-byte prefix another node has: a contact, a protected key or
another heard node. The radio names a node by that prefix in messages and sends, so it could not
tell them apart ([ADR 0009](decisions/0009-inbound-commands-from-allowlisted-contacts.md)): a
look-alike of a contact or a protected key is refused; of two heard nodes with one prefix, the one
added first keeps it and the other is refused from then on, so compare the full key with the
node's own screen before adding a flagged one. The top-level list names up to 16 of them,
`look_alike_total` counts them all. An older advert of a heard node does not replace the record
of its newest one, also not after a restart.

`name_taken` marks a node whose name a contact has, a name the gateway goes by (its device in
Home Assistant, its radio's name when `[radio.profile] name` sets it) or another heard node, as a
person reads names: compared by Unicode's skeleton of look-alikes (UTS #39), with letters of
other scripts that look Latin taken as those, also with their marks, digits for letters and a
capital I for an l, then after compatibility normalisation (NFKD) and case folding, characters
drawn as nothing left out (Unicode's default ignorable characters of any category, such as
variation selectors and Hangul fillers, and every format character), the braille blank as a
space. A combining mark that shows, such as an accent, makes another name. A name of characters
drawn as nothing alone, such as one Hangul filler or a braille blank, is no name, as one of
format characters or spaces alone is (#89). Anyone can name a node anything: a stranger may pass
for a member of the household. The top-level list names up to 16 of them, `name_taken_total`
counts them all, also with `heard_nodes = "keys"` or `"off"`.

`hops`, `snr_db` and `rssi_dbm` come from the radio's packet log of the advert: while its receive
delay is 0, only from the advert's own log, `null` without it; with a delay above 0, or one the
radio does not report, from a log of its key within 10 s. That log is not authenticated, so treat
them as a hint.

`adverts_7d` counts the node's adverts the gateway heard on the last 7 days, today's included
(days in UTC): each advert once, by the time it carries, so a copy or a replayed older one is not
counted again. The history keeps the counts per day, and the oldest day leaves at the turn of a
day, also without an advert. `shares_position` says whether the node's newest advert carries a
position, which every radio in range can read: `true` or `false`, never where; an advert with
0, 0 carries none. Both are `null` until the gateway counts an advert of the node: one kept by a
version before 2.3, and a former contact (#173,
[ADR 0032](decisions/0032-heard-nodes-kept-with-name-signal-and-time-by-default.md)).

The nodes are other people's radios ([What the gateway keeps](privacy.md)). By default
(`[contacts] heard_nodes = "full"`, since 2.2) each entry is filled, as in the example; a node
kept while `"keys"` was set has an empty `name` and no signal until its next advert. With
`"keys"` each entry has its key, prefix, type, `look_alike` and `name_taken` only: `name`,
`first_heard_at`, `heard_at`, `heard_via`, `hops`, `snr_db`, `rssi_dbm`, `adverts_7d` and
`shares_position` are `null`. With
`"off"`, `total` is 0 and `nodes` empty; `look_alike` and `look_alike_total` still name the
look-alikes, and `name_taken` and `name_taken_total` the heard nodes whose name is taken
([configuration](configuration.md#contacts)).

## History: `history`

The latest messages in and out (up to 50), newest first. The whole document stays within 15 KiB. The
bound counts the bytes as published, in which a control character takes 6 (`\u0001`): a few long
texts from senders whose names and texts are full of them leave about 10 messages in the document,
long plain ones about 30. The database keeps each of them (`history export`, #114). They are kept in
the gateway's history database, so they survive a restart
([ADR 0016](decisions/0016-history-in-a-local-sqlite-database.md),
[configuration](configuration.md)).

```json
{"total": 2, "truncated": false,
 "messages": [{"at": "2026-10-18T09:01:00+00:00", "direction": "out", "kind": "contact",
               "contact_key": "a1b2…", "channel_index": null, "name": "Alice",
               "text": "Back soon", "state": "confirmed", "hops": null, "snr_db": null,
               "target": "alice", "id": "1a2b3c4d", "queued_at": "2026-10-18T09:00:57+00:00",
               "suspect": false, "reason": null, "nonce": false},
              {"at": "2026-10-18T09:00:02+00:00", "direction": "in", "kind": "channel",
               "contact_key": null, "channel_index": 0, "name": "Carol", "text": "On my way",
               "state": null, "hops": 1, "snr_db": 6.25,
               "target": "family", "id": null, "queued_at": null, "suspect": null,
               "reason": null, "nonce": null}]}
```

`at` is the gateway's clock: for an incoming message when it took the message from the radio,
for an outgoing one when it became final. The radio does not say when it received a message
([protocol.md](protocol.md#3-responses)), so the messages that waited in the radio while
the gateway was away share the time of the connect (#113). Of two with the same `at`, the one
listed first came later: to list them oldest first, reverse the list, then sort it by `at` with a
stable sort; or use the list's order. After the host's clock went back, a later message can have
an earlier `at` and is listed below the earlier one.

`name` is the sender's contact name, for channels the **claimed** name from the text; for outgoing
messages the recipient. `state` is the final delivery state of an outgoing message (`confirmed`,
`failed`, `expired`, or `sent` for a channel). Requests refused at once (`rejected`, `duplicate`)
are not in the history. Of the messages received on channels, the document has only those of the
channels that are published (`[messages] publish_channels`, `ignore_channels`), also when the
history database still holds others, and then shows the newest of the rest (#103); with
`publish_channels = "targets"` every start deletes those from the history database for good, and the
log says how many (#136). The gateway's own messages to a channel target stay in both, also when
that channel is ignored.

Since 2.1 every entry also has these keys, `null` when they do not apply or are not known (a
message from an earlier version):

| Key | Meaning |
| --- | --- |
| `target` | incoming: the target it came through, as `received` names it: the first target of its channel, or the contact target of its sender; `null` for a sender that is no target. Outgoing: the target it went to; `null` for a message sent through `contacts/<key>/send`, whose key is `contact_key` |
| `id` | outgoing: the `id` of its delivery events |
| `queued_at` | outgoing: when the gateway accepted the request, also for a message kept across a stop; `at` is when it became final |
| `suspect` | outgoing, `confirmed`: the acknowledgement came sooner than the path allows, as in its delivery event ([what `confirmed` proves](#what-confirmed-proves)) |
| `reason` | outgoing, `failed` or `expired`: why, as in its delivery event |

Since 2.2 every entry also has `nonce`, after the others (#142):

| Key | Meaning |
| --- | --- |
| `nonce` | outgoing: `true` when the gateway ended `text` with the random suffix of `[messages] confirm_nonce` (` #` and 8 hex digits), `false` when it did not: a channel message, a direct message sent while the setting was off, or a household's own text that only ends like a suffix. It says how the message was sent, also for one kept across a stop that changed the setting, not what the setting is now. `null` for an incoming message, and for an outgoing one that an earlier version kept: the gateway does not guess it from the text afterwards. To show a message without the suffix, cut it where `nonce` is `true` |

## Messages on their way: `pending`

The messages the gateway accepted that are not final yet, the oldest first: those in the queue
and the one being sent, which the `queue` of [`state`](#state-state) does not count (#112). So
there are at most `queue_size` + 1, more after a restart with a smaller `queue_size`. The
document goes out after the delivery steps of a moment, at every connect to the broker and after
the start, when the messages a stop kept are queued again. When a message becomes final,
`history` with it goes out before `pending` without it: a reader of both sees it in both for a
moment, never in neither, unless the broker delivers the two out of order (MQTT keeps the order
only within a topic). The whole document stays within 8 KiB: `total` counts every message,
`truncated` is `true` when the newest were left out.

```json
{"total": 2, "truncated": false,
 "messages": [{"id": "1a2b3c4d", "queued_at": "2026-10-18T09:00:57+00:00", "target": "alice",
               "kind": "contact", "contact_key": "a1b2…", "channel_index": null,
               "name": "Alice", "text": "Back soon", "step": "sent", "attempt": 1,
               "max_attempts": 3},
              {"id": "9f8e7d6c", "queued_at": "2026-10-18T09:01:10+00:00", "target": "family",
               "kind": "channel", "contact_key": null, "channel_index": 1, "name": "family",
               "text": "Dinner is ready", "step": "queued", "attempt": 0,
               "max_attempts": 1}]}
```

| Key | Meaning |
| --- | --- |
| `id` | the `id` of its delivery events, and of its entry in `history` once it is final |
| `queued_at` | when the gateway accepted the request, also for a message kept across a stop; `null` for one that 2.0 kept |
| `target` | the target it goes to; `null` for a message sent through `contacts/<key>/send`, whose key is `contact_key` |
| `kind`, `contact_key`, `channel_index`, `name` | as in `history`: `name` is the contact's name, else the target's alias |
| `text` | as it is sent, with the target's prefix and suffix, but without the random suffix of `confirm_nonce`: that one only the final delivery event and `history` show ([what `confirmed` proves](#what-confirmed-proves)) |
| `step` | its latest delivery event: `queued` (not sent yet; again after a restart that kept it) or `sent` (an attempt went out; it waits for the acknowledgement or its next attempt, also while an alert goes first) |
| `attempt`, `max_attempts` | the transmissions so far, and how many it may take: `max_attempts` for a direct message, 1 for a channel |

A message waits for the radio and for airtime only while it is `queued`: one that has been
`queued` for more than a minute is stuck behind the radio or the airtime budget. A `sent` one
may wait up to a minute for each acknowledgement.

## Drafts of Home Assistant's chats: `homeassistant/draft/<kind>/<chat>`

Since 2.1 the gateway holds a draft for each chat of Home Assistant's dashboard: write first, then
send ([home-assistant.md](home-assistant.md#entities)). A chat is a target that is not in
`hidden_targets` (`<kind>` `target`, `<chat>` its alias) or a companion whose device has the draft
(`contact`, its key). A contact target's key has no chat of its own, hidden or not: its chat is
the target's, with the target's prefix, suffix and priority.

The draft is retained on `homeassistant/draft/<kind>/<chat>` as `{"text": "…"}`: one key, always a
string, `""` when there is none. The gateway holds it in memory only:

* After a start every draft is empty. A draft is published again, as held, at every connect to
  the broker and after the gateway's discovery that follows Home Assistant's birth message: at
  most once every 30 seconds, however many birth messages come.
* A draft unchanged for 15 minutes is emptied.
* A clean stop publishes `{"text": ""}` for every draft that is not empty, so that no unsent text
  stays retained on the broker, or in its persistence file, while the gateway is away.
* A chat that goes (a contact removed from the radio, its device deleted in Home Assistant) has
  its topic cleared with an empty retained message, after its device is gone.
* At a connect the gateway clears a retained draft of no chat it has, at most one a second, and it
  undoes what another client writes on a draft topic, as on its documents
  ([securing the broker](#securing-the-broker)).

Requests go to `homeassistant/draft/<kind>/<chat>/request`:

| Payload | What the gateway does |
| --- | --- |
| `{"text": "…"}` | The text becomes the draft and is published back as it was written, whatever `clean_received` says, since it is Home Assistant's own text and not text from the mesh ([ADR 0034](decisions/0034-untrusted-text-from-the-mesh.md#amendments)): at once, then at most once every 0.2 seconds per chat, the last text of a burst after the pause. |
| `{"send": true}` | The draft is sent as a request on `send/<alias>` or `contacts/<key>/send` would be, with the same checks, queue, history and `delivery` events. When it is `queued`, the draft is emptied at once. When it is `rejected` or a `duplicate`, the draft stays, to be changed. |

Home Assistant publishes both at QoS 0 on that one topic, so the broker keeps their order, and a
*Send* pressed while Home Assistant's link to the broker is down is lost rather than sent after
the reconnect. The gateway handles them in that order, with no wait: a press sends the text stored
just before it.

* A press on an empty or blank draft ends `rejected` with reason `empty`, as an empty text on
  `send/<alias>` does. Only a press within 2 seconds after a queued press of the same chat, the
  second tap of a double tap, ends without an event: the first press's events are its outcome.
* A request that is not exactly one of the two forms, that is not UTF-8 or larger than 1984 bytes
  (room for `max` characters written as escapes, as Home Assistant's `tojson` does), whose text
  holds a lone surrogate (such as the escape `\ud800`, which no UTF-8 text holds), or whose text
  is longer than the chat's `max` is ignored, and the draft is published again.
* A retained request is a left-over and is ignored without an event. So is a request for a chat
  the gateway does not have: a hidden target, or a contact target's key.

`max` is the room of a text to the chat in bytes, as Home Assistant's text entity announces it:
160 bytes, less the target's prefix and suffix, less 10 for a direct message with
`confirm_nonce`, and less the radio's name and `: ` for a channel (158 while the radio's name is
not known). Home Assistant counts characters, its text field UTF-16 units and the radio bytes, so a
text with accents or emoji can be within `max` and still too long: `[messages] truncate` then cuts
it or refuses it, as for every request. When the radio's name lowers a chat's `max` below its
draft, the gateway cuts the draft to the new `max` and publishes it before the new discovery:
Home Assistant takes it under the old, larger `max`, and could not take a longer state with the
new one.

The drafts are Home Assistant's controls, as `homeassistant/show_hidden` is, not documents of
every front end ([ADR 0015](decisions/0015-provider-neutral-documents-on-the-bus.md),
[ADR 0031](decisions/0031-household-chat-problems-and-settings-on-the-generated-dashboard.md)): a
stored text ends in no event, its outcome is the draft published back.

## Contact and node events: `contact`, `node`

```json
{"event_type": "added", "key": "a1b2…", "prefix": "a1b2c3d4e5f6", "name": "Alice",
 "type": "chat", "request": null, "id": null, "reason": null, "forgotten": null}
{"event_type": "new", "key": "c3d4…", "prefix": "c3d4e5f6a7b8", "name": "Hilltop",
 "type": "repeater", "hops": 3, "snr_db": 5.5, "rssi_dbm": -95,
 "heard_at": "2026-10-18T09:00:00+00:00", "look_alike": false, "name_taken": false}
```

`contact` reports a contact that appeared in or left the radio's table (`added`, `removed`), and
the results of contact requests (`refused`, `failed`, and `added` or `removed` with `request` and
`id`; see [managing contacts](#managing-contacts-add_contact-and-contactskeyremove)), also of
telemetry requests (`excluded`, `included`, with `request: "telemetry"`; see
[excluding](#excluding-a-contact-from-telemetry-contactskeytelemetry)), and the inclusion of a
device the household adds while *Enrolling* is open (`included`, `refused` with `too_many`, or
`failed` with `state_unwritable`, with `request: "enrolling"` and the add's `id`; see
[the devices added during a window](#the-devices-added-during-a-window)). `removed` carries
`forgotten`: `true` when the gateway also forgot the contact, `false` otherwise; `forgotten`, an
event of its own, reports a former contact the gateway forgot on request (both
[ADR 0037](decisions/0037-forgetting-a-contact.md)); the other events carry `forgotten: null`.
After a
start of the gateway, it reports what changed while it was stopped: contacts that are new, and
contacts that are gone (`name` and `type` are then `null`). `hidden` and `shown` report a
contact device deleted in Home Assistant and shown again; the contact stays on the radio.
`position_in_advert` reports a companion not excluded from telemetry whose adverts carry its
position, which everyone in range can read, as the gateway checked it
([ADR 0025](decisions/0025-positions-in-adverts-checked-from-the-packet-log.md)): when its check
turns to carrying from not carrying or none (also its first check, and for 0, 0 from a companion
that never had a position), when it is added to the table with a check that carries (the gateway
heard that advert before the add), and when it is included in telemetry again while its check
carries. It comes after the contact's document and the index, with `request`, `id` and `reason`
`null`, and never carries a position. None for an excluded companion, for the radio's record
while the newest advert is not checked, for a further advert that still carries one, when it
stops, or at a restart. `position_cleared` reports that the gateway deleted the position the
radio's record of a companion kept from an older advert, once it checked that the newest advert
carries none ([ADR 0035](decisions/0035-the-companion-state-model.md#the-automatic-clear-184)):
after the table read that shows the record without it, with `request`, `id` and `reason` `null`,
and never with a coordinate. `node` reports a node heard for the first time
in 7 days; at most one event every 5 seconds on average, in bursts of up to 10, so a flood of
adverts with invented keys does not flood the bus. By default (`[contacts] heard_nodes = "full"`,
since 2.2) it is filled, as in the example; with `"keys"` its `name`, `hops`, `snr_db`,
`rssi_dbm` and `heard_at` are `null`; with `"off"` there is none.
`look_alike` and `name_taken` are as in [`nodes`](#nodes-heard-nodes).

## Managing contacts: `add_contact` and `contacts/<key>/remove`

Requests to change the radio's contact table ([ADR 0017](decisions/0017-contacts-on-the-radio-each-with-its-own-device.md),
on unless `[contacts] manage = false`). Requests must not be retained; one published while the
gateway is offline is lost (clean session), and a stop drops those still queued.

`add_contact` takes, as text, one of:

* a public key: 64 hex digits, in any case;
* a contact link: `meshcore://contact/add?public_key=…&name=…&type=…` (the MeshCore app's QR
  codes): exactly one `public_key`, at most one `name` and one `type` (1 companion, 2 repeater,
  3 room server, 4 sensor; without one a companion);
* a contact card: `meshcore://` and the hex of an advert packet, as the app exports a contact.

Invisible characters that a copy carries are dropped first: the soft hyphen, the zero-width space
(the dashboard breaks long words with it), direction marks and controls, the invisible operators
and the byte order mark. The joiners U+200C and U+200D stay, as part of a name.

`homeassistant/add_node` takes the label of a heard node, `<first 12 key digits>…<last 8> <name>`
(room servers and sensors with ` (room)` or ` (sensor)` added, and ` (name taken)` for a
[taken name](#nodes-heard-nodes); with `heard_nodes = "keys"`
without the name, with `"off"` none), as the select *Add heard node* of
Home Assistant offers it; the gateway resolves the digits among
the nodes it heard and the contacts (the name is not compared), and adds the node with its own
advert. It is subscribed only with Home Assistant's discovery on.

`contacts/<key>/remove` takes any payload; `<key>` is the full key in lower-case hex. Each
request may be a JSON object instead (its first character `{`): `{"contact": "…", "id": "…"}` and
`{"id": "…", "forget": true}`. The `id` (1 to 64 of `A-Z a-z 0-9 . _ : -`) comes back in the request's result;
without one the gateway makes one of 8 hex digits. `forget` (a remove only, `true` or `false`,
anything else is `invalid_request`) deletes what the gateway keeps of the contact once a table
read shows it gone ([forgetting a contact](#forgetting-a-contact)). Other keys are ignored.

A request is checked at once, in this order: size (1 KiB), UTF-8, the JSON envelope, retained,
the key, text or label, `[contacts] manage`, the gateway's own key, protected (remove), and a free
place in the queue (8 requests wait at most). Then one at a time: the radio must be connected and on
tested firmware (as the managed profile: `radio.profile.manage = "always"` allows any), a token
of the radio-work budget is taken (10 at once, then 1 a minute: every request that reaches the
radio reads its table), the table is read again if it changed, and the rules apply to it. A
remove with `forget` is checked for the firmware after that read, since forgetting a former
contact writes nothing to the radio. A request is written at most once and never repeated; then
the table is read back.

**Names.** A node the gateway heard advertising is added with its name, type and advert time as
the radio checked them (a later replay of an older advert is then dropped by the radio). A link
or card only claims name and type: they are written as given, the name as the gateway reads it
from the link or card (canonical, on one line, at most 31 bytes, whatever `clean_received`
says), the time as 0, and the node's first advert replaces them (`verified` turns `true`). A
contact card's signature is not checked. A bare key, or a claimed name drawn as nothing alone,
gets the key's first 12 digits.

**Results.** A request ends in one `contact` event (for the exceptions see below) that carries
`request` (`add`, `remove`), `id`, `key` (`null` if the request named no valid key), `prefix`, and
`name` and `type` as known. A name that only the request's link or card claims is given as it is
read, also when nothing was written. A bare key and a claim drawn as nothing alone have the name
`null` in every result but `added`, which names the record the table read shows.

| `event_type` | Meaning |
| --- | --- |
| `added`, `removed` | the table read shows the change: the request's result. The device, the documents and the recipient exist when it arrives |
| `forgotten` | a remove with `forget` of a key the table lacks: the gateway forgot that former contact, after the events of the table read that found it gone; nothing was written to the radio, on any firmware |
| `refused` | a check said no; **nothing was written** |
| `failed` | the write went to the radio, and the change is not confirmed |

| Reason (`refused`) | Request | Meaning |
| --- | --- | --- |
| `too_large`, `invalid_utf8`, `retained` | both | as for send requests |
| `invalid_request` | both | a bad JSON envelope or `id` |
| `invalid_link` | add | no key, contact link or contact card (an empty text too) |
| `unsupported_link` | add | another `meshcore://` link (channels are not managed) |
| `unsupported_type` | add | a type other than 1 to 4 |
| `unknown_node` | add | the label names no heard node or contact, or more than one |
| `unknown_contact` | remove | the topic level is no key as the gateway writes it, or the contact is not in the table (without `forget`) |
| `management_off` | both | `[contacts] manage = false` |
| `own_key` | add | the gateway's own key (its link pasted back) |
| `protected` | remove | a contact target or command sender, also with `protect_contacts = false` |
| `busy` | both | 8 requests are waiting |
| `no_radio` | both | the radio is not connected, or the connection ended before the write was sent |
| `untested_firmware` | both | firmware the gateway is not tested with, unless `radio.profile.manage = "always"`; not for a remove with `forget` of a former contact, which writes nothing |
| `rate_limited` | both | the radio-work budget is spent |
| `already_contact` | add | the key is in the table (adding it would overwrite every field of it) |
| `look_alike` | add | another key in the table or a protected key has the same first 6 bytes |
| `table_full` | add | the table is full; the gateway never lets the radio make room |
| the radio's error name | both | the radio refused the table read |

| Reason (`failed`) | Meaning |
| --- | --- |
| `table_full`, `not_found`, `illegal_arg`, `unsupported_cmd`, `disabled`, `error_<code>` | the radio refused the write |
| `not_confirmed` | the radio answered OK, but its table does not show the change |
| `outcome_unknown` | the connection ended after the write went out; the next table read shows the truth as `added` or `removed` with `request: null`; a remove with `forget` then forgets the contact, or drops the forget if the contact is still on the radio ([forgetting a contact](#forgetting-a-contact)) |
| `internal_error` | a bug; see the log |

`refused` events are limited to 20 per second (bursts of 100); the log counts the rest at most
once a minute, so a flood of bad requests cannot flood the bus. Such a request then has no event,
nor has one still queued when the gateway stops; otherwise every request has exactly one.

What follows a removal: the radio drops the node's direct messages; messages queued to it fail
with `unknown_contact`; a removed look-alike of a command sender keeps that sender
`sender_ambiguous` for 24 hours (ADR 0009). A removed contact is offered again among the heard
nodes while it counts as heard. A removal without `forget` deletes nothing the gateway
recorded: the contact's entries in `history` and its messages, positions and readings in the
history stay until they age out ([`[history]`](configuration.md#history)), and so does its mark
in `telemetry-excluded.json`; `contacts/<key>/telemetry` with `forget` deletes its readings and
its positions from telemetry at once, also for a key that is no longer on the radio
([excluding](#excluding-a-contact-from-telemetry-contactskeytelemetry)). Added again, within the
run or while the gateway was stopped, it starts without its earlier readings and position from
telemetry, as its telemetry schedule forgets its answers; with telemetry on they do not come back
at a restart either ([positions](#positions)).

### Forgetting a contact

A remove with `"forget": true` deletes what the gateway keeps of the contact
([ADR 0037](decisions/0037-forgetting-a-contact.md)), after the table read that shows it gone,
or at once for a key the table lacks (a former contact, `forgotten`):

* its messages still queued end in `delivery` `failed` with `contact_forgotten`; one on the air
  finishes, and neither its result nor the stop keeps it;
* the history: its messages both ways, its positions, its readings and its node row;
* its entries in `history`, refilled with the newest others;
* its heard node in `nodes`;
* its telemetry schedule, presence, advert check and kept document in `state.json`, and the
  slug of its device;
* its `included` mark (its `excluded` mark stays: the household's "do not ask");
* in `refused_commands`, its key and name: its entries keep the prefix;
* of a former command sender, the time step of its newest accepted code and the times of its
  wrong codes in `state.json`.

What stays protects someone, cannot be told apart from other people's, carries the removal out,
or is outside the gateway's reach: the `excluded` mark, the look-alike memory of 24 hours, the
newest accepted command time of a former command sender and the key prefix in
`refused_commands`; channel messages (they name no key) and direct messages the gateway could not
attribute to a key; its `forget` entry in `state.json` until the forget is done, and a removal of
its device that waits for Home Assistant's next start; and the copies outside the gateway:
backups, the broker's persistence, the system log, Home Assistant's recorder and its device and
entity registries ([privacy](privacy.md)). A forget cannot be undone. Should the contact
advertise again, it is a heard node as any other; added again, it starts afresh.

The forget is journaled in `state.json` (`forget`), for a remove before the radio's write. A
lost link or a stop before the table read-back (`failed` with `outcome_unknown`, or no result),
or a bug after the write (`failed` with `internal_error`), leaves the entry, and the next table
read that shows the contact gone, in this run or at the next start, forgets it: `removed` with
`forgotten: true` and `request: null`. A stop in the middle, or a history that cannot be
written (broken, or of a newer version), leaves the entry too, and the next start finishes it at
its first table read; in the second case `removed` or `forgotten` carries the reason
`not_forgotten`, the other steps having run. Until that read, a start shows neither the
contact's messages in `history` nor its heard node. With `[history] enabled = false` the forget
deletes the contact's rows from a file an earlier run left, and without one there is nothing to
delete; only a file left that cannot be used or written (of a newer version, no database,
read-only) ends it `not_forgotten` with the entry kept. An entry whose contact is on the radio
at a table read with no removal on its way, added again or never removed, is dropped with a
warning, and nothing is deleted: remove it with `forget` again. A removal known not to have
happened (`refused`, the radio's error, `not_confirmed`) drops the entry with its result, and so
does a request without `forget` for the same contact sent after one with it, a plain remove or
an add: the latest request counts.

## Excluding a contact from telemetry: `contacts/<key>/telemetry`

The gateway asks the companions of its radio (with `[telemetry] ask_types`, also the sensors) that
the household included, and the contact targets and command senders, for their telemetry, unless
excluded ([ADR 0018](decisions/0018-telemetry-pulled-from-the-households-companions.md)); with
`[telemetry] ask = "all"` every one that the household did not exclude
([configuration](configuration.md#telemetry)). Here `on` includes and `off` excludes; below,
"excluded" means not asked, which with `household` is also a contact not included.
`contacts/<key>/telemetry`, `<key>` the full key in lower-case hex, takes `on` or `off` (spaces
around them are ignored), or a JSON object such as `{"telemetry": "off", "id": "x1", "forget":
true}`: `id` as for the other contact requests, and `forget` (only with `off`) also deletes the
contact's readings and its positions from telemetry from the gateway's history. Requests must not
be retained.

The request needs neither the radio nor `[contacts] manage`, and is taken at once, also while
telemetry is off. `off` is taken for any key, also one that is not on the radio yet, so a contact
can be excluded before it is added; a protected contact can be excluded too. It is checked in this
order; the first check that fails is the `reason` of a `refused` event:

| Reason | Check |
| --- | --- |
| `too_large`, `invalid_utf8` | as for send requests |
| `invalid_request` | a JSON object without a string `telemetry`; a bad `id`; `forget` not `true` or `false`, or `true` with `on`; a value other than `on` or `off` |
| `retained` | the request was retained |
| `rate_limited` | more than one telemetry request a second, beyond a burst of 30 (every request that got this far counts) |
| `unknown_contact` | the topic level is not a key as the gateway writes it; for `on`: neither a contact of the table as last read nor an excluded key |
| `not_a_companion` | the table as last read has the key as a type that is not asked: a repeater or room server, or a sensor unless `[telemetry] ask_types` names sensors |
| `too_many` | `off` for a key not yet excluded while 1024 keys are; with `ask = "household"`, `on` for a key not yet included while 1024 keys are, which also holds for a device added during a window of *Enrolling* ([below](#the-devices-added-during-a-window)) |

Then, at once: the exclusion is stored, the contact's document (if it is on the radio) and the
index are published, the history's rows are deleted if `forget` asks so, and the event follows. It
carries `request: "telemetry"`, `id`, `key`, `prefix`, and `name` and `type` as the radio's table
has them (`null` for a key not on the radio):

| `event_type` | `reason` | Meaning |
| --- | --- | --- |
| `excluded` | `null` | stored (and the history deleted, if asked) |
| `excluded` | `not_saved` | in effect, but not stored yet: the gateway writes it again every minute until it is (the log says when), so it is lost only if the gateway stops first |
| `excluded` | `not_forgotten` | in effect, but `forget` found no history it could write (broken, or of a newer version; with `[history] enabled = false`, a file left that cannot be used or written). It comes before `not_saved`: if the exclusion is not stored yet either, the gateway writes it again as for `not_saved` (the log says when) |
| `included` | `null` | stored |
| `failed` | `state_unwritable` | `on` could not be stored, or the file cannot be read: nothing changed, the contact stays excluded |

A device the household adds while a window of *Enrolling* is open is included by itself, with an
event whose `request` is `enrolling`
([the devices added during a window](#the-devices-added-during-a-window)).

A repeated request gives the same event again, except `on` for a key that is not on the radio:
once it is no longer excluded, a repeat is refused `unknown_contact`. The file is written only
when the set changes. Refused requests share the limit of the `refused` events above.

**What an exclusion does.** The gateway asks the contact no more: a request waiting for the radio
is withdrawn, an answer in flight is dropped. It forgets the contact's battery, readings,
`readings_at`, `position_received_at` and a position from telemetry; the position its adverts
carried takes the place while it still shares it (its last checked advert, if any, carried one),
which can be old. `heard_at` and `heard_via` of its last answer stay. Its rows in the history stay
until `readings_days` and `positions_days` (unless `forget`), and are not restored while it is
excluded. An inclusion makes it `waiting`, and it is asked at once, as the airtime lanes allow.
With telemetry on, its readings and position from telemetry from before the exclusion do not
come back, also not at a restart, until an answer brings new ones ([positions](#positions)).

**Where it is kept.** In `telemetry-excluded.json` in the state directory
([deployment.md](deployment.md#4-operations)): also when the contact leaves the table and
comes back, while telemetry is off, and across restarts. A file that cannot be parsed is left as
it is and pauses telemetry (`telemetry_reason` `exclusions_unreadable`) until it is fixed or
deleted and the gateway restarted; meanwhile `off` is in effect only until the gateway stops,
`on` fails, and no contact gets back its readings or a position from telemetry from the history.

## Telemetry events: `telemetry`

Not retained. A companion stopped answering, or answers again:

```json
{"event_type": "unanswered", "key": "a1b2…", "prefix": "a1b2c3d4e5f6", "name": "Alice",
 "state": "away"}
```

| `event_type` | When | `state` |
| --- | --- | --- |
| `unanswered` | a companion that answered within the day left its second request in a row unanswered | `away` |
| `answered` | an answer after two or more unanswered requests in a row, or the contact's first answer since it was added or included again | `answering`, `no_position` |

At most one `unanswered` per absence: the count starts again only with an answer. None while the
contact is excluded, none for a request that was not sent (the radio away, telemetry paused, no
path, the gateway stopped), and none for a companion that never answered. An event never carries a
position or a reading; it comes after the contact's document. `name` is that of the radio's table.

## Advert nearby: `advert/send` and `advert`

A request on `advert/send` makes the gateway's radio send its advert once to the radios in direct
range: zero hop, so no repeater passes it on, and never with a position
([ADR 0033](decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)). The advert
carries the radio's name, its public key and its clock, signed with its key. A companion in range
that has the gateway as a contact shows its current name from then on: a node keeps a contact's
name until an advert newer than the one it stored brings another, which the radio sends only when
asked to; after its name changed the gateway asks once by itself
([below](#after-a-new-name-after-a-new-key)). One that does not have it lists it among the nodes
it heard, so its owner can add the gateway without the QR code, after comparing the key.
Repeaters keep no companion's advert, and nothing confirms that anyone heard it. Adverts the radio
hears are `node` events and the `nodes` document, not this.

The request takes any payload of at most 1 KiB, or a JSON object (its first character other than
a space is `{`) such as `{"id": "x1"}`: the `id` (1 to 64 of `A-Z a-z 0-9 . _ : -`) comes back
in the event; without one the gateway makes one of 8 hex digits. Other keys are ignored, except
`enrolling`: a JSON object with that key asks for *Enrolling* instead
([below](#enrolling-advertsend-with-enrolling-and-enrolling)). Home
Assistant's button *Send advert nearby* publishes `send` at QoS 0
([home-assistant.md](home-assistant.md#advert-nearby)); the command line has
`meshcore-home-gateway advert`. A request published while the gateway is offline is lost (clean
session), and one still being handled when the gateway stops has no event. A request whose `id`
is that of the request in progress, or of the one whose advert was written to the radio in the
last 10 minutes and went out or may have (`sent`, `outcome_unknown`), is a copy, such as a QoS 1
resend, and is ignored without an event. A request that ended with nothing sent (`refused`, or
`failed` with the radio's error name) leaves its `id` free: the same request again is one of its
own. Requests without an `id` are never copies.

A request is checked in this order; the first check that fails is the `reason` of a `refused`
event, and nothing reaches the radio:

| Reason | Check |
| --- | --- |
| `too_large`, `invalid_utf8` | as for send requests |
| `invalid_request` | the payload starts with `{` and is no JSON object, or its `id` is no string as above |
| `retained` | the request was retained: a left-over published while the gateway was away, refused again at each reconnect while it stays retained; clear it with an empty retained message, which is refused as `empty` once. As for every request, the broker forwards one published with the retain flag while the gateway runs like any other, so the radio advertises once, and the retained copy is refused at each reconnect after |
| `empty` | an empty payload, which is what clearing a retained message publishes |
| `no_radio` | the radio is not connected, or the connection ended before the advert was written |
| `untested_firmware` | firmware the gateway is not tested with, also with `radio.profile.manage = "always"`: the advert's route and position are facts of the tested firmware, which the gateway cannot read back |
| `advert_location` | the radio's advert location policy, as the radio reports it, is not 0: its advert would carry a position (with policy 1 always, 0, 0 included). Also when `radio.profile.manage = "observe"` leaves it as found; the managed profile sets it to 0 ([configuration.md](configuration.md#radioprofile)) |
| `no_name` | the radio has no name: every node drops an advert without one |
| `busy` | another advert, a request's or the gateway's own, is between its checks and its outcome |
| `too_soon` | an advert was written to the radio less than 10 minutes ago, of any source; `next_at` says when the next may go. The gateway stores that time, so the 10 minutes hold across a restart ([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)) |
| `messages_waiting` | a message is queued or being delivered: the radio is half-duplex, and messages have the first claim on the airtime budget |
| `airtime_budget` | the message budget cannot pay the advert's estimated time on air at once and still hold one long message beside it, so that an alert after it goes out at once. Where the advert and a long message do not fit into the burst together, no advert goes: with `burst_s` set too small until it is raised, and with the burst the gateway derives only at the slowest presets, where the cap holds it at `budget_s_per_hour`. The log names the `burst_s` that holds both at each connect ([Radio presets](configuration.md#radio-presets)) |
| `rate_limited` | the requests that passed these checks asked the radio too often: each reads its clock, also when it is then refused; 10 in a row, then one a minute, as the contact requests' radio work |
| `clock_unknown` | the radio answered the read of its clock with an error: the gateway sends no advert with a clock it did not check |
| `clock_ahead` | the radio's clock, read just then, is more than 60 s ahead of the host's: nodes keep the newest advert time of a contact and would ignore the radio's later adverts; a clock behind the host's is no reason |

`clock_unknown` and `clock_ahead` come from the read of the radio's clock that follows the
other checks. Then the gateway writes `SEND_SELF_ADVERT` without its flood byte
([protocol.md](protocol.md#2-commands)). Once the command holds the radio, it checks the radio's
firmware, its position policy, its name, the 10 minutes, the messages and the budget again (a
message that came meanwhile goes first), stores the advert's time, charges its estimated time on
air to the airtime budget (both written to the state file at once) and starts the 10 minutes. The
advert carries the radio's clock, which the gateway sets from the host's: the host's clock must be
right (NTP). A radio clock behind the time of an advert a node already has makes that node drop
this one; the event still says `sent`.

```json
{"event_type": "sent", "id": "1a2b3c4d", "source": "request", "reason": null, "name": "Gateway",
 "airtime_ms": 1164, "next_at": "2026-11-13T10:10:00+00:00"}
{"event_type": "refused", "id": "cli-5e6f7a8b", "source": "request", "reason": "too_soon",
 "name": null, "airtime_ms": null, "next_at": "2026-11-13T10:10:00+00:00"}
```

Not retained. Every key is always there:

| Key | Value |
| --- | --- |
| `event_type` | `sent`: the radio answered OK, it queued the advert (it goes on air when the radio's own duty-cycle limit lets it). `refused`: a check said no, nothing was written. `failed`: the advert was written and is not confirmed: the radio refused it, the connection ended, or a bug |
| `id` | the request's `id`, or the one the gateway made |
| `source` | `request`: a request on `advert/send`, a press of *Send advert nearby* too, and a request for *Enrolling* that was refused. `enrolling` or `new_name`: the gateway's own advert, during *Enrolling* or once after the radio's name changed ([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)), with an `id` the gateway made. The gateway's own advert passes the checks above after the form, without the requests' `rate_limited`, and goes only once its time is in the state file; it ends in `sent` or `failed` only: why it waits is no event |
| `reason` | `null` for `sent`; for `refused` a reason of the table above; for `failed` the radio's error name, with which it built no advert and nothing was sent (`table_full`: the radio had no free packet buffer just then; also `unsupported_cmd`, `not_found`, `bad_state`, `file_io_error`, `illegal_arg`, `disabled`, `error_<code>`), `outcome_unknown` (the connection ended after the write: the advert may have gone out) or `internal_error` (a bug; see the log) |
| `name` | the radio's name the advert carries; `null` unless the advert was written |
| `airtime_ms` | its estimated time on air, charged to the budget, in milliseconds; `null` while nothing is charged: for `refused`, for a `failed` with the radio's error name (given back) and for an `internal_error` before the charge |
| `next_at` | ISO 8601 UTC: from when the next advert may go, 10 minutes after the last one written; `null` when none was written in the last 10 minutes |

An advert that went out, or may have, counts for the budget and starts the 10 minutes, whatever
its source: `sent`, and a `failed` with `airtime_ms` (`outcome_unknown`, or an `internal_error`
after the charge). A `failed` with the radio's error name gives its airtime back, takes its time
out of the state file and starts no 10 minutes: the radio built no advert, so the next request
may go at once. `refused` counts for neither. `refused` events are limited as those of the
contact requests (20 a second, bursts of 100); the log counts the rest at most once a minute.
Otherwise every request that is not a copy has exactly one event.

## Enrolling: `advert/send` with `enrolling`, and `enrolling`

*Enrolling* is a household mode that ends by itself
([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)): while its window
is open, the radio sends its advert zero hop to the radios in direct range, when the window opens
and then every 10 minutes, so that a new companion in range can add this home without the QR
code.

A request is a JSON object on `advert/send` with the key `enrolling`, at most 1 KiB, such as
`{"enrolling": "on", "id": "cli-1a2b3c4d"}`:

* `on` opens a window of 30 minutes from now; while one is open it changes nothing.
* `extend` adds 30 minutes to the open window, up to 2 hours after its start (`until_max`);
  while none is open it opens one, as `on` does.
* `off` closes the open window at once; while none is open it changes nothing.

Home Assistant's switch *Enrolling* publishes `on` and `off` without an `id`, its button
*Enrolling: 30 minutes more* `extend`, at QoS 0 ([home-assistant.md](home-assistant.md#enrolling)).
`meshcore-home-gateway enrolling [on | extend | off]` publishes one at QoS 1 with an `id` such as
the one above, and prints the document with it, or without an action the one retained
([design §6.9](design.md#69-command-line)).

It is checked as an advert request is, up to `retained`: `too_large`, `invalid_utf8`,
`invalid_request` (also for any value other than these three words, or an `id` that is no string
as for an advert request) and `retained`; then `rate_limited`, more than one request for
Enrolling a second beyond a burst of 30, as each is written to the state file at once. A refused
one ends in an `advert` event `refused` with the source `request`. A request taken ends in the
`enrolling` document with its `id`, or one the gateway made of 8 hex digits, also when it changed
nothing. A request whose `id` is that of the last request taken, within 10 minutes of it, is a
copy, such as a QoS 1 resend: it changes nothing, and the document is published again. Requests
without an `id` are never copies. A window needs no radio to open: one opened while the radio is
away advertises once it is back.

The window's adverts go through the checks of an advert request from `no_radio` on, without
`rate_limited`, and end in `advert` events `sent` or `failed` with the source `enrolling`. The
first goes when the window opens; then one at the gateway's status tick (every minute, or every
30 s under systemd's watchdog) once 10 minutes have passed since the last advert written to the
radio, of any source: a press of *Send advert nearby* counts. A window of 30 minutes so sends at
most 3, one of 2 hours at most 12. The gateway sends at most 12 adverts of its own in any
24 hours; presses and advert requests do not count. A window that opens with them spent still
opens, and its adverts wait until the oldest is 24 hours old. Each advert's time is in the state
file before it goes, so that a restart, even in a loop, never grants one more; while the file
cannot be written, none goes (`state_file`), and the radio is not asked until a write of the file
went through again. An attempt the checks refuse is no event: the document's `advert_waiting`
says why, and the next tick tries again; the reason stays while the next attempt is under way.
After `clock_unknown` or `clock_ahead`, which follow a read of the radio's clock, and after an
advert that `failed`, the next attempt waits 10 minutes.

The window ends by itself at `until`. Its times are kept in the state file, so a restart resumes
it, and the time the gateway was stopped counts: a window whose end passed meanwhile is closed at
the start, as is one whose end is more than 2 hours ahead of the host's clock. No advert goes
after the end or after `off`, also none already on its way: the gateway checks again that it is
due just before it is written. The document says `off` at the first status tick after the end.

```json
{"state": "on", "id": "cli-1a2b3c4d", "started_at": "2026-12-04T10:00:00+00:00",
 "until": "2026-12-04T10:30:00+00:00", "until_max": "2026-12-04T12:00:00+00:00",
 "advert_at": "2026-12-04T10:00:01+00:00", "next_advert_at": "2026-12-04T10:10:01+00:00",
 "advert_waiting": null, "adverts_24h": 1, "adverts_max_24h": 12,
 "added": [], "added_total": 0, "truncated": false}
```

Retained; published when it changes, again for each request taken, and with every document after
a connect to the broker. The gateway restores it when another client writes it
([securing the broker](#securing-the-broker)). It stays below 16 KiB and carries no position.

| Key | Value |
| --- | --- |
| `state` | `on` while a window is open, else `off` |
| `id` | the `id` of the last request taken, or the one the gateway made for a request without one; `null` before the first |
| `started_at`, `until`, `until_max` | the open window or the last one: its start, its end, and the latest end `extend` can reach (2 hours after the start, and at most 2 hours from now); `null` before the first |
| `advert_at` | the last advert written to the radio, of any source; `null` before the first |
| `next_advert_at` | while a window is open or an advert after a new name is due: when the gateway's next advert of its own may go, the later of 10 minutes after the last advert (or after an attempt that waits, above) and the time the cap frees one; `null` while nothing holds it back, and when the window ends first |
| `advert_waiting` | why the gateway's due advert of its own, the window's or the one after a new name, has not gone: `daily_cap`, `state_file` (the state file cannot take its time) or a reason of the advert's table (`no_radio`, `untested_firmware`, `advert_location`, `no_name`, `busy`, `messages_waiting`, `airtime_budget`, `clock_unknown`, `clock_ahead`); `null` otherwise. Never `too_soon`: `next_advert_at` says when the 10 minutes end |
| `adverts_24h`, `adverts_max_24h` | the gateway's own adverts in the last 24 hours, and the cap, 12 |
| `added` | the devices added during the open or the last window, newest first, at most 16: `key`, `prefix`, `name`, `type`, `added_at`, `asked_at`, `presence`, `telemetry_state` and `heard_at` ([below](#the-devices-added-during-a-window)) |
| `added_total`, `truncated` | as in every bounded list |

After a roll back to a version before 2.3.0a4 the document stays retained until it is cleared
([deployment.md](deployment.md#update-reconfigure-remove)), and such a version takes a request for
Enrolling, `off` too, as an advert request.

### The devices added during a window

A contact the household adds on a request
([managing contacts](#managing-contacts-add_contact-and-contactskeyremove), *Add contact* or *Add
heard node* in Home Assistant, `contacts add`) whose result comes while a window is open is a
device added during it: the gateway lists it in `added`, the newest first, and writes the list to
the state file at once. An add outside a window, and a contact the radio's table gained by itself,
are no such device.

**Included at once.** A device of a type the gateway asks (`[telemetry] ask_types`) is included
in telemetry, as `on` on `contacts/<key>/telemetry` would: after the add's own `added` comes a
`contact` event `included` with `request: "enrolling"` and the add's `id`; `refused` with
`too_many` when, with `[telemetry] ask = "household"`, 1024 keys are included already, the limit
`on` keeps; or `failed` with `state_unwritable` when `telemetry-excluded.json` cannot take it.
Either way the device stays listed. A key the household excluded stays excluded, with no event: a
window does not overrule "do not ask".
With `[telemetry] ask = "all"` it is asked anyway, and the event still comes; with telemetry off
the mark is kept, as the switch keeps it, and nobody is asked. The radio knows no path to a device
just added, so its first request is a flood, which the gateway sends to a contact heard in the
last 30 minutes ([ADR 0018](decisions/0018-telemetry-pulled-from-the-households-companions.md)).

**Asked again at its adverts.** A device whose owner has not yet added this home or allowed it
telemetry ([companions](companions.md)) does not answer, and the gateway would flood it again
only a day later. So while the window is open, an advert of a listed device that has not answered
since its inclusion makes it due at once, and its own flood gap does not hold for the next request:
once per advert, within the gateway's 4 floods an hour. *Advert*, the last step on the device, is
the retry. After the window the usual schedule holds again; an advert asks nothing more.

**Each entry** shows `name`, `type` (as `contacts/<key>` names it, `chat` for a companion),
`presence`, `telemetry_state` and `heard_at` as its contact's document last showed them;
`added_at`, when the add's result came; and `asked_at`, when the radio last sent the device a
telemetry request, which the telemetry schedule keeps across a restart, refreshed at each status
tick: `null` before a request after the add (a contact removed and added again within a day keeps
its last time), and with telemetry off. A `heard_at` from `added_at` on tells a device heard since
its add, as its `presence` can be `heard` from an advert before the add. As the add forgets the
device's answers, an `asked_at` with `telemetry_state` `waiting`, `no_answer` or `no_path` is a
device asked that has not answered since its add. An entry goes when its contact leaves the
radio's table, a removal or a forget; a forget writes that to the state file at once, with its
other steps. `added_total` counts the devices added during the window that are still contacts,
also beyond the 16 listed; after a restart it counts from the list. A new window starts with none.

### After a new name, after a new key

At each connect to the radio, after the managed profile's writes, the gateway compares the
radio's key and name with those of the last connect, which the state file keeps:

* **None kept** (a new installation, or the first start of 2.3.0a4): both are kept; nothing else.
* **The same key, another name**: one advert of the gateway's own is due, so that companions in
  range that have this home as a contact take the new name. It goes at the next status tick,
  through the checks of the window's adverts, counts in the 12 a day, ends in an `advert` event
  with the source `new_name`, and is tried at each tick until one goes; meanwhile the
  `enrolling` document says why it waits. Any advert written to the radio after the change
  carries the new name and settles it: the window's, and a press of *Send advert nearby* too. It
  follows the managed profile ([configuration.md](configuration.md#radioprofile)): under
  `[radio.profile] manage = "observe"`, or on firmware the profile does not write to, the new
  name is kept and no advert goes. `[homeassistant] radio_controls` does not stop it: it is the
  gateway's act, not a user's.
* **Another key** (a factory reset, a replaced radio): no advert, as a new identity is announced
  only when a person opens *Enrolling* for it. An open window closes, and the finding
  `radio_key_changed` names the new key's first 12 digits ([findings](#findings-findings)) until
  a window opens, at most 7 days.

## Radio profile: `settings` and `setting`

What the managed profile found and did at the last connect
([ADR 0020](decisions/0020-managed-radio-profile-for-the-observer.md),
[configuration.md](configuration.md#radioprofile)), published after each connect:

```json
{"checked_at": "2026-10-18T09:00:00+00:00", "status": "drift", "mode": "auto",
 "observing": false, "firmware_code": 14, "firmware_tested": true,
 "settings": {
   "manual_add": {"live": true, "desired": true, "state": "written"},
   "autoadd": {"live": [], "desired": [], "state": "ok"},
   "telemetry": {"live": {"base": "deny", "location": "deny", "environment": "deny"},
                 "desired": {"base": "deny", "location": "deny", "environment": "deny"},
                 "state": "ok"},
   "advert_location": {"live": "none", "desired": "none", "state": "ok"},
   "duty_cycle_percent": {"live": 10.0, "desired": 10.0, "state": "written"},
   "name": {"live": "Kitchen radio", "desired": "Gateway", "state": "drift"}},
 "own_position": false,
 "protected_contacts": {"added": [], "favoured": ["a1b2…"], "missing": [], "failed": [],
                        "not_favourite": []},
 "contacts_old_advert_position": [], "contacts_old_advert_position_total": 0}
```

| Key | Meaning |
| --- | --- |
| `status` | `ok` (the radio has the profile), `written` (set at this connect), `drift` (the name was changed on the radio and is kept), `differs` (a setting or a protected contact differs, but the profile only observes), `problem` (a setting or a protected contact was refused, a setting did not read back as written or does not take, or is unsupported or disabled); when several apply, the first of `problem`, `differs`, `drift`, `written`, `ok` |
| `settings.<name>.live`, `.desired` | after the writes; `desired` is `null` for a setting left as found, `live` `null` for one the firmware does not report |
| `settings.<name>.state` | `ok`, `written` (set and read back), `drift`, `differs`, `failed` (refused by the radio), `not_taken` (written, but reads back otherwise), `not_converging` (no longer written: it did not take at three connects in a row), `unsupported` (the firmware does not know the command: not written to that firmware again), `disabled` (the command is compiled out of the radio's firmware: not written to it again either), `unmanaged` (left as found), `unknown` (the firmware does not report it) |
| `autoadd` | `overwrite_oldest` and the contact types the radio adds by itself |
| `own_position` | the radio keeps a position of its own (within ±90° and ±180°: the gateway takes any other pair for none; reported, never cleared by the gateway) |
| `protected_contacts` | keys added to the radio, made favourites, refused by the radio (`failed`, usually a full table), and while only observing: missing from the radio, or on it but no favourite (`not_favourite`) |
| `contacts_old_advert_position`, `…_total` | the companions whose record on the radio keeps a position their newest advert, as the gateway checked it, does not carry (at most 16 keys, sorted, and their number): waiting for the gateway to clear it, or kept because the profile only observes ([ADR 0035](decisions/0035-the-companion-state-model.md#the-automatic-clear-184)); the document goes out again when the list changes |

`setting` reports what happened as an event, with `setting`, `reason` for `written`, `failed`
and `not_taken` (`initial`: the gateway has nothing stored for this radio; `configured`: the
configuration asks for a new value; `drift`: the radio was changed), `live` (after the writes) and
`desired`. `written`, `failed` and `not_taken` come at each connect that writes; `drift` and
`not_converging` once per run of the gateway and radio, and again when the value changes:

```json
{"event_type": "written", "setting": "manual_add", "reason": "drift", "live": true,
 "desired": true}
```

## Configuration: `config`

The settings of the configuration file that are in effect, so that a front end can say why the
gateway does what it does: published at the start, at every connect to the radio (a channel
text's room depends on the radio's name) and to the broker. Every reader of the gateway's topics
reads it, Home Assistant's users included, so it holds an allowlist: never a host, port, device
path, user name, password or password file, client ID, key file, the codes file or a code, a
command word, or a key (of a contact target only the first 8 hex digits). Each section is named as
in the configuration ([configuration.md](configuration.md)); a value is the one in effect, the
default where the file sets none.

```json
{"started_at": "2026-10-18T09:00:00+00:00",
 "targets": {"total": 2, "truncated": false,
             "items": [{"alias": "family", "kind": "channel", "channel_index": 1,
                        "key_start": null, "prefix": "Home: ", "suffix": "", "alert": false,
                        "hidden": false, "room": 145},
                       {"alias": "alice", "kind": "contact", "channel_index": null,
                        "key_start": "a1b2c3d4", "prefix": "", "suffix": "", "alert": true,
                        "hidden": false, "room": 160}]},
 "messages": {"publish_channels": "targets", "ignore_channels": [], "confirm_nonce": false,
              "clean_received": true, "truncate": true, "ascii_only": false,
              "dedup_window_s": 300.0, "queue_size": 20, "queue_ttl_s": 600.0,
              "max_attempts": 3},
 "contacts": {"manage": true, "heard_nodes": "full"},
 "telemetry": {"enabled": true, "ask": "household", "ask_types": ["chat"],
               "last_known_days": 7, "rest_radius_m": 50},
 "homeassistant": {"controls": true, "radio_controls": true, "hidden_targets": 0,
                   "contact_entity_prefix": "mesh", "language": "en", "contact_devices": 50},
 "radio": {"transport": "serial", "tcp_unauthenticated": false, "set_clock": true,
           "profile": {"manage": "auto"}},
 "airtime": {"budget_s_per_hour": 36.0, "burst_s": 10.0},
 "history": {"enabled": true, "messages_days": 30.0, "positions_days": 30.0,
             "readings_days": 30.0},
 "commands": {"senders": 1, "codes": false, "reply": "none"},
 "updates": {"check": true},
 "review": {"version": "2.3.0",
            "open": [{"key": "messages.clean_received", "kind": "deviates", "current": false,
                      "recommended": true, "derived": false, "since": "2.3.0",
                      "concern": "security", "effect": "neutral"}],
            "kept": [{"key": "contacts.heard_nodes", "since": "2.2.0"}],
            "other_open": 0}}
```

| Key | Meaning |
| --- | --- |
| `started_at` | when the gateway started with these settings: it reads the file only at its start |
| `targets` | the targets in the order of the file; the whole document stays within 15 KiB, so `truncated` is `true` when the last were left out, and `total` counts all |
| `targets.items[].kind`, `channel_index`, `key_start` | `channel` with its index, or `contact` with the first 8 hex digits of its key |
| `targets.items[].prefix`, `suffix` | as `[targets.<alias>]` sets them; `""` for none |
| `targets.items[].alert` | in `[messages] alert_targets`: sent before the other messages |
| `targets.items[].hidden` | in `[homeassistant] hidden_targets`: no entities in Home Assistant, only automations write to it |
| `targets.items[].room` | the bytes a text to it has beside the prefix and suffix, as the gateway sends it: the `max` of its draft in Home Assistant; for a channel before the radio's name is known, the room of the shortest name |
| `messages`, `contacts`, `telemetry`, `airtime`, `history` | the settings of these sections, lists sorted (`messages.flood_after` and `alert_targets` aside: the latter is each target's `alert`); `airtime.burst_s` is the burst in effect, the same number as `state`'s `airtime_burst_s`, also where the gateway derives it (#181) |
| `homeassistant` | `controls`, `radio_controls`, `contact_entity_prefix`, `language`, `contact_devices`; `hidden_targets` is how many targets are hidden |
| `radio` | `transport` (`serial` is USB), `tcp_unauthenticated`, `set_clock`, and `profile.manage` (`auto`, `observe` or `always`) |
| `commands` | `senders`: how many senders may send commands; `codes`: whether `codes_file` is set, so that the senders with a code secret need codes (and, while the gateway ignores a secret in it, the senders without one cannot command: [configuration.md](configuration.md#commands)); `reply` |
| `updates` | `check`: whether the daily check for a new version runs ([configuration.md](configuration.md#updates)) |
| `review` | what this version recommends for the settings shown here ([configuration.md](configuration.md#recommended-values-and-changed-defaults), [ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)): `version` of the gateway; `open`, each key whose value is not the recommended one, with its `kind` (`deviates`: the file sets it; `offered`: the default is not the recommendation), the value in effect (`current`), the `recommended` one, `derived` (`true` with `recommended` `null`: let the gateway decide), the recommendation's `since`, its `concern` and the `effect` of taking it; `kept`, each key whose recommendation up to `since` the administrator answered with *Keep mine*; `other_open`, how many recommendations concern settings not shown here. Codes and values only: a front end takes the texts from its own catalogs. Home Assistant applies nothing; the administrator decides with the installer |

Settings that are not listed here are left out on purpose; a later version may add keys.

## Radio diagnostics: `rx`

With `diagnostics.publish_rx_log = true`, one event per packet the radio receives, before it
decides whether the packet is for it — useful to compare antennas or locations:

```json
{"snr_db": 7.75, "rssi_dbm": -97, "length": 8, "raw": "0d00deadbeef00a5",
 "received_at": "2026-10-18T09:00:00+00:00"}
```

## Homie: `homie/<homie_device>`

With `[homie] enabled = true` ([configuration.md](configuration.md#homie)) the gateway also
publishes the radio's contacts as one device of the [Homie convention 4.0.0](https://homieiot.github.io/specification/spec-core-v4_0_0/),
which openHAB and the other Homie controllers discover without configuration. It is fed by the
documents above (`state` and `contacts/<key>`): it shows nothing they do not. Its documents have
unit tests; openHAB's side is maintained by those who use it, as releases are checked with Home
Assistant ([ADR 0030](decisions/0030-release-checked-by-ci-self-test-and-use.md)).
`<homie_device>` is `meshcore-<node_id>` with `_` as `-` (`meshcore-radio1`): Homie's IDs are
lower-case letters, digits and `-`. So node IDs that differ only in `_` and `-` share one device:
`radio_1` and `radio-1` both publish `homie/meshcore-radio-1`. With `[homie]` on, the service
warns about a node ID with `_` at every start, and so do `check-config` and `doctor`: give no
other gateway on the broker the node ID with `-`, and grant the device's topic with `-` in the
broker's ACL.

Homie wants the device's `$state` as the last will of its connection, and a connection has one
last will, which the gateway's carries for `availability`. So the device has a connection of its
own, with the broker settings of `[mqtt]` and the client ID with `-homie` added. Every message is
retained with QoS 1, the echo of `send` aside.

| Topic below `homie/<homie_device>` | Direction | Retained | Payload |
| --- | --- | --- | --- |
| `$homie`, `$name`, `$extensions`, `$implementation`, `$nodes` | gateway → | yes | `4.0.0`; the name of the gateway's device in Home Assistant; empty (below); `meshcore-home-gateway`; the nodes' IDs, separated by `,`: `gateway` first, then the contacts' keys |
| `$state` | gateway → | yes | `init` while the device is announced, and after a start until 5 s after the radio's first contact table; `ready`; `alert` while the radio is not connected; `disconnected` after a clean stop; `lost` as the last will |
| `gateway/$name`, `gateway/$type`, `gateway/$properties` | gateway → | yes | `Gateway`, `gateway`, `radio`: the gateway's own node |
| `gateway/radio`, `gateway/radio/$<attribute>` | gateway → | yes | `connected` or `disconnected`, as `radio` in [`state`](#state-state); `$datatype` `enum`, `$format` `connected,disconnected` |
| `<key>/$name`, `<key>/$type`, `<key>/$properties` | gateway → | yes | the contact's name and type (as in its document; since 2.2 the key's first 12 digits for a name that shows nothing, as the device in Home Assistant; since 2.3 without a U+FEFF at the start of a name kept as it came, which a reader takes for a byte order mark, #254), its properties |
| `<key>/<property>`, `<key>/<property>/$<attribute>` | gateway → | yes | the property's value (below) and its Homie attributes |
| `<key>/send` | gateway → | no | the echo of a text taken on `send/set`: since 2.3 composed and canonical, as every send takes it, before `ascii_only` and the cut; none for a payload that is not UTF-8 (#254) |

| Topic | Direction | Retained | Payload |
| --- | --- | --- | --- |
| `homie/<homie_device>/<key>/send/set` | → gateway | must not be | UTF-8 text for that companion, as on `contacts/<key>/send` |

The first node is the gateway's own, `gateway`, with the radio's state. The others are contacts,
each with the contact's full key as its ID: those that come first as for their devices in Home
Assistant (protected contacts, favourites, companions, then the most recently heard), at most
`[homie] contacts`; a contact keeps its node while it stays in the table. A change of the nodes
goes out between `$state` `init` and `ready`, so that a controller reads the device again, and
the topics of a node that is gone are cleared. Those of a node whose contact left while the
gateway was stopped stay on the broker, no longer listed in `$nodes`.

The connection comes up before the radio's contacts, which arrive one by one. A start keeps the
device `init` until 5 s after the radio's first contact table, at most 65 s, and then announces
it once, with its nodes; a reconnect later announces it at once. A change of the nodes waits 5 s
for those that follow it: a table read changes them once, not once per contact. The values of a
node go out as they change.

`$nodes` is never empty: the gateway's node is there also without contacts and with
`[homie] contacts = 0`. openHAB takes `$nodes` and a node's `$properties` as mandatory and skips
an empty message, so a device without nodes would never come up there
([platform notes](platform-notes.md#openhab-homie-binding)). `$extensions` is empty.
Homie 4.0.0 asks for it "even if it is just an empty string", but an empty retained message
removes the topic's retained message (MQTT 3.1.1, section 3.3.1.3). So only the controllers
subscribed at that moment get it; one that subscribes later gets none. Read a missing one as
empty; openHAB does not read it. Homie 4.0.0 has no other form of an empty value; 5.0.0 writes an
empty string value as a single byte 0, which a Homie 4 controller would read as a value.

The device stays on the broker after `[homie]` is switched off, with its nodes' names and
positions: nothing clears it then. Clear it by hand, for example with
`mosquitto_sub -t 'homie/meshcore-radio1/#' --retained-only --remove-retained -W 2` (Mosquitto
2.0). `meshcore-home-gateway retire` clears it before the gateway goes, also with `[homie]` off
while the broker still lets the gateway's user read and write `homie/meshcore-radio1/#`
([operations](deployment.md#4-operations)). Without the grant to read, it finds nothing of the
device and leaves it there without a word; without the grant to write, it says what is left. It
leaves a device alone whose `$state` says that a gateway is connected to it (`init`, `ready`,
`alert` or `sleeping`): with this gateway stopped, that is another one. Node IDs that differ only
in `_` and `-`, such as `radio_1` and `radio-1`, share a Homie device.

| Property | Datatype | From the document | Notes |
| --- | --- | --- | --- |
| `battery` | `float`, unit `V` | `battery_v` | |
| `position` | `string` | `latitude`, `longitude` | `<latitude>,<longitude>` in degrees, openHAB's location format |
| `position-state` | `enum` | `position_state` | `current`, `ageing`, `last_known`, `fixed` ([positions](#positions)) as `$format` |
| `last-heard` | `string` | `heard_at` | ISO 8601 in UTC |
| `presence` | `enum` | `presence` | `heard`, `quiet`, `long_quiet`, `never` ([presence](#presence)) as `$format` |
| `telemetry-state` | `enum` | `telemetry_state` | its values ([telemetry states](#telemetry-states)) as `$format` |
| `send` | `string`, settable, not retained | | companions only (type `chat`) |

A value that is unknown (`null` in the document) is cleared: an empty retained message removes it
from the broker. A text on `<key>/send/set` takes the way of one on `contacts/<key>/send`, with
its limits and its `delivery` events; the gateway echoes it on `<key>/send` as Homie asks:
composed and canonical, as every send takes it whatever `clean_received` says, before `ascii_only`
and the cut. The echo tells only that it was taken; a payload that is not UTF-8 is refused
(`invalid_utf8`) and has none. A retained one is refused as there. A stop takes it as one there
too ([delivery](#delivery-delivery)): it is kept for the next start, or ends `rejected` with
reason `stopping` after the stop's last step. One that comes after the gateway publishes
`offline` is neither taken nor echoed, and gets no event.

The Homie topics are part of the public interface, as the topics above. A broker that serves
them needs these lines for the gateway's user in addition to those of
[securing the broker](#securing-the-broker), and the controller's user may read the device and
send to companions:

```text
user meshcore-home-gateway
topic readwrite homie/meshcore-radio1/#

user openhab
topic read homie/#
topic write homie/meshcore-radio1/+/send/set
```

Only the gateway may write the device's other topics. It does not undo what another client
writes there, as it does for its documents: a controller that trusts the values needs the ACL.

## MQTT 5

With `[mqtt] protocol = "5"` ([configuration.md](configuration.md#mqtt)) the gateway connects
with MQTT 5. Topics, payloads, retained flags and QoS stay as above, and clients of MQTT 3.1.1
share the broker with it: they get the same messages, without the properties below. Home
Assistant's MQTT integration connects with MQTT 5 by default
([platform notes](platform-notes.md#home-assistant-mqtt)).

* **User properties** on every message the gateway publishes: `gateway` (its `node_id`),
  `version` (the gateway's version) and `published_at` (ISO 8601 in UTC). They tell who
  published a message and when; they prove nothing, since a client that may write the topic can
  copy them ([securing the broker](#securing-the-broker)).
* **Message expiry** on events: `delivery`, `received` and `contacts/<key>/received` expire after
  `queue_ttl_s`, `command` after `max_age_s` (with `max_age_s = 0`, after `queue_ttl_s`): a
  broker keeps them no longer for a subscriber whose session waits for it. The `command` event
  stays QoS 0: an expiry counts from when the broker receives a message, so a command that
  waited in the gateway during a broker outage would still arrive late.
* **Correlation data**: the correlation data of a request on `send/<alias>` or
  `contacts/<key>/send` comes back with each `delivery` event of that request, up to its final
  one; a message kept across a restart is reported without it. A contact request names itself
  with the `id` of its JSON form, which its `contact` event carries.
* **Response topics are ignored.** The gateway publishes on its own topics only; a request's
  response topic would let anyone who may send requests have the gateway write wherever its own
  permissions reach. A request's message expiry is the broker's: it drops a request that expired
  before the gateway was there to take it.

## Securing the broker

Give the gateway its own user. With Mosquitto, an ACL along these lines keeps clients apart:

```text
user meshcore-home-gateway
topic readwrite meshcore/radio1/#
topic readwrite homeassistant/device/meshcore_home_gateway_radio1/#
topic read homeassistant/status

user homeassistant
topic readwrite homeassistant/#
topic read meshcore/radio1/#
topic write meshcore/radio1/send/#
topic write meshcore/radio1/contacts/+/send
topic write meshcore/radio1/add_contact
topic write meshcore/radio1/contacts/+/remove
topic write meshcore/radio1/contacts/+/telemetry
topic write meshcore/radio1/homeassistant/show_hidden
topic write meshcore/radio1/homeassistant/add_node
topic write meshcore/radio1/homeassistant/draft/+/+/request
topic write meshcore/radio1/advert/send

user alarm-script
topic write meshcore/radio1/send/alerts
```

Write the node ID as configured, also in the discovery topics: for node `radio-1` it is
`homeassistant/device/meshcore_home_gateway_radio-1/config`. Only Home Assistant's entity IDs
have `_` for `-`. `meshcore-home-gateway broker acl` prints Home Assistant's lines for the
configuration, from the table this example comes from; with `--since X.Y.Z` only the lines a
later version added, which an update through the Proxmox installer names after the update.
After a pre-release (`--since 2.3.0a1`) the lines of its release count too: the table names
releases, not the pre-release that brought a line.

Home Assistant needs `homeassistant/#` for discovery and its own birth and status messages. Only
the gateway may write the event topics (`received`, `command`, `delivery`, `contact`, `node`,
`telemetry`, `advert`) and
the documents, because automations and dashboards trust them. When commands are configured, the ACL is not optional: any client that can write
`command` can trigger the automations.
Home Assistant writes only the requests of the chats' drafts, never the drafts themselves. A
client that may read `meshcore/radio1/#` reads every unsent draft, and one that may write a
draft's request topic can send it.
Home Assistant's button *Send advert nearby* needs the line `advert/send`; without it, Home
Assistant cannot make the radio advertise, not even with `mqtt.publish`. Leave it out with
`[homeassistant] radio_controls = false`. A client that may write `advert/send` makes the radio
announce its name and key to everyone in range, at most every 10 minutes, and may open
*Enrolling*, whose window does that by itself, at most 12 times a day.

Without an ACL every client of the broker can do what the gateway does: publish `command`
events, write a contact's document with any position, send to every target and read every
message and position. The gateway cannot tell: it sees neither the broker's ACL nor who else
writes below its topics.

The documents carry no origin, no time of publication by the gateway and no signature: Home
Assistant and every other consumer trust them because only the gateway may write them. The
gateway subscribes to its retained topics (`availability`, `state`, the documents and the drafts) and undoes
what another client writes there: it publishes its own payload again, or an empty one where it
has published nothing in this run, at once and then at most every 10 seconds per topic, and the
log names the topic (once a minute). Its own messages come back too and are dropped, also the
copies paho sends again after a reconnect of what the broker had not acknowledged, even when the
first copy came back before the connection broke. So a restart of the broker draws no warning
about the documents, while another client that writes an older payload of the gateway still
does. A forged document, a forged position for a presence automation for example, so stands only
until its copy reaches the gateway, at most 10 seconds against a client that keeps writing, but
as long as the forger likes while the gateway is offline. The gateway's user needs read access
to its topics for this, as the ACL above gives it. Mosquitto's `acl_file` grants every
subscription and leaves out what the user may not read: the log says so when the gateway's
`online` does not come back within 10 seconds, and when a broker refuses one of its
subscriptions.

What the gateway can see, it says: at start and in `check-config` it warns when it logs in
without a user name, or without TLS to a broker that is not on its host or the link (then the
password, the messages, the positions and the command events cross the network in the clear).
With commands configured, either is a configuration error until `[mqtt] insecure = true`
accepts it ([configuration.md](configuration.md#mqtt)). `check-config --broker` also logs in a
second time without credentials and warns when the broker takes that client: then only its
ACL keeps anyone who reaches it off the gateway's topics.

The default client id has a random part per start (`meshcore-home-gateway-radio1-1a2b3c4d`): a
broker drops a client when another one connects with its id, so a fixed id that anyone can read
off the topics would let any client of the broker take the gateway offline. An ACL that names
clients matches the prefix `meshcore-home-gateway-`. A client that floods `homeassistant/status`
with birth messages cannot postpone the gateway's announcement after Home Assistant's own, nor
make it announce more than every 30 seconds; the log names the topic when more than 5 come in a
minute.

paho reads every message completely before the gateway can check its size (1 KiB for a send
request), so a client could exhaust the gateway's memory with one huge request. If no other
client on the broker needs large messages, cap them in `mosquitto.conf`, for example
`max_packet_size 65536`.
