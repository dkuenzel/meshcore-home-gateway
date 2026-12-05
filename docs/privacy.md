# What the gateway keeps

The gateway records what its radio hears, for the household: its messages, its companions'
positions and readings, its contacts and the nodes around the house. Part of that is about people
outside the household: everyone in range whose radio sends adverts, and everyone who writes on a
channel the radio has the key of, such as the *Public* channel, whose key is in every firmware.
This page lists what is kept, where, for how long, and how to switch each part off.

Data protection law usually exempts what a household keeps for itself (in the EU, Art. 2(2)(c)
GDPR); the exemption does not cover what leaves the household, and the Court of Justice held that
a home camera filming public space falls outside it (Ryneš, C-212/13): recording every radio that
passes the house is closer to that than to a phone's contacts, which is why `[contacts]
heard_nodes` can keep less of strangers than its default does. This is not legal advice. Do not
post dashboards, screenshots or copies of the history that show other people's names, keys or
messages, and keep backups private and encrypted ([state and backup](deployment.md#4-operations)).
The archive of `meshcore-home-gateway backup` holds all of the state, and what `history export`
prints holds what the history holds: treat both as the history itself.

## Where

| Place | Who can read it | How long |
| --- | --- | --- |
| Retained topics on the broker (`meshcore/<node_id>/…`) | every client the broker lets read them ([securing the broker](mqtt-api.md#securing-the-broker)) | until the gateway replaces or clears them; after the gateway is removed, until you clear them (`meshcore-home-gateway retire`, [operations](deployment.md#4-operations)) |
| With `[homie] enabled`: the retained topics of the Homie device (`homie/meshcore-<node_id>/…`): its contacts' names, battery, last heard and position | every client the broker lets read them ([Homie](mqtt-api.md#homie-homiehomie_device)) | until the gateway replaces or clears them; the node of a contact removed while the gateway was stopped, and the whole device after `[homie]` is switched off or the gateway is removed, until you clear them (`meshcore-home-gateway retire` clears them also with `[homie]` off, while the broker still lets the gateway's user read and write `homie/meshcore-<node_id>/#`; by hand: `mosquitto_sub -t 'homie/meshcore-radio1/#' --retained-only --remove-retained -W 2`) |
| Events on the broker (`received`, `contacts/<key>/received`, `delivery`, `command`, `node`, `contact`, `advert`, `rx`, …) | the clients subscribed at the time | not kept by the broker |
| `history.sqlite3` in `/var/lib/meshcore-home-gateway/` | the service, and whoever has the container or a backup | per kind, below ([`[history]`](configuration.md#history)) |
| `state.json` and `telemetry-excluded.json` beside it | as the history | while the gateway needs them ([what each holds](deployment.md#4-operations)) |
| Home Assistant's recorder and `.storage/core.restore_state` | Home Assistant's users and backups | the recorder's `purge_keep_days` (10 days by default); the long-term statistics of sensors without end ([Home Assistant](home-assistant.md#privacy)) |
| The journal of the container | its administrators | journald's limits (the installer allows it 100 MB, the oldest lines go first); message texts only with `log_level = "debug"` |
| GitHub, once a day while the gateway runs with `[updates] check` on: the container's public address, the time and, from what the check asks for, whether a pre-release is installed; nothing else of the installation, the mesh or the household; the public download count of the release's `release.json` counts the checks, not who made them | GitHub, which serves the releases ([ADR 0039](decisions/0039-the-daily-update-check-and-the-update-entity.md)) | GitHub's own policy; `[updates] check = false` sends nothing ([configuration](configuration.md#updates)) |

## The household

| What | Where | How long | Off |
| --- | --- | --- | --- |
| Direct messages with contacts and messages on channels: text, the sender's name and key, signal | `received` events (a contact's also on `contacts/<key>/received`), `history` (retained) and Home Assistant's *Message history*, the history | 30 days (`messages_days`) | `[history] enabled = false` keeps no history; Home Assistant's recorder: [exclusions](home-assistant.md#privacy) |
| Contacts: key, name, type, path, when and how they were last heard, the checks of their adverts | the contacts' documents (retained), with `[homie] enabled` their Homie nodes (retained), `state.json`, the history | while they are contacts; the history's row 7 days after the last time heard | removing a contact clears its documents and its Homie node; removing it with `forget` deletes what the gateway recorded of it, a plain removal nothing else (below) |
| Whether each contact was heard lately (*Heard*: heard, quiet, long quiet, never; `recent`), from the time since its last report while the radio was connected | the contacts' documents (retained), with `[homie] enabled` their Homie nodes' `presence` (retained), Home Assistant's *Heard* of each companion, which every user of Home Assistant sees; `state.json` keeps each contact's silence and unanswered requests, and the age of its newest advert heard, no time and no position | while they are contacts; Home Assistant's recorder keeps one row per change for its `purge_keep_days` | Home Assistant's recorder: [exclusions](home-assistant.md#privacy) ([ADR 0035](decisions/0035-the-companion-state-model.md)) |
| Companions' positions and readings, from telemetry and from adverts | the contacts' documents (retained), with `[homie] enabled` their Homie nodes' `position` and `battery` (retained), `state.json` while current, the history | 30 days (`positions_days`, `readings_days`) | only the companions included are asked (`[telemetry] ask = "household"`, the default); exclude a companion from telemetry; `contacts telemetry --forget KEY off` deletes what the history has of it ([companions](companions.md#privacy)) |
| A companion's last known position, once nobody confirms it (ADR 0035) | Home Assistant's *Last known position* of the companion and its map, which every user of Home Assistant sees; the recorder keeps its states and attributes for its `purge_keep_days` (10 days by default), longer than the horizon; the retained document keeps the newest position | `[telemetry] last_known_days` (7 days by default, with the history on at most its `positions_days`); a withdrawn position shows none | `last_known_days = 0` shows none; Home Assistant's recorder: [exclusions](home-assistant.md#privacy) |
| The newest accepted command time of each sender, the time step of its newest accepted code, and the times of its wrong codes within the last hour | `state.json` | the command time without end, also after the contact stopped being a sender or was forgotten (an older command is refused as a replay); the code's time step until the contact is forgotten; the times of its wrong codes until a later wrong code finds them an hour old, or the contact is forgotten | — |
| The latest five refused commands: when, why, and the sender's key prefix, with the key and name of the contact that has it; also of senders outside the household; never the command's word, arguments or code | `refused_commands` (retained), with command words Home Assistant's *Refused commands*, `state.json` | until five newer refusals replace them | Home Assistant's recorder: [exclusions](home-assistant.md#privacy); every broker client that may read `meshcore/<node>/#` reads them |
| Messages on their way, accepted and not sent or given up yet: target, recipient's name and text | `pending` (retained) and Home Assistant's *Messages on their way*; `state.json` from the start of a stop | until each is final; in `state.json` until the next start queues them again or ends them | Home Assistant's recorder: [exclusions](home-assistant.md#privacy) |
| The settings in effect: the targets with their aliases, prefixes and suffixes and the first 8 digits of a contact target's key, hidden ones included; never hosts, passwords, keys or command words | `config` (retained) and Home Assistant's *Configuration* | until the gateway publishes it again: at the next start or radio connect | — (it holds no message and no position); every user of Home Assistant and every broker client that may read `meshcore/<node>/#` reads it |
| The radio's name, public key and clock, in an advert sent on request (*Send advert nearby*, `advert/send`, `meshcore-home-gateway advert`), by itself while *Enrolling* is open (every 10 minutes; Home Assistant's switch *Enrolling*, `advert/send` or `meshcore-home-gateway enrolling on`) or once after the radio's name changed, by itself at most 12 in any 24 hours; never a position | every radio in direct range when it goes out; their apps keep it as a heard node or a contact, and may pass it on with *Share* or an export, as anyone can the QR code | as long as they keep it | do not send it, and close *Enrolling* (switch it off, `{"enrolling": "off"}` or `meshcore-home-gateway enrolling off`), which ends by itself; `[homeassistant] radio_controls = false` makes Home Assistant's button and Enrolling's switch and button unavailable; `[radio.profile] manage = "observe"` sends none after a new name ([ADR 0033](decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md), [ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)) |
| *Enrolling*: when its window was open and until when, when the radio last sent an advert, and the times of the gateway's own adverts of the last 24 hours; the radio's own key and name at its last connect, a new name until an advert carried it, and when the key last changed; the keys of the devices added during the window and when, with, in the document, their names, presence, telemetry state and when they were last asked; never a position | `enrolling` (retained) and the attributes of Home Assistant's switch *Enrolling*, which the recorder stores again with every change of the window; the section `enrolling` of `state.json`, which alone keeps the radio's key and name and the time the key changed, and keeps the devices' keys and times; `findings` (retained) the new key's first 12 digits | the window's times until the next window, the last advert's until the next one, the gateway's own adverts 24 hours; the radio's key and name until the next connect that finds others; the time the key changed 7 days; a device's entry until the next window opens or its contact leaves the radio's table (a removal, or a forget, which writes it away at once) | — (it holds no message and no position); remove the contact, or open a new window; Home Assistant's recorder: [exclusions](home-assistant.md#privacy); every user of Home Assistant and every broker client that may read `meshcore/<node>/#` reads it ([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)) |
| Drafts of Home Assistant's chats: text a user wrote and has not sent | the gateway's memory, `homeassistant/draft/<kind>/<chat>` (retained, also in the broker's persistence file such as `mosquitto.db`) and the text entities *Write to …* and *Write* | until it is sent; emptied after 15 minutes without a change and at a clean stop of the gateway | Home Assistant's recorder: [exclusions](home-assistant.md#privacy); every user of Home Assistant and every broker client that may read `meshcore/<node>/#` reads them |
| How many messages, commands, adverts and telemetry answers the gateway handled, all of them together: when the household used the mesh, never who or what | `counts` (retained), `state.json` and Home Assistant's activity counters with their long-term statistics, per hour | in the gateway without end, from `since`; in Home Assistant's long-term statistics without end | Home Assistant's recorder: [exclusions](home-assistant.md#privacy) |

## Other people

| What | Where | How long | Off |
| --- | --- | --- | --- |
| Nodes heard but not added: key, type, the name its owner chose, when each was first and last heard, how, hops, SNR and RSSI, and how many of its adverts were heard on each of the last 7 days and whether its newest carries a position (`[contacts] heard_nodes = "full"`, the default); the history also keeps the time its last advert carried; never a position | `nodes` (retained, the last 50), `node` events, Home Assistant's *New node* (its attributes), *Add heard node* (its options name the nodes), *Nodes heard* (a count, and the `nodes` document as its attributes) and *Look-alike node heard* (keys), the history | 7 days after the last time heard, in memory and in the history; Home Assistant's recorder keeps the *New node* events and the attributes of *Nodes heard*, and `.storage/core.restore_state` the last of them and the last options of *Add heard node*, up to 20 labels with names, also in Home Assistant's backups (below) | `"keys"` publishes and keeps the key and type only, and in the history besides them when each was first and last heard, how, and the time its last advert carried; `"off"` keeps nothing but the keys of look-alikes of contacts and protected keys, and of heard nodes whose name a contact, the gateway or another heard node has (`name_taken`) ([configuration](configuration.md#contacts)) |
| Messages on the channels that are a target: text and the name the sender claims; with `[messages] publish_channels = "all"` on every channel | `received` events, `history` (retained) and Home Assistant's *Message history*, the history | 30 days | a channel that is not a target is dropped (`[messages] publish_channels = "targets"`, the default); `ignore_channels` leaves out single ones; with `"targets"` every start deletes from the history what an earlier version or `"all"` kept of the other channels and of the ignored ones, for good ([configuration](configuration.md#messages)) |
| Other people's companions among the radio's contacts | as the household's | as the household's | none of them is asked until included (`[telemetry] ask = "household"`, the default); with `"all"` exclude them ([telemetry](configuration.md#telemetry)) |
| Every packet the radio receives: raw bytes with other people's ciphertext and the positions in their adverts, and the signal | `rx` events; Home Assistant's *Last packet RSSI* and *Last packet SNR* (disabled by default) | not kept by the gateway | off unless `[diagnostics] publish_rx_log = true`: a diagnostic, it shows the packets as received, positions included |

Removing a contact takes it off the radio and out of Home Assistant. A plain removal keeps what
the gateway recorded of it: the chat in `history` and Home Assistant's *Message history*, its
messages, positions and readings in the history until they age out, whether it was included in
telemetry (added again, it is asked as before), the name its entity IDs came from for 90 days,
and the refused commands that name it until newer ones replace them. While its node counts as
heard, it is one of the nodes heard. To delete its readings and its positions from telemetry at
once, run `contacts telemetry --forget KEY off`, also after the removal, which leaves it
excluded; its messages and the positions its adverts carried stay until they age out
([what a removal keeps](home-assistant.md#adding-and-removing-contacts)).

A removal with `forget` (`meshcore-home-gateway contacts remove --forget KEY`, or
`{"forget": true}` on `contacts/<key>/remove`; also for a contact removed before) deletes what
the gateway keeps of it, for good ([forgetting a contact](mqtt-api.md#forgetting-a-contact),
[ADR 0037](decisions/0037-forgetting-a-contact.md)): its messages both ways, positions, readings
and node row in the history, its chat in `history`, its heard node, its state in `state.json`
but for what stays below, the name its entity IDs came from, its `included` mark, its key and
name in the refused commands, which keep the prefix, and of a former command sender the time
step of its newest accepted code and the times of its wrong codes. What stays either protects
someone, cannot be told apart from other people's, carries the removal out, or is outside the
gateway's reach. It protects: its `excluded` mark, the household's "do not ask"; the look-alike
memory of 24 hours, a warning without a message; the newest accepted command time of a former
command sender, which refuses a replay; and the key prefix of its refused commands, until newer
ones replace them. It cannot be told apart: channel messages, which name no key, and direct
messages the gateway could not attribute to a key. It carries the removal out: the forget's
entry in `state.json` until the forget is done, and a removal of its device that waits there for
Home Assistant's next start, at most 30 days, which is what takes the device away. Outside the
gateway: backups, the broker's persistence, the system log (journald), Home Assistant's recorder,
and Home Assistant's device and entity registries, which keep the IDs of its device and entities
with the full key, and the name, area and labels given to it, and give them back when the
contact is added again ([Home Assistant](home-assistant.md#privacy)). Should the contact
advertise again, it is a heard node as any other. A forget cannot be undone: to keep the
chat, positions and readings until they age out, remove the contact without `forget` (*Remove
from radio* on its device page, or `contacts remove` without `--forget`).

A look-alike, a node with the first 6 bytes of a contact's key, is kept even with `heard_nodes =
"off"`: it is the warning that someone could pass for that contact
([ADR 0009](decisions/0009-inbound-commands-from-allowlisted-contacts.md)). So is the key of a
heard node whose name is taken: someone may pass for a member of the household
([mqtt-api.md](mqtt-api.md#nodes-heard-nodes)).

By default the gateway keeps the names of the radios around the house, and when and how strongly
each was heard: a name is in every advert in the clear, and the times and the signal tell how often
and how near a radio is
([ADR 0032](decisions/0032-heard-nodes-kept-with-name-signal-and-time-by-default.md)). It also
counts each node's adverts on the last 7 days and keeps whether its newest carries a position, never
where: which neighbours show everyone in range where they are (#173).
To keep less, set `heard_nodes = "keys"` or `"off"` and restart: the rows the history holds lose
name, signal and advert counts at the start with `"keys"`, and go with the next hourly purge with
`"off"`.
Home Assistant's recorder keeps each *New node* event with its attributes, the name, hops, SNR, RSSI
and when, and the last one also in `.storage/core.restore_state`. *Nodes heard* holds the `nodes`
document as its attributes: the recorder stores the names, keys, times and signal of up to 50 nodes
again with every change of the document, and `.storage/core.restore_state` keeps the last of them.
It does not record the options of *Add heard node*, but it keeps the last of them, the labels of up
to 20 heard nodes with their names, in `.storage/core.restore_state` too, and so in its backups
([platform notes](platform-notes.md#home-assistant-mqtt)). An administrator who wants the heard
nodes out of Home Assistant's history, while the gateway still keeps them, adds this pattern to the
recorder's exclusions ([Home Assistant](home-assistant.md#privacy)); the `*` stands for any
`node_id`:

```yaml
recorder:
  exclude:
    entity_globs:
      - event.meshcore_home_gateway_*_node
      - sensor.meshcore_home_gateway_*_nodes
```

The second line also drops the history of the count of *Nodes heard*. The exclusion does not
reach `core.restore_state`: only `heard_nodes = "keys"` or `"off"` keeps the names out of Home
Assistant.

The gateway sends nothing it learns on the mesh back to the mesh. As the managed profile keeps
it, its radio puts no position into its adverts and answers no one's telemetry requests
([configuration](configuration.md#radioprofile)). An advert, sent on request, during *Enrolling*
or once after the radio's name changed, carries the radio's name and key to everyone in range and
never a position: the gateway refuses it while the radio
would put one in ([advert nearby](mqtt-api.md#advert-nearby-advertsend-and-advert)). Choose a radio
name that says no more than you want everyone in range to read.
