# Design: Home Assistant and the dashboard

Part of the [design](design.md), sections 6.7 and 6.13: what the gateway announces to Home
Assistant and how, and the dashboard it generates.

## 6.7 Home Assistant

The bridge publishes one device-based discovery document for itself
([ADR 0010](decisions/0010-home-assistant-through-mqtt-device-discovery.md)) and one for each
contact ([ADR 0017](decisions/0017-contacts-on-the-radio-each-with-its-own-device.md)); entities
and example automations are in [`home-assistant.md`](home-assistant.md).

| Entity | Platform | Source |
| --- | --- | --- |
| Radio link | `binary_sensor` (connectivity) | `state` → `radio`; the radio's static facts as attributes |
| Battery | `sensor` (voltage) | `state` → `battery_v` |
| Airtime last hour | `sensor` (duration) | `state` → `airtime_1h_s` |
| Airtime available | `sensor` (duration) | `state` → `airtime_available_s`; the attribute `budget_s_per_hour`, since 2.3 also `burst_s` and `burst_source` (`configured` or `derived`) |
| Queue | `sensor` | `state` → `queue` |
| Gateway degraded | `binary_sensor` (problem) | `state` → `health.degraded`; the health section as attributes |
| Last packet RSSI, SNR | `sensor` (signal strength), disabled by default | `rx` (only with `publish_rx_log`) |
| Message | `event` (`contact`, `channel`) | `received` |
| Delivery | `event` (delivery states) | `delivery` |
| Message history | `sensor` (timestamp), its own availability | `history` → the newest message's `at`; the document as attributes |
| Messages on their way | `sensor`, its own availability | `pending` → `total`; the document as attributes |
| Refused commands | `sensor` (timestamp), its own availability, only with command words | `refused_commands` → the newest `commands[0].at`; the document as attributes |
| Configuration | `sensor` (timestamp), diagnostic | `config` → `started_at`; the settings in effect and, since 2.3, the `review` section as attributes, read only |
| Command | `event` (configured words) | `command` |
| Send to *alias* | `notify`, one per target | `send/<alias>` |
| Write to *alias*, Send what is written to *alias* | `text`, `button`, one pair per target not in `hidden_targets`, QoS 0 | `homeassistant/draft/target/<alias>` → `text`; → `…/request` |
| Write, Send what is written | `text`, `button` on each companion's device that is no contact target, QoS 0 | `homeassistant/draft/contact/<key>` → `text`; → `…/request` |
| Contacts, Nodes heard | `sensor` | `contacts` → `total`, `nodes` → `total`; since 2.3 *Nodes heard* takes the `nodes` document as its attributes (#173) |
| Contact, New node | `event` | `contact`, `node` |
| Noise floor, Radio transmit time last hour, uptime and packet counters | `sensor`, diagnostic; the counters disabled by default | `stats` |
| The activity counters (*Direct messages received* … *Telemetry answers*) | `sensor`, diagnostic, `total_increasing`, enabled: their long-term statistics are the counts per day | `counts` |
| Contact with remote access, Companion position in adverts | `binary_sensor` (problem) | `contacts` → `remote_cli_total`, `advert_carries_position_total`; since 2.3 those that are `recent` (heard within the last day) as the attributes `recent`, `recent_total` |
| Look-alike node heard | `binary_sensor` (problem) | `nodes` → `look_alike_total` |
| Show hidden contacts | `button` | → `homeassistant/show_hidden` |
| Send advert nearby | `button`, QoS 0; unavailable while the gateway is offline or the radio not connected, and with `[homeassistant] radio_controls = false` or `controls = false` (announced, never removed) | → `advert/send` ([ADR 0033](decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)) |
| Advert nearby | `event` (`sent`, `refused`, `failed`) | `advert` |
| Add heard node | `select`, its own document | the heard nodes' labels → `homeassistant/add_node` |
| Add contact (key or link) | `text`, its own document | → `add_contact` |
| Remove from radio | `button` on each contact's device | → `contacts/<key>/remove` |
| Remove and delete | `button` on each contact's device | → `contacts/<key>/remove`, `{"forget": true}` (ADR 0037) |
| Telemetry status | `sensor` (enum), diagnostic, attribute `reason` | `state` → `telemetry`, `telemetry_reason` |
| Telemetry airtime last hour, Telemetry mesh airtime last hour | `sensor` (duration), diagnostic, disabled by default | `state` → `telemetry_airtime_1h_s`, `telemetry_mesh_airtime_1h_s` |
| Telemetry | `event` (`answered`, `unanswered`) | `telemetry` |
| Telemetry | `switch`, configuration, on each companion's device | `contacts/<key>` → `telemetry_excluded`; → `contacts/<key>/telemetry` |
| Telemetry state | `sensor` (enum) on each companion's device | `contacts/<key>` → `telemetry_state` |
| Position in adverts | `binary_sensor` (problem) on each companion's device | `contacts/<key>` → `advert_carries_position`; since 2.3 `advert_heard_at` as an attribute |
| Heard (2.3) | `sensor` (enum) on each companion's device, and on each contact of a type the gateway asks | `contacts/<key>` → `presence`; `recent` as an attribute |
| Last known position (2.3) | `sensor` (timestamp), icon `mdi:map-clock-outline`, on the same devices | `contacts/<key>` → `position_reported_at` while `position_state` is `ageing` or `last_known`; coordinates as attributes only while `last_known` |
| Position | `device_tracker` on the same devices; since 2.3 announced from the start | `contacts/<key>` → coordinates; since 2.3 available while `position_state` is `current`, `ageing` or `fixed`, with `motion` and `motion_since` as attributes |
| Battery, MCU temperature, a sensor per reading | `sensor` (their class and unit, state class `measurement`) on a companion's device, with its first answer that carries them | `contacts/<key>` → `battery_v`, `mcu_temperature_c`, `readings`; available while `telemetry_current` |

All entities share the availability topic, so they become unavailable when the bridge is offline,
except *Message history*, *Messages on their way* and *Refused commands*: the availability of each
is any message on its own topic, `history`, `pending` or `refused_commands`, which the gateway
never clears, so they stay readable while the gateway is offline.
The document names the radio's model, firmware and key once the radio is known and is sent again
when they change; unknown fields are left out, because Home Assistant rejects a document with a
null device field. Components of an earlier run that the configuration no longer has are
removed: Home Assistant removes a component only when it is sent as `{"p": <platform>}` and only if
it has discovered it since its own start, so each announcement first sends a placeholder under the
old unique_id (it binds a leftover entity, or creates one for a moment), then the removal. The
state file keeps these removals pending for 30 days, because the gateway cannot tell when Home
Assistant has received them. The placeholders are enabled: when Home Assistant removes a disabled
entity, it clears the whole device's discovery topic itself. The gateway subscribes to that topic
and announces again when Home Assistant clears it.

Since 2.3 at most one entity of a contact carries coordinates at a time: the tracker while its
position is current, ageing or fixed, and *Last known position* while it is last known
([ADR 0035](decisions/0035-the-companion-state-model.md)). Home Assistant's map shows every entity with `latitude` and `longitude`, and
a `person` reads only device trackers, so the last known position appears on maps and never moves
a person. Both new sensors are announced with the device, enabled, and never removed, as every
contact component ([platform notes](platform-notes.md#home-assistant-mqtt), a disabled entity).

Each contact's device (`mqtt/contact_devices.py`) sits on its own topic one level below the
gateway's device ID and follows the radio's table: it is announced after a table read, updated
when its document changes, and removed with placeholders first and then an empty document, once
more after Home Assistant's next birth message if it may not have been running. Its components
exist only with data (sending for companions, messages for companions and room servers, the
tracker once a position is known, the telemetry switch and state and *Position in adverts* for
companions, battery, MCU temperature and up to 16 readings with an answer that carries them) and
are never removed one by one; only the tracker has coordinates. The tracker of a position from
telemetry and the telemetry sensors are available only while the answers are current
([ADR 0024](decisions/0024-telemetry-values-in-home-assistant-expire.md)); the device and state
classes are interface and recorded in the snapshot. Entity IDs use a slug of the contact's name kept from its first appearance, also when
it comes back within 90 days of leaving the table (at most 1 000 slugs of contacts that left are
kept, the newest; CODE-003). The device takes the contact's name as the gateway publishes it:
canonical by default ([design §6.14](design.md#614-untrusted-text)), with the key's first 8 digits
when the gateway's device or a contact whose device came first has a name that reads the same,
`AIice` beside `Alice` too (SEC-007, [ADR 0034](decisions/0034-untrusted-text-from-the-mesh.md)). A name that changes renames the device,
unless a user renamed it in Home Assistant; the entity IDs keep their slug. The gateway subscribes to these topics: an empty document it did not send is the user
deleting the device in Home Assistant, and the contact stays hidden there until it leaves the table
or is shown again. At most `homeassistant.contact_devices` contacts get a device; one keeps its
device while it stays in the table, and free places go to protected contacts, favourites,
companions and the most recently heard, in that order.

The drafts of the chats (`drafts.py`, [mqtt-api.md](mqtt-api.md#drafts-of-home-assistants-chats-homeassistantdraftkindchat))
are Home Assistant's controls for writing, then sending: the gateway holds one draft per chat in
memory and publishes it retained; the text entity and its button publish `{"text": …}` and
`{"send": true}` on the chat's one request topic at QoS 0, so the broker keeps their order and a
press made while Home Assistant's link is down is not sent later. The MQTT adapter hands both to
the drafts part through callbacks, on the event loop in the order they came (`wiring.py`), and a
press goes to the outbox's `accept` at once, with no wait. The text's `max` is the room of a text
to the chat in bytes (`discovery.text_room`); a lower one, after the radio's name became known or
changed, cuts a longer draft, which goes out before the discovery: Home Assistant writes the state
again as it takes the discovery and raises for a state longer than `max`. A companion's pair is
announced only for a key that is no contact target, hidden or not; one announced before the key
became a target stays, always unavailable (the keep rule, and the never-published availability of
`controls = false`).

The controls that add contacts (`mqtt/manage_entities.py`) have a discovery document of their own,
`…/manage_contacts/config`, whose components join the gateway's device: the select's options exist
only in discovery and follow the heard nodes, sent at most every 30 seconds but at once when a
contact joined or left the table, and at most 10 changes at once, then one a minute, also with
announcements and from a fresh start, which begins with 2 (Home Assistant warns from the 101st
change of an entity's capabilities within an hour, counts across the gateway's restarts, and writes
its entity registry for each); the main document with its placeholders is not sent again for them.
A label puts 12 and 8 key digits before the name, so no name can push the digits aside; the gateway
resolves a label against the heard nodes and the contacts as they are when the request arrives. The
text's pattern takes keys and contact links only: the field ends at 255 characters, and a contact
card cut there would still parse, with a cut name. The select, the text and each contact's remove
button are available while the gateway is online, the radio connected and management on (on
firmware the gateway is tested with, as the worker requires), the button also only for a contact
that is not protected; templates read keys that older documents lack with `is defined`, `is true`
or `.get()`, so retained documents of an earlier version read as unavailable without a warning.
Option changes wait while the broker is away: the reconnect announces the current ones, or, with no
change left in the budget, those sent before, and the current ones within a minute. Components of
the controls' document that a later version drops are removed like those of the main document; the
state file keeps them apart.

How an announcement replaces what an earlier run announced, and how a deleted device is noticed
(all through the broker; discovery messages are not retained):

```mermaid
sequenceDiagram
    participant G as gateway
    participant H as Home Assistant
    H->>G: birth: online on its status topic
    Note over G: announces after a short delay, at most every 30 s
    G->>H: the gateway's device: its components,<br/>and placeholders under the old unique IDs
    G->>H: the same, the old components as {"p": platform}: removed
    G->>H: the controls' document, each contact's device
    H->>G: an empty document on a contact's topic that the gateway did not send
    Note over G: the user deleted the device: the contact stays hidden<br/>until it leaves the table or is shown again
```

## 6.13 Dashboard

`meshcore-home-gateway dashboard` writes one Home Assistant dashboard for the gateway it runs
beside ([home-assistant.md](home-assistant.md#dashboard)), as
[ADR 0021](decisions/0021-generated-dashboards-for-desktop-and-mobile.md) decided, with only the
cards Home Assistant has. 2.0's dashboard, the first part, used only the entities the gateway had
anyway; since 2.1 the gateway announces entities for it, the message history, the messages on
their way, a draft and its *Send* for each chat and the configuration
([§6.7](#67-home-assistant)), and the dashboard needs Home Assistant 2026.10 or later
([ADR 0031](decisions/0031-household-chat-problems-and-settings-on-the-generated-dashboard.md)). No setting was added for it.

* **Views:** 2.0 had four tabs, *Overview*, *Messages*, *Contacts* and *Map*. Since 2.1 there are
  three tabs: *Overview* (a status line in a colour that names the first problem, a card for each
  problem while it exists, with what to do, the latest chats, where everyone is), *Chats* (every
  chat with its newest message, and all messages as one thread) and *Contacts* (the contacts by
  their devices, the sensors' readings, each switch *Ask for position and battery*,
  *Add or remove* with each contact's *Remove*, which asks first, the nodes heard nearby). Since
  2.2 *Let someone add this home* has, under the QR code, *Advert to radios nearby* with *Send*
  and the line that says what became of the last advert for 10 minutes: its purpose is the QR
  code's, a neighbour adding this home, so it stands where a household member looks for that
  ([ADR 0033](decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)). The other
  pages have no tab (`subview: true`): a page for each chat, *Map* (the contacts' trackers with
  24 hours of traces), *Gateway* (health, the radio, its settings, the latest event of each
  kind), *Settings* (the configuration document, read only) and *Help*. A row of links under
  *Overview*'s status line opens *Map*, *Gateway*, *Settings* and *Help*, the map first: its
  other links, under *Where everyone is*, come below everything on a phone, and with them the map
  seemed gone (2.1.1). All are sections views, which reflow on a phone, so there is one variant;
  cards show by conditions on states and on templates, which the frontend evaluates since Home
  Assistant 2026.10.
* **A companion no longer heard** (#168, 2.2.1, 2.3): a companion's state takes precedence over
  older facts about it. In 2.2.1 the dashboard decided it alone, from each companion's *Last
  heard* and the gateway's start. Since 2.3 the gateway decides it ([ADR 0035](decisions/0035-the-companion-state-model.md)):
  of the companions whose adverts carry their position, those it heard within the day while it
  listened are `recent`, an attribute of *Companion position in adverts*; the time it was
  stopped or its radio was away is no silence, so the dashboard needs no rule of its own for a
  start. A silent companion leaves the problem *a position broadcast to everyone*, since most
  likely it broadcasts nothing now; the card of that problem, which since 2.2.1 names who and
  what to do, not the problem again, lists it as not heard for so many days, since when, with
  the fact that its adverts carried its position until then, muted, or as not heard yet. With
  only silent companions the card is a blue note. The status line and the card decide it by the
  same lines, which a test compares. Beyond the gateway's list the recent ones count, which the
  gateway counts too; an index of a gateway before 2.3 has no `recent`, and every companion
  counts: the list errs to warn (ADR 0025). The advert's own time is not in Home Assistant, so
  the time shown is when the companion was last heard (*Last heard*, which catches up to the
  last report once the companion is quiet). The limit: an advert the radio took whose report
  did not reach the gateway, such as one dropped over TCP or taken while the link to the radio
  was down, is no report, so the gateway takes the companion for silent until it is heard again;
  the card's fold says to send an advert from a device listed as not heard that is on.
  *Contacts* says for each contact under *Last heard*, after the time, how long it was not
  heard while *Heard* says it is quiet, and *not yet* for one never heard. The rows of the other cards follow with the
  positions of 2.3.
* **Writing:** 2.0 offered the guide's script *Mesh message* (`script.mesh_message`) as a form
  in a tile, with a hint while the script was missing. Since 2.1 each chat page ends in the
  gateway's draft of that chat, the text entity *Write to …*, and its button *Send*: the gateway
  keeps the draft until it is sent ([home-assistant.md](home-assistant.md#dashboard)). The
  script stays for automations. The field and *Send* are the view's footer, which stays at the
  bottom of the screen; why the gateway refused a *Send* stands right above the thread, not in
  the footer: the frontend caps the footer at a quarter of the screen, and the refused line on
  top of the field pushed *Send* below a phone's screen. Under the thread, as in 2.1.0, the
  footer covered the line until the page was scrolled (#143); above it, its place depends on
  neither the thread's length nor the screen, and while it shows, the thread starts lower by its
  height ([platform-notes.md](platform-notes.md#home-assistant-dashboards)).
* **A companion's state** (2.3, [ADR 0035](decisions/0035-the-companion-state-model.md)). One macro maps *Heard*, the position state
  and the advert fact to words and marks, and every card that names a companion uses it.
  Precedence, highest first: the gateway offline or its radio away (one line at the top, no
  companion raises a problem); a former contact (on its chat page); `long_quiet`; `never`; the
  advert fact while the companion is `recent`; `quiet`; the other facts (the battery, the
  position's age, an advert fact once the companion is not `recent`); `heard`. The highest is the
  one message; what lies below it shows muted with its age. So the advert fact is a problem while
  the companion was heard within the last day, `quiet` included, as 2.2.1 decided. The row reads
  the contact's `recent`, and the *Overview* problem the gateway's `recent` attribute, which
  counts the same output of `core/companion.py`. *Where everyone is* says "since 10:31" for a
  current position, "position from 10:31" in small print for an ageing one, "last known 3 h ago"
  in small print for a last known one, with the zone it lies in, and "no position" with the
  reason in the fold; a contact without *Last known position* (a gateway before 2.3, a repeater)
  keeps the words of 2.2. The map lists each
  companion's *Last known position* beside its tracker, with `color: blue-grey` and
  `label_mode: icon`. Every icon has a word beside it. The marks on every card, and the *now* and
  *trips* maps, come with the redesign in 2.4.
* **What changes while the dashboard stays** comes from Markdown templates over the device
  registry: the contacts of this gateway (the contact devices whose via device is the gateway's),
  the heard nodes, the last contact event. What a card needs as fixed IDs is written when the
  dashboard is made: the gateway's entity IDs from `mqtt.node_id`, and from the state file
  (`ha_contact_devices`, read only) the map's trackers (the announced contacts with a position)
  and the contacts' switches and buttons (IMP-049; a contact announced later needs the dashboard
  made again, as for the map), and since 2.1 the chat pages, one for each target and each
  contact with a device. A hint names a tracker of this gateway whose contact's key no listed
  tracker has.
* **The template** is `src/meshcore_home_gateway/dashboard.yaml`, package data like the catalogs,
  filled in as text, without a YAML parser (ADR 0005): `@gw@`, `@node@`, `@version@` (which
  the cards compare whole with the gateway's), `@guide@` (the address of the guide of this
  version), `@decimal@` (the decimal mark of the dashboard's language, which each card's `num()`
  writes in place of a number's point), `@clock_off_s@` (the seconds the radio's clock may be off
  before the gateway's finding names it, which every card that tells the clock off compares
  with), `["@trackers@"]` (the map's trackers), `["@map@"]` (the map
  card's entities: the trackers, then each companion's *Last known position* in blue-grey with its
  icon, ADR 0035), `["@chats@"]` (the chat pages, JSON objects
  that Jinja reads) and `["@models@"]` (each model of a contact's device with its node type).
  2.0 also filled in how the contacts' entity IDs begin; the cards of 2.1 find the contacts by
  their devices, and the lists' items carry the IDs. Since 2.1, comment lines repeat lines for each item
  of a list, `# @each <list>` … `# @end`, for `chats`, `switches` (the contacts' switches
  *Telemetry*) and `removes` (their buttons *Remove and delete*), with the item's fields as
  `@<list>.<field>@`, each value checked against its pattern first; and keep lines,
  `# @if <flag>` … `# @end` with an optional `# @else`: `# @if trackers` while the map lists a
  tracker, a list while it is not empty, a field inside its list's `# @each` while it is not
  empty. Texts are marked `_("…")` with `msgctxt "dashboard"`. A marked whole YAML value becomes
  a quoted scalar, whose only field is `{name}`, the title of the item of a `# @each`; a marked
  text inside a card's content becomes the text, `{node}` and `{version}` filled in, any other
  field the Jinja variable of that name. The same inputs give the same bytes.
* **Translations of its texts** are used only when they hold no Jinja, HTML, Markdown link or
  address (`{{`, `{%`, `{#`, `<`, `>`, `@`, `](`, `://`, `www.`, `_("`), no control, format, line
  or paragraph separator character, no full stop and letter right after a field, and only the
  fields of the English text; else the English text. They are checked as written, before
  `{name}`, `{node}` and `{version}` are filled in, so a value (a title from a node's own name)
  can neither stop the dashboard nor turn a translation into the English text. The catalog check
  applies the same rule (`dashboard.FORBIDDEN`, `dashboard.UNSAFE`).
* **Values from the mesh are text.** Every value a card reads from a state, an attribute or the
  registry (message texts, names, labels, versions, the contact link) goes through the card's
  macro `m`, which turns line breaks into spaces and escapes, onto a line that is one `<div>`,
  `<table>` or `<details>` element: a CommonMark HTML block, which a blank line would end; or into
  the `data` attribute of an `<ha-qr-code>` element, which opens no block, so a value is inert
  there only inside the tag ([development.md](development.md#translations), rule 2). The
  alerts carry only our texts and integers. Machine values of a closed list (delivery steps,
  telemetry states, contact events) are mapped to texts, with the value itself, through `m`, for
  one added later; so are the reason codes the API documents for deliveries, contact
  requests (IMP-049) and refused commands. A reason added later, and the radio's own refusals (`error_<code>`,
  `not_found`), stay codes, in `<code>`.
* **One class of characters, and the frontend checked** (2.3,
  [ADR 0034](decisions/0034-untrusted-text-from-the-mesh.md)). The characters `m` removes are the class of `core.untrusted`, which a test
  compares with each copy ([design §6.14](design.md#614-untrusted-text)). CI checks what the
  frontend makes of each card: a copy of its Markdown pipeline, with the `marked` and `xss`
  versions of the frontend that each pinned Home Assistant series uses, renders the contract
  test's cards with the hostile corpus. It fails on an element the card's Markdown did not hold as
  HTML, or on an address the template did not write, and a test fails when Home Assistant pins
  another frontend.
* **Interface:** the command is the only growth (`cli > commands > dashboard`); the dashboard's
  content is not an interface, the entity IDs it names are.

Where the dashboard departs from ADR 0021:

1. The template lives in the package, not in `home-assistant/dashboard/`: a file outside it
   reaches neither the zipapp nor the wheel.
2. The map shows the contacts' trackers only, no heard repeater without a contact: the gateway
   keeps no stranger's position ([mqtt-api.md](mqtt-api.md#nodes-heard-nodes)), and keeping
   them was rejected in the review of 2026-11 (IMP-049).
3. Times and counts are formatted in the templates: a Markdown card cannot hand a value to the
   frontend's formatter. The tiles still format their own values. 2.0 showed relative times
   ("5 min ago") and no clock time; since 2.1 the cards show a time as a history does, "10:31",
   "yesterday 10:31" or "22 Oct 10:31", in Home Assistant's time zone.
4. The version card of 2.0 said that the versions differ, not which is newer; since 2.1 it shows
   only for another major or minor version and says which of the two to update; since 2.3 it
   shows for any other version, a patch release too, and asks for the dashboard again: one
   rule, make the dashboard again after every update.

Deferred: release files per node and language, `--language` and `--output`, a second variant,
more languages, a colour legend, a list of the gateways on the broker, and the right tracker IDs
when the contacts of two gateways share a name. 2.1 added what 2.0 deferred besides: a message
history, the gateway's own entities to write with, and the settings and help views.
