---
status: accepted
date: 2026-12-04
decision-makers: maintainers
---

# Enrolling: a household mode that ends by itself

## Context and Problem Statement

The analysis of #174 went through every setting a household could change and found that a
household changes few settings but meets a few situations, and that the most frequent one is a
new device: a handheld bought, a phone replaced, a companion flashed again. Enrolling one takes
five separate steps today (lines of the gateway at `abf9a57`, after 2.3.0a3):

1. The new companion must learn the gateway. Companions never advertise by themselves: their
   advert intervals are commented out (`examples/companion_radio/NodePrefs.h:195-196`) and
   `MyMesh::advert()` is called only from the board's user interface
   (`examples/companion_radio/MyMesh.cpp:2436-2448`,
   `examples/companion_radio/ui-new/UITask.cpp:588`). So someone shows the gateway's QR code to
   the new phone, or presses *Send advert nearby* and again after 10 minutes until the device has
   heard it ([ADR 0033](0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)).
2. Its owner adds the gateway in the MeshCore app, allows it telemetry and presses *Advert* on
   the device, so that the gateway hears it.
3. Someone finds it in *Add heard node*, among the 20 nodes heard last, ordered by name
   (`mqtt/manage_entities.py:54`, `:75-102`).
4. Someone switches *Telemetry* on for it: with `[telemetry] ask = "household"`, the default
   since 2.0.0, a new contact is not asked until the household includes it
   ([ADR 0018](0018-telemetry-pulled-from-the-households-companions.md), SEC-016;
   `state.py:631-635`).
5. Then the household waits for the first answer, without knowing whether it was asked. If the
   device was not ready when it was asked, the next try comes a day later (below).

MeshCore has its own pattern for this situation. A repeater advertises zero hop every 2 minutes
while it is factory-fresh (`examples/simple_repeater/MyMesh.cpp:904`, `:1047-1048`,
`:1303-1306`) and stops at the first save of its settings (`src/helpers/CommonCLI.cpp:160-165`);
a configured interval is 60 to 240 minutes (`CommonCLI.cpp:503-511`). Zigbee2MQTT's *Permit
join* is a switch that turns itself off after its time. Community threads oppose companions
that advertise by themselves (airtime), and a repeater boot loop once flooded adverts (#174's
research). So any advert the gateway sends by itself must be zero hop, limited in time, capped
and safe across restarts.

On 2026-11-15 the maintainer decided *Enrolling* in outline (decision 3 of the 2.3 plan,
[design §13.1](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/design.md#131-release-23-the-foundations-and-updates-that-ask)): behind
`radio_controls`, kept across restarts, its adverts zero hop and never with a position, one
zero-hop advert after a new name inside the daily cap, and only a suggestion after a new radio
key; a device added during the window is asked at once, the device's own permission stays the
consent, and the per-person switch undoes it. This record decides how it is built: the window,
its numbers, what it publishes and stores, and how it reaches every front end.

## Decision Drivers

* The observer reveals nothing but its name and key: never a position, never a flood
  ([ADR 0014](0014-the-gateway-as-the-households-mesh-observer.md),
  [ADR 0020](0020-managed-radio-profile-for-the-observer.md), ADR 0033).
* Bounded airtime, messages first
  ([ADR 0008](0008-outbound-safety-targets-airtime-budget-deduplication.md)): every advert
  passes ADR 0033's checks.
* Safe across restarts: a restart (an update, the restart at a quiet moment after Debian replaced
  Python, a crash loop, also with a state file that cannot be written) neither ends a window
  early nor grants an advert.
* Consent: a device answers only if its owner allows it, and the household's "do not ask" wins
  ([ADR 0018](0018-telemetry-pulled-from-the-households-companions.md),
  [ADR 0037](0037-forgetting-a-contact.md)'s kept `excluded` mark).
* No administrator step at the update: no new setting, no new broker ACL line, nothing for the
  update review
  ([ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md), #185).
* One step for the household, and it sees each step and when the new device answers, with its
  presence from [ADR 0035](0035-the-companion-state-model.md).
* Every front end has the same rules; documents carry machine values
  ([ADR 0015](0015-provider-neutral-documents-on-the-bus.md)); interfaces only grow within 2.x
  ([ADR 0023](0023-public-interfaces-kept-by-a-snapshot.md)).
* Names from the mesh are untrusted text, shown key first
  ([ADR 0034](0034-untrusted-text-from-the-mesh.md)).
* Little machinery: no new timer, one advert path, numbers fixed in the code.

## Considered Options

The mode:

* A window that ends by itself: the radio advertises zero hop every 10 minutes, new devices come
  first, and a device added meanwhile is asked at once.
* The advert button alone, as in 2.2 and 2.3.0a3.
* A persistent advert interval, a setting of the configuration.
* A window without adverts: new devices first and asked at once, the QR code for the rest.

A device added during the window that has not answered:

* Asked again at each of its adverts while the window is open.
* Asked once, as ADR 0018 schedules it.

The request:

* A key `enrolling` in a JSON request on `advert/send`.
* A topic of its own, `enrolling/set`.

After a new radio key:

* A finding that suggests *Enrolling*.
* An advert at once, as after a new name.
* Nothing.

## Decision Outcome

Chosen options: "a window that ends by itself", in which a device added "is asked again at each
of its adverts", requested with "a key `enrolling` on `advert/send`", and "a finding" after a new
key. The window is the only option that makes enrolling one step without spending airtime while
nobody enrols; asking again at the device's advert keeps the promise "asked at once" when the
device was not ready yet, without a timer; the key on `advert/send` needs no new broker right,
because Enrolling is the right the household already has (making the radio advertise) used for a
while; and a finding leaves a new identity's announcement to a person, as decided.

### The window

* **One window at a time, 30 minutes.** `on` opens it for 30 minutes from now. `extend` adds 30
  minutes, up to 2 hours after its start; while it is closed, `extend` opens it as `on` does.
  `off` closes it at once. `on` while open and `off` while closed change nothing.
* **It ends by itself** at its end. Its start and end are wall times, kept in the state file, so
  a restart resumes it, and the time the gateway was stopped counts: a window whose end passed
  while the gateway was stopped is closed at the start. An end more than 2 hours ahead of the
  host's clock closes it. How stored times meet a clock that steps is the state file's rule
  (below).
* **What it does while open**: the radio advertises (below), the nodes heard since it opened come
  first in *Add heard node*, and a device the household adds is asked at once. Nothing else
  changes: the radio's settings and contacts, the managed profile and the telemetry schedule of
  other contacts stay as they are.
* **No setting.** The numbers are constants of the code, as ADR 0035's thresholds, each with its
  reason beside it; changing one is a decision.

### The adverts

* **Through ADR 0033's path.** Enrolling hands the advertiser a request of its own. The same
  checks (firmware, position policy, name, the 10 minutes, messages waiting, the budget and its
  reserve for an alert, the clock), the same claim at the radio's lock and the same worker apply.
  The gateway writes `SEND_SELF_ADVERT` (7) without its flood byte, which the firmware sends zero
  hop (`examples/companion_radio/MyMesh.cpp:1297-1316`, `src/Mesh.cpp:717-726`); no node passes
  a zero-hop packet on (`src/Mesh.cpp:78-110`, `:344-357`). It carries no position while the
  radio's advert location policy is 0, whatever latitude and longitude the radio holds
  (`MyMesh.cpp:1299-1303`, `src/helpers/BaseChatMesh.cpp:21-41`,
  `src/helpers/AdvertDataHelpers.cpp:4-11`); with any other policy the advertiser refuses it
  (`advert_location`). The policy it checks is the one `SELF_INFO` reported at the connect
  (`advertiser.py:158`; byte 45, `MyMesh.cpp:1100`).
* **Every 10 minutes.** The first goes when the window opens; then one at the status tick after
  the 10 minutes since the last advert of any source (a press of *Send advert nearby* counts).
  The tick is the bridge's existing loop, every 60 s, or 30 s under the unit's watchdog
  (`bridge.py:365-385`): no new timer. So a window of 30 minutes sends at most 3 adverts, one of
  2 hours at most 12.
* **At most 12 in any 24 hours** of the gateway's own adverts: Enrolling's and the one after a
  new name. Presses of *Send advert nearby* and requests on `advert/send` are not counted: each
  is a person's act, and ADR 0033 bounds them by its 10 minutes. A window that opens with the cap
  spent still opens; its adverts wait, and the document says when the cap frees one.
* **Stored before it goes.** The claim at the radio's lock puts the advert's time into the state
  file and writes the file, together with the budget's level, which the charge writes anyway
  (`state.py:1116-1142`), before the command is written. Only a write that succeeded claims one
  of the gateway's own adverts. `JsonStateFile.flush()` never raises: it keeps a change it cannot
  write in memory and returns False (`state.py:89-112`). Then the claim withdraws the advert and
  the document says `state_file`, as the command ledger must be on disk before a command goes out
  (`state.py:51-56`). So a crash loop never grants one more, also with a full disk. A press keeps
  ADR 0033's behaviour: it is not withdrawn, and while the file cannot be written its time is
  kept in memory only. A radio error, with which the radio built no advert, takes the time back,
  as it gives the airtime back; if that write fails, the time stays, which errs to fewer adverts.
* **The 10 minutes survive a restart.** The time of the last advert written, of any source, is
  stored with them, and the advertiser starts its 10 minutes from it at the start; within a run
  they stay on the monotonic clock. This amends ADR 0033, whose 10 minutes were kept in memory
  only (`advertiser.py:55`, `:94`): a restart no longer allows an advert at once.
* **A refused attempt waits, without asking the radio.** The checks before the radio (the radio,
  its firmware, policy and name, the 10 minutes, the cap, messages waiting, the budget) are tried
  again at each tick; they cost nothing. The gateway's own attempts take no token of the
  requests' radio work (`advertiser.py:62-64`, `:148`), which stays the requests': the 10 minutes
  bound them. When the worker refuses one after reading the radio's clock (`clock_unknown`,
  `clock_ahead`), the next attempt waits 10 minutes, as after an advert written. So a radio clock
  that stays ahead (more than an hour, or with `set_clock = false`;
  [design §6.1](../design.md#61-radio-session)) costs one read of the clock every 10 minutes,
  and a person's press meanwhile gets its own reason. The reason goes into the document
  (`advert_waiting`), published when it changes, not into an `advert` event, so messages waiting
  for a minute do not fill the event's history. `sent` and `failed` are published as `advert`
  events, as for a request, with the new key `source` and an `id` the gateway makes (8 hex
  digits), never a request's.
* **Why 10 minutes and 12.** ADR 0033's spacing is safe beside its clock check: an advert stamped
  up to 60 s ahead never blocks the next one. MeshCore's 2 minutes would cost 30 adverts an hour,
  39 s at EU/UK Narrow for a name of 31 bytes (1.30 s each), more than the default message budget
  of 36 s an hour; 10 minutes cost at most 7.8 s an hour, as ADR 0033's button may. 12 is one
  window of 2 hours, or four of 30 minutes, about 16 s of airtime a day at EU/UK Narrow. The
  radio's own duty-cycle limit, `1 / (1 + factor)` of each hour (10 % in the 10 % sub-band under
  the managed profile), is far above that (`src/Dispatcher.cpp:25-27`, `:38-52`, `:281-288`,
  `src/Dispatcher.h:173`; `core/profile.py:63-82`).

### After a new name, after a new key

At each connect, after the managed profile's writes, the gateway compares the radio's key and
name with those it stored at the last connect.

* **No stored key** (a new installation, the update into 2.3.0a4): both are stored; nothing else.
* **The same key, another name**: one advert is due, so that companions in range that have the
  radio as a contact take the new name; a node changes a stored name only from a newer advert
  (`BaseChatMesh.cpp:129-139`, `:189-198`). It goes through the same path at a tick, counts in
  the daily cap, and is tried until it goes. Any advert written after the change brings the new
  name, so it settles the due one. A newer name replaces it; a new key drops it.
* **Only where the profile writes** (tested firmware with `manage = "auto"`, or `"always"`), as
  ADR 0035's clear of a contact's position: under `"observe"` the gateway leaves the radio to
  others and sends nothing by itself; the new name is stored and nothing is due.
  `radio_controls` does not govern it: that setting keeps Home Assistant's users from making the
  radio advertise, while MQTT and the command line keep working
  ([configuration.md](../configuration.md#homeassistant)). The name advert is no user's act but
  the gateway's, where #174's analysis put it ("decided by the gateway"). `manage = "observe"` is
  the way to stop it, as for the clear.
* **Another key** (a factory reset, a replaced radio): no advert. The finding
  `radio_key_changed` ([ADR 0040](0040-findings-as-codes-where-the-household-is.md); level
  `warning`, where `meshcore_app`, value `key`, the new key's first 12 digits) says: if the radio
  was reset or replaced on purpose, add the household's companions here again (the gateway adds
  its targets and command senders back itself, `protect_contacts`) and open *Enrolling*, so that
  they add this home; if nobody did, ask the administrator first, because over TCP another host
  can pose as the radio (threat model T5). It lasts until a window opens, for at most 7 days from
  the change; its `since` is, as for every finding, when this run first found it. Every
  companion keeps the old key as a contact; a new identity is announced only when a person
  decides that it should be.

### New devices first

While a window is open, *Add heard node* offers first the nodes whose advert the gateway heard
since the window opened, newest first, then the others as today. Its options stay the 20 nodes
heard last (`NODE_OPTIONS`), each label key first, look-alikes left out and taken names marked
([ADR 0032](0032-heard-nodes-kept-with-name-signal-and-time-by-default.md), ADR 0034). With
`heard_nodes = "keys"` they come first too, by their digits; with `"off"` there are none, and a
device is added by its key or contact link. The `nodes` document is unchanged: a front end tells
the window's nodes by `heard_at` against the window's `started_at`.

Two cases where this step does not serve, and the block says so:

* **A radio that adds contacts by itself.** The firmware's default is automatic adding
  (`manual_add_contacts` 0, `NodePrefs.h:23`), which the managed profile turns off
  (`core/profile.py:63-82`) and `manage = "observe"` may leave on. Such a radio makes the new
  device a contact as soon as it hears it, so it is never offered and never counts as added
  during the window, and telemetry waits anyway (`telemetry_reason` `auto_add`,
  `telemetry_poller.py:773-779`). The block names the pause and the administrator.
* **Strangers' adverts.** Anyone in range can send adverts under invented keys during the window
  (T1); shown newest first, they can push the new device out of the 20 options. The block then
  offers *Add contact (key or link)* with the device's own key or its QR code.

### A device added during the window

* **Which.** A contact whose `added` result, of an add request the gateway took from any front
  end (*Add heard node*, *Add contact (key or link)*, `add_contact`, `contacts add`), arrives
  while the window is open. A contact the radio added by itself, or that another client of the
  radio wrote, is not one: the add is the household's act.
* **Included at once.** If its type is one the gateway asks (`[telemetry] ask_types`) and the
  household has not excluded its key, the gateway includes it, as `contacts/<key>/telemetry`
  `on` would, and publishes the `contact` event `included` with `request` `enrolling` and the add
  request's `id`. An included contact is due at once (`telemetry_poller.py:854-861`), as the lanes
  allow. The add writes no path (`protocol/codec.py:234`), so the first request is the repair
  flood that ADR 0018 allows for a contact heard in the last 30 minutes (`core/telemetry.py:7-13`,
  `:64-65`). With `ask = "all"` it is asked anyway; with telemetry off the mark is kept, as the
  switch keeps it, and nobody is asked.
* **Asked again at its advert.** A device whose owner has not yet added this home or allowed it
  telemetry does not answer that flood. ADR 0018 floods a contact that never answered again only
  after a day (`PROBE_GAP_S`, `core/telemetry.py:72`, `:390-392`), also after its next advert.
  So while the window is open, an advert heard from a device added during the window that has not
  answered since makes it due at once, by flood while the radio knows no path, once per advert:
  its own flood gap does not apply to that request, the gateway's 4 floods an hour still do. The
  card's last step on the device is *Advert*, so a press there is the retry, with no new timer.
  After the window, ADR 0018's schedule holds.
* **The excluded mark wins.** `include` would drop it (`state.py:674-692`), so Enrolling never
  includes an excluded key: a household that once said "do not ask" is not overruled by a window.
* **Consent stays the device's.** A companion answers a telemetry request only from a contact
  (`BaseChatMesh.cpp:222-229`, `:311-314`) and only with the base permission its owner granted
  (`MyMesh.cpp:639-666`); the firmware's default is to deny (`NodePrefs.h:7-9`, `:26-28`).
  Inclusion asks; it never makes a device answer. The household's switch *Telemetry* (the
  dashboard's *Ask for position and battery*) undoes it, and its `off` is the `excluded` mark.

### The request: `advert/send` with `enrolling`

A JSON request on `advert/send` that has the key `enrolling` is a request for Enrolling, not for
an advert: `{"enrolling": "on" | "extend" | "off", "id": "…"}`. The checks of ADR 0033 that come
before the radio apply as for an advert request: `too_large`, `invalid_utf8`, `invalid_request`
(also for a value other than the three), `retained`; a request they refuse ends in an `advert`
event `refused`, as now. Then `rate_limited`: more than one Enrolling request a second, beyond a
burst of 30, as the telemetry requests are limited, since each change is written to the state
file at once. A request taken ends in the `enrolling` document, published again with its `id`,
also when it changed nothing. Requests without the key are advert requests, as before.

A request whose `id` is that of the last request taken, within 10 minutes of it, is a copy: the
gateway subscribes and the command line publishes at QoS 1 (`mqtt/client.py:349`,
`cli/broker.py:117`), so a request can arrive twice. A copy changes nothing, and the document is
published again. `on` and `off` would change nothing anyway; a copy of `extend` would add another
30 minutes. The 10 minutes and the last `id` are kept in memory, as ADR 0033's copies are
(`advertiser.py:126-132`). A request without an `id` is never a copy; Home Assistant publishes
at QoS 0.

The same broker right covers both: a client that may make the radio advertise once may make it
advertise for a while, within the 10 minutes and the cap. Home Assistant's user has the line
`advert/send` since 2.2 (`mqtt/topics.py:113-129`), so the update needs none. A gateway before
2.3.0a4 reads only `id` from such a request (`advertiser.py:322-328`, `request_form.py:47-52`):
after a roll back, any Enrolling request, `off` too, makes it advertise once, within its
10 minutes.

### The `enrolling` document

`<base>/<node>/enrolling`, retained; published at the start, after every request taken (a copy
too), when the window opens or closes, when an advert of the gateway's own goes, when
`advert_waiting` changes, when the count of the last 24 hours changes (an advert leaves them, seen
at the tick), and when an entry of `added` changes. It is one of the retained topics the gateway
restores when another client writes it (SEC-005, `mqtt/retained.py`), so a forged `on` does not
stand while the gateway runs.

```json
{"state": "on", "id": "cli-1a2b3c4d", "started_at": "2026-12-04T10:00:00+00:00",
 "until": "2026-12-04T10:30:00+00:00", "until_max": "2026-12-04T12:00:00+00:00",
 "advert_at": "2026-12-04T10:00:01+00:00", "next_advert_at": "2026-12-04T10:10:01+00:00",
 "advert_waiting": null, "adverts_24h": 1, "adverts_max_24h": 12,
 "added": [{"key": "a1b2…", "prefix": "a1b2c3d4e5f6", "name": "Handheld", "type": "companion",
            "added_at": "2026-12-04T10:06:40+00:00",
            "asked_at": "2026-12-04T10:06:41+00:00", "presence": "heard",
            "telemetry_state": "no_answer"}],
 "added_total": 1, "truncated": false}
```

| Key | Value |
| --- | --- |
| `state` | `on` while a window is open, else `off` |
| `id` | the id of the last request taken; one the gateway made for a request without one; `null` before the first |
| `started_at`, `until`, `until_max` | the open or the last window: its start, its end, and the latest end `extend` can reach; `null` before the first |
| `advert_at` | the last advert written to the radio, of any source; `null` before the first |
| `next_advert_at` | when the gateway's next advert of its own may go, while the window is open or a name advert is due: the later of 10 minutes after the last advert and the time the cap frees one (its oldest advert turns 24 hours old); `null` otherwise, or when the window ends first |
| `advert_waiting` | why a due advert of the gateway's own has not gone: `daily_cap`, `state_file` (the state file cannot be written), or a reason of ADR 0033's table (`no_radio`, `advert_location`, `messages_waiting`, `airtime_budget`, `clock_ahead`, …); `null` otherwise |
| `adverts_24h`, `adverts_max_24h` | the gateway's own adverts in the last 24 hours, and the cap |
| `added` | the devices added during the open or the last window, newest first, at most 16: `key`, `prefix`, `name` (as the observer keeps it, canonical by default), `type`, `added_at`, `asked_at` (the last telemetry request written for it, from the telemetry schedule, which keeps it across a restart; `null` before the first), `presence` (ADR 0035) and `telemetry_state` (ADR 0024; `null` for a type not asked). An entry goes when its contact leaves the table |
| `added_total`, `truncated` | as in every bounded list |

The document stays below 16 KiB, as one that Home Assistant reads into attributes must. It carries
no position.

### Home Assistant and the dashboard

* **The switch *Enrolling*** on the gateway's device: its state `state`, the document as its
  attributes, `{"enrolling": "on"}` and `{"enrolling": "off"}` on `advert/send` at QoS 0. The
  gateway turns it off at the end.
* **The button *Enrolling: 30 minutes more*** publishes `{"enrolling": "extend"}` at QoS 0. It is
  available while a window is open and its end is before `until_max`.
* Both are unavailable while the gateway is offline, and with `[homeassistant] radio_controls =
  false` or `controls = false`, as *Send advert nearby* is (`mqtt/discovery.py:103-114`):
  announced, never removed. The switch does not wait for the radio: a window opened while it is
  away advertises once it is back.
* **The dashboard** gets an *Enrolling* block on *Contacts*, under *Add or remove*, until the
  redesign (#170) moves it among the situations that end by themselves. It shows the switch and
  when the window ends, *30 minutes more*, and the steps, each with its state: this home
  announces itself (the last and the next advert, or why it waits, in words); on the new device,
  add this home from the nodes it heard, compare the first digits of its key, allow it telemetry
  ([companions.md](../companions.md)) and, last, press *Advert*; the nodes heard since the window
  opened, from *Nodes heard*, each by its label and whether its advert carries its position, with
  *Add contact (key or link)* beside them; and each device added, whether it was heard since and
  what asking for its position and battery found. A device asked without an answer reads "asked,
  no answer yet: on the device, check that it added this home and allows it telemetry, then press
  *Advert*", told from "not asked yet" by `asked_at`. A radio that adds contacts by itself, and
  telemetry paused for it, show as a line instead of the steps that do not apply. The finding
  `radio_key_changed` shows as a line above the block. Names are text, never markup: they pass
  the card's `m()` (ADR 0034). With `radio_controls` or `controls` off the block says so instead,
  as the advert row.

### The command line

`meshcore-home-gateway enrolling [on | extend | off] [--wait SECONDS]` goes through the broker as
`advert` does: it publishes `{"enrolling": …, "id": "cli-…"}` on `advert/send` once the gateway
is online and prints the `enrolling` document with that id, or with no action the retained
document, through `_json_text` (`cli/common.py:96`). Exit 0 when the document came; 1 when the
request was refused (an `advert` event `refused` with its id), the gateway is offline, or nothing
came within `--wait` (30 s by default). `enrol` stays the word of `commands enrol`, the code
secrets.

### The state file

A section `enrolling` in `state.json`, written at once on each change:

```json
"enrolling": {"started_at": 1796378400.0, "until": 1796380200.0, "id": "cli-1a2b3c4d",
              "adverts": [1796378401.2], "advert_at": 1796378401.2,
              "added": [["a1b2…", 1796378800.4]], "radio_key": "…", "radio_name": "…",
              "name_advert": null, "key_changed_at": null}
```

Wall times; `adverts` holds at most 12, those of the last 24 hours. A stored time ahead of the
host's clock (the clock went back) is set to now and written back, at the start and at each tick:
`adverts`, `advert_at`, `started_at` and `key_changed_at`. Such a time then ages out 24 hours
after the step (the finding 7 days after it), and `until_max` is at most 2 hours from now, so
*30 minutes more* never sets an end that the next check closes. A clock that steps forward lets
stored times age out early: at most 12 more adverts per step, still 10 minutes apart on the
monotonic clock within a run. A section that cannot be read counts as none: no window, nothing
due, so it cannot cause an advert. It holds no position; of keys and names, only the radio's own
and the keys in `added`. A forget ([ADR 0037](0037-forgetting-a-contact.md)) drops the key from
`added`.

### Public interfaces

| Interface | Change | Compatible |
| --- | --- | --- |
| MQTT, `advert/send` | a JSON request with `enrolling` (`on`, `extend`, `off`) asks for Enrolling; its outcome is the `enrolling` document; a copy by its `id` changes nothing | yes: a new key; until 2.3.0a3 other keys were ignored, and no client of the gateway sends this one. A gateway before 2.3.0a4 takes such a request as an advert request (above) |
| MQTT, `enrolling` | a new retained document | yes: a new topic; a roll back leaves it retained, and the changelog and deployment.md's roll back note give `mosquitto_pub -r -n -t <base>/<node>/enrolling`, as for 2.2's `refused_commands` |
| MQTT, `advert` event | a new key `source`: `request`, `enrolling` or `new_name`; the gateway's own adverts carry an `id` it makes; `too_soon` also within 10 minutes after a restart | yes: a new key; an existing reason |
| MQTT, `contact` event | `included` with the new `request` value `enrolling` | yes: a new value |
| MQTT, `findings` | the code `radio_key_changed` | yes: a new code |
| Home Assistant | the switch *Enrolling* and the button *Enrolling: 30 minutes more* on the gateway's device; the order of *Add heard node*'s options | yes: new entities; the order of options is no interface |
| Dashboard | the *Enrolling* block | yes |
| Command line | `enrolling [on \| extend \| off] [--wait SECONDS]` | yes: a new command |
| State file | a section `enrolling` | yes: an older version ignores it |
| Configuration, broker ACL | none | – |

### What it needs from an administrator

Nothing. No setting is added, so the settings registry and the update review have no item, and
the broker needs no new line. It grants no new right either: every Home Assistant user who can
switch it on can already press *Send advert nearby*, which allows six adverts an hour where the
window allows at most 12 a day, and switch *Telemetry* on for any contact, which is what the
inclusion does (behind `controls`, which Enrolling needs too). `radio_controls` keeps its value and
its meaning, "Home Assistant's users may make the radio advertise"; its explanation names
Enrolling from 2.3.0a4. The advert after a new name follows the managed profile, as ADR 0035's
clear does: `manage = "observe"` stops it. After a roll back, the administrator clears the
retained `enrolling` document, as the roll back note says.

### Consequences

* Good, because enrolling is one switch: the radio announces this home while a person stands with
  the new device, the device comes first in the list, and the gateway asks it at once and shows
  when it answers; a device that was not ready is asked again when its owner presses *Advert*.
* Good, because the window ends by itself, also across a restart, and the cap bounds the
  gateway's own adverts in a day whatever happens: requests, restarts, a crash loop, a state file
  that cannot be written. Only a host clock that steps forward lets it send up to 12 more.
* Good, because a new name reaches the household's companions in range without a press, and the
  10 minutes of ADR 0033 now survive a restart.
* Good, because it needs no administrator step at the update, and every front end uses one
  request and one document.
* Bad, because the radio transmits by itself: up to 12 adverts a day, each 1.1 to 1.3 s at EU/UK
  Narrow. At 125 kHz, SF 12 an advert takes 5.4 s at CR 4/5 (six in an hour take 32 s of the
  default budget of 36 s) and 8.0 s at CR 4/8, where the budget spaces them 12 to 13 minutes
  apart and a window takes nearly all of the hour's budget. The budget's reserve still lets an
  alert go at once; other messages may wait.
* Bad, because companions in range with automatic adding, the firmware's default
  (`manual_add_contacts` 0, `NodePrefs.h:23`; `MyMesh.cpp:308-332`; `BaseChatMesh.cpp:157-187`),
  add the gateway as a contact, strangers' too, and their apps keep its name and key; a window
  gives them up to 12 chances a day where a press gave one. One with manual adding lists it as a
  new advert (`BaseChatMesh.cpp:158-163`, `MyMesh.cpp:358-362`).
* Bad, because a stranger's node that advertises during the window is offered first too: the
  household must compare the key's digits with the new device's screen. If it adds the stranger,
  the gateway asks the stranger, who answers only if its owner allows it; the switch undoes it.
  A stranger who sends many adverts can push the new device out of the list; then it is added by
  its key or QR code.
* Bad, because a household that adds a neighbour's companion with *Allow all* during a window
  has it tracked without switching anything, unlike SEC-016's default; the block lists it, with
  its switch beside it.
* Bad, because a device added during a window that does not answer is flooded again at each of
  its adverts while the window lasts, within the gateway's 4 floods an hour: at most the 8 that
  ADR 0018 allows in 2 hours.
* Bad, because after a roll back to a version before 2.3.0a4 an Enrolling request is an advert
  request there, and the retained `enrolling` document stays until it is cleared by hand.
* Bad, because the state file holds the radio's key and name, and the keys added in the last
  window, until the next window.

### Trust boundaries

It moves no boundary and adds no entry point: the request topic, its broker right and Home
Assistant's controls exist. The facts that the radio advertises only on request change, so these
lines follow with the build: in the [threat model](../threat-model.md) T1's row (the advert on
request, now also during a window and after a new name), T7's row, B1's controls, B3's remains
and B5's controls (`radio_controls` also for *Enrolling*); in [privacy.md](../privacy.md) the
row of the radio's advert (its "Off": `radio_controls = false` for Home Assistant's switch and
button, `manage = "observe"` for the advert after a new name), and a new row for the `enrolling`
document, the switch's attributes in the recorder and the `enrolling` section of the state file;
and [mqtt-api.md](../mqtt-api.md#advert-nearby-advertsend-and-advert)'s advert section (the
10 minutes kept, `source`, the request with `enrolling`).

* B1 the air: the gateway transmits its advert by itself, zero hop, never with a position (the
  radio's own policy checked), at most every 10 minutes and 12 times a day; the advert carries
  the name, the key and the radio's clock, as on request. A node that answers the window is what
  its advert claims; names are compared to flag look-alikes and taken names, never trusted. A
  device added during a window is flooded at each of its adverts until it answers, within the
  4 floods an hour.
* B3 the broker: a client that may write `advert/send` can open windows, within the 10 minutes
  and the cap. While one is open, an add by any front end includes the device, so such a client
  can make the gateway ask a device that another client with the right to add adds; it cannot
  add one. `enrolling` tells every client that may read the gateway's topics which devices were
  added lately and whether they answer. A forged `enrolling` is restored while the gateway runs,
  and shows as long as the forger likes while it is offline, as every document.
* B4 Home Assistant: the document's names reach the switch's attributes and the recorder, as the
  contacts' do; the card shows them as text.
* B5 its users: every user may switch Enrolling, unless `radio_controls` or `controls` is off;
  it grants nothing beyond the advert button and the *Telemetry* switch.
* B6 the container: the `enrolling` section, without a position.

### Confirmation

* `tests/test_enrolling.py`, the pure rules (`core/enrolling.py`): the window (`on`, `extend` up
  to 2 hours, `off`, `on` while open); a copy of `extend` by its `id` within 10 minutes changes
  nothing, after them it is a request again; the cap in any 24 hours; the next advert from the
  stored one and from the cap; a restart inside a window and after its end; a clock that went
  back (stored times set to now, the cap's adverts age out 24 hours and the finding 7 days after
  the step, `until_max` at most 2 hours ahead, so *30 minutes more* never closes the window); a
  clock that stepped forward (at most 12 more, still 10 minutes apart); a section that cannot be
  read; a new name due once, settled by any advert, never under `observe`; a new key without an
  advert; `added` bounded at 16; the ADR 0034 corpus (`tests/hostile_corpus.py`) through
  `added[].name`.
* `tests/test_advertiser.py`: Enrolling's and a new name's adverts through the same checks and
  claim, with `source` and an `id` the gateway makes; their refusals in the document when the
  reason changes, not as events; no token of the requests' radio work; a refusal by the worker
  waits 10 minutes; a state file that cannot be written withdraws the gateway's own advert
  (`state_file`) and not a press; the 10 minutes from the state file after a restart.
* `tests/test_contact_manager.py` and `tests/test_bridge.py`: an add during the window includes
  the device and it is due at once; an excluded key stays excluded; a contact the radio added by
  itself is not included; the `included` event with `request` `enrolling`.
* `tests/test_telemetry.py` and `tests/test_telemetry_poller.py`: a device added during the
  window whose first request went unanswered is asked again after its next advert inside the
  window, by flood also within its own flood gap but never beyond 4 floods an hour, and not
  after the window; `asked_at` across a restart.
* `tests/test_manage_entities.py`: the window's nodes first, newest first, with `full`, `keys`
  and `off`.
* `tests/test_findings.py`: `radio_key_changed` with its digits, until a window opens or 7 days
  pass; its text in every catalogue.
* `tests/test_state.py`: the section's round trip and bounds; `tests/test_cli_enrolling.py`: the
  command, its exit codes, and the corpus through its output.
* `tests/test_discovery.py`, `home-assistant/tests/test_enrolling.py` and
  `home-assistant/tests/test_dashboard.py`: the switch and the button with their availability
  (`radio_controls`, `controls`, a window at its longest), any user may switch it, and the block,
  with the corpus as the names of added devices and heard nodes.
* The interface snapshot (`tests/test_public_interface.py`): the document, the event key, the
  value, the code, the entities and the command.
* `tests/firmware/test_enrolling.py`, with the real firmware, the service and the broker: a
  companion with the firmware's default adds the gateway from the window's first advert; one with
  manual adding lists it and adds nothing; it answers telemetry only once its owner allowed it;
  its advert puts it first in *Add heard node*; added, it is asked at once, and asked again after
  its next advert once its owner allowed it; no repeater passes the window's adverts on.

## Pros and Cons of the Options

### A window that ends by itself

* Good, because it is one step, and it spends airtime only while someone enrols.
* Good, because it follows MeshCore's own pattern for a new node (zero hop, frequent while new,
  then quiet) and Zigbee2MQTT's *Permit join*.
* Bad, because the gateway transmits without a press for each advert.

### The advert button alone

* Good, because nothing new: every advert is a person's press.
* Bad, because the household presses every 10 minutes, finds the device by name among 20, and
  switches it on by hand: five steps for the most frequent situation.

### A persistent advert interval

* Good, because companions in range learn the gateway whenever they come.
* Bad, because it spends airtime all day when nobody enrols, which the community opposes for
  companions; it is an administrator's setting; and the maintainer decided against it for now.

### A window without adverts

* Good, because it costs no airtime.
* Bad, because the new device still needs the QR code at the screen, and a new name still never
  arrives.

### Asked again at each of its adverts during the window

* Good, because the device's own *Advert* is the retry: no timer, and the household's order of
  steps does not matter.
* Bad, because it amends ADR 0018's flood gap for these devices while the window lasts: a device
  that never answers costs a flood at each of its adverts, within the 4 an hour.

### Asked once

* Good, because ADR 0018 stays as it is.
* Bad, because a device asked before its owner finished the steps is asked again only a day
  later, also after its advert; nothing the household can do brings it sooner.

### A key `enrolling` on `advert/send`

* Good, because one broker right covers making the radio advertise once or for a while, and
  Home Assistant's user has it: no line to add at the update.
* Bad, because one topic carries two kinds of request; the key tells them apart.
* Bad, because on a gateway before 2.3.0a4 any Enrolling request, `off` too, makes the radio
  advertise once (within ADR 0033's 10 minutes): after a roll back, from an automation, or from
  a command line on another host.

### A topic of its own

* Good, because the topic says what the request does.
* Good, because a gateway before 2.3.0a4 does not subscribe to it and ignores the request.
* Bad, because Home Assistant's broker user needs a new ACL line, which an administrator adds
  after the update (as for 2.2's button), or the switch does nothing.

### A finding after a new key

* Good, because the household learns why its companions lost the gateway and what helps, where
  it already looks, and in `doctor`.
* Bad, because one more code to keep within the major version.

### An advert at once after a new key

* Good, because companions in range would learn the new identity without a step.
* Bad, because it announces a new identity unasked (a radio plugged in for a test, a swap that is
  undone, a host posing as the radio over TCP), and companions with automatic adding would keep
  it beside the old one.

### Nothing after a new key

* Good, because nothing to build.
* Bad, because the household finds out only when messages stop arriving.

## More Information

* [#174](https://github.com/dkuenzel/meshcore-home-gateway/issues/174): the analysis of the
  settings and situations, and the maintainer's decisions of 2026-11-15;
  [design §13.1](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/design.md#131-release-23-the-foundations-and-updates-that-ask): the slice
  2.3.0a4 and decision 3. *Pause asking* (decision 4) is deferred; it would be the second
  situation that ends by itself and can reuse the window's rules.
* Firmware lines are at the pinned release (`tests/firmware/sources.toml`), MeshCore
  companion-v1.18.0 and repeater-v1.18.0, commit `81dbae59`. The facts checked there: the zero-hop
  self advert (`examples/companion_radio/MyMesh.cpp:1297-1316`, `src/Mesh.cpp:717-726`,
  `:78-110`, `:344-357`); the advert's position by policy (`MyMesh.cpp:1299-1303`, `:1085-1103`
  for byte 45 of `SELF_INFO`, `src/helpers/BaseChatMesh.cpp:21-41`,
  `src/helpers/AdvertDataHelpers.h:27-30`, `src/helpers/AdvertDataHelpers.cpp:4-11`), changed
  only by commands 38 and 14 (`MyMesh.cpp:1488-1500`, `:1266-1280`); a companion that hears an
  advert (`BaseChatMesh.cpp:122-201`, `MyMesh.cpp:147-151`, `:304-332`, `:358-367`,
  `NodePrefs.h:23`, `:38`, `:44`), which sets no path to its sender; telemetry only for a contact
  with permission (`BaseChatMesh.cpp:222-229`, `:311-314`, `MyMesh.cpp:639-666`,
  `NodePrefs.h:7-9`, `:26-28`); the repeater's adverts while new
  (`examples/simple_repeater/MyMesh.cpp:904-905`, `:1047-1048`, `:1296-1308`,
  `src/helpers/CommonCLI.cpp:160-165`, `:503-511`); the duty cycle (`src/Dispatcher.cpp:25-27`,
  `:38-52`, `:281-288`, `src/Dispatcher.h:173`, `MyMesh.cpp:917`, `:988`).
* Times on air are those of `core/airtime.py` for the advert without a position
  (`self_advert_bytes`): 104 to 134 bytes for a name of 1 to 31 bytes.

### Amended records

This record amends
[ADR 0033](0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md) (the 10 minutes kept
across a restart; `enrolling` on `advert/send`; the gateway's own adverts),
[ADR 0014](0014-the-gateway-as-the-households-mesh-observer.md) (the observer advertises by
itself during a window and after a new name),
[ADR 0018](0018-telemetry-pulled-from-the-households-companions.md) (a device added during a
window is included, and asked again at each of its adverts while the window is open, outside its
own flood gap and inside the 4 floods an hour),
[ADR 0031](0031-household-chat-problems-and-settings-on-the-generated-dashboard.md) (the block),
[ADR 0034](0034-untrusted-text-from-the-mesh.md) (the block and `enrolling` among its sinks) and
[ADR 0040](0040-findings-as-codes-where-the-household-is.md) (the first code fixed in
`meshcore_app`). ADR 0034 already names *Enrolling*'s list of new devices among its sinks; the
other records carry a line that points here.

### Decision of the review

The maintainer accepted this record on 2026-12-04 with its choices beyond decision 3 as
recommended:

1. The request as a key on `advert/send`, so that no ACL line is needed; a gateway before
   2.3.0a4 takes it as an advert request.
2. `extend` adds 30 minutes up to 2 hours after the start; `on` while open changes nothing; a
   copy by its `id` within 10 minutes changes nothing.
3. The cap counts the gateway's own adverts in any 24 hours, not the household's presses.
4. The 10 minutes of ADR 0033 kept across a restart; the gateway's own advert only once its time
   is on disk.
5. After a new key, the finding `radio_key_changed` (`meshcore_app`, `warning`), until a window
   opens or 7 days pass.
6. Only the gateway's adds on a request count as added during the window; an excluded key stays
   excluded.
7. A device added during the window is asked again at each of its adverts while the window is
   open (an amendment of ADR 0018).
8. Refusals of the gateway's own adverts go into the document, not into `advert` events, and a
   refusal after reading the radio's clock waits 10 minutes.
9. The advert after a new name follows the managed profile (`observe` stops it), not
   `radio_controls`.

### Revisit when

* the companion firmware advertises by itself, changes its default of automatic adding, or a
  release changes command 7 (the firmware tests of the next pin);
* the maintenance port (2.4, decision 7) lends the radio to another client, which can set the
  advert location policy and the position: no advert of the gateway's own goes before `SELF_INFO`
  is read again and the profile has written after a maintenance window, and Enrolling waits
  (`no_radio`) during it;
* MeshCore offers a way to exchange contacts without an advert;
* use shows the window too short or too long, or the cap reached in an ordinary enrolment
  (`adverts_24h` at 12);
* *Pause asking* (decision 4) is built: both should share the rules of a situation that ends by
  itself.

### Amendments

* Amended on 2026-12-05 (the build): `name_advert` in the state file holds the name that is due,
  or `null`, not a time. An advert written to the radio that carries that name settles it,
  whatever its source; a time would need the clock rule, and after a clock that went back an
  advert written later could never settle it. A newer name replaces it; a new key, an empty name
  and `manage = "observe"` at a connect drop it. A new key also closes an open window: it was
  opened for the old identity, and a new one is announced only when a person opens a window for
  it. `next_advert_at` is `null` also while nothing holds the next advert back (the 10 minutes
  over and the cap not reached): it goes at the tick, or `advert_waiting` says why not, and the
  document does not change at every tick. An entry's `asked_at` shows a request from the
  device's add on, else `null`: a contact removed and added again within a day keeps the time it
  was last asked, which was not this enrolment's request. Its `type` is that of
  `contacts/<key>` (`chat` for a companion). The `advert` event's `source` is `request` on every
  event that ends a request on `advert/send`, also one refused for its form, as `retained` or as
  `rate_limited`, an Enrolling request among them: the event keeps one shape, and the record's
  three values stay. `enrolling` and `new_name` stand only on `sent` and `failed` of the
  gateway's own adverts.
  The window closes at the first status tick after its end, at most 60 s later (30 s under the
  unit's watchdog), when the document says so; no advert of it goes after its end or after `off`:
  each attempt checks the time, and the claim at the radio's lock asks again whether the advert is
  due, so that one handed to the worker before the window closed, while it read the radio's clock,
  is withdrawn without a count or an event. A request taken whose write fails takes effect in
  memory, and the next write of the state file takes it; meanwhile the window's adverts wait with
  `state_file`, as only an advert whose time is on disk may go. While the state file cannot be
  written (its last write failed), an attempt waits with `state_file` before the radio, without a
  read of its clock, and the tick after a write that went through tries again: a full disk costs
  no read of the radio's clock at each tick. While the worker has an attempt, `advert_waiting`
  keeps the reason of the last one, so that the document does not change at each attempt.
  `advert_waiting` names `daily_cap` only while the cap holds the next advert back past the 10
  minutes; while the 10 minutes hold it, it is `null` and `next_advert_at` says when. An advert of
  the gateway's own that failed once written (its `advert` event `failed`) makes the next wait 10
  minutes, as a clock refusal does, so that a radio that keeps failing does not put a `failed`
  event into the history at every tick.
  The radio's key and name a connect compares go into the state file with the next status
  tick's write (ARC-004), not at once: a connect that a crash cuts short compares them again at
  the next one, with the same outcome, and the advert after a new name is stored before it goes
  as every advert of the gateway's own.
  An add counts as one during the window when its result comes while the window is open, after the
  table read that shows it; Enrolling writes its entry at once. The inclusion of such a device, as
  `telemetry` `on` would, ends in a `contact` event of its own after the add's `added`:
  `included`; `refused` with `too_many` when, with `ask = "household"`, 1024 keys are included
  already, the limit a `telemetry` `on` keeps, so that adds during windows cannot grow the
  inclusions past it; or `failed` with `state_unwritable` when the exclusions file cannot take it,
  each with `request` `enrolling` and the add's `id`, so that a client that follows its add sees
  the inclusion; a key the household excluded gets none. The waiver of the flood gap is kept in
  memory only, once per advert, and an answer, an exclusion or inclusion, a forget and the
  window's end drop it: a restart during a window loses only a waiver not used, which the next
  advert gives again. An entry's `name`, `type`, `presence`, `telemetry_state` and `heard_at`, an
  added key, are those of its contact's last `contacts/<key>` document, and its `asked_at` is
  refreshed at the status tick, so that the document does not change at every request.
  `added_total` counts in memory the devices added during the window that are still contacts, also
  beyond the 16 listed; after a restart it counts those listed.
  The dashboard's block is the part *Enrolling a new device* under *Add or remove*, above *Add a
  contact*, so that the nodes it lists stand right above the list and the field that add them; the
  line of `radio_key_changed` is its first card, above the switch. With `heard_nodes = "keys"` the
  `nodes` document has no names, times or position flags, so the block lists none of the window's
  nodes and points to *Add heard node*, where they come first by their digits; with `"off"` it
  points to *Add contact (key or link)*. It lists only the nodes *Add heard node* offers, so no
  look-alike and no repeater, each with the marks of its option, "(room)", "(sensor)" and "(name
  taken)", and at most 10 nodes, with how many more; their names, from *Nodes heard*, pass `m()`
  as the added devices' do (B4). A device added reads as heard since its add by its entry's
  `heard_at` from `added_at` on, not by its `presence`: an advert before the add, as the one that
  led to it, makes it `heard` already. As the add forgets the device's answers, "asked, no answer
  yet" is a device with an `asked_at` whose `telemetry_state` is `waiting`, `no_answer` or
  `no_path`; any other state reads as on a chat page. The last advert shows only from 10 minutes
  before the window's start, as a clock time of another day would mislead, and the cap is
  `adverts_max_24h`, not a number of the dashboard. With `radio_controls` or `controls` off the
  switch is unavailable and Home Assistant keeps none of its attributes, so its row goes and the
  block says so in place of the steps.
  The command line's `enrolling` with an action and `--wait 0` only sends the request and exits 0
  once the broker took it, as `advert --wait 0` does; without an action it prints the document
  retained, which comes with the subscription, also with `--wait 0`. A refused request prints its
  `advert` event `refused`, as `advert` prints its event, and exits 1.
  The switch *Enrolling* has no entity category, so that it stands among the controls of the
  gateway's device. Home Assistant exposes such a switch to its voice assistant by default; that
  grants no right a user lacks, as every user of Home Assistant may switch it, and the assistant
  is given none of its attributes. So it stays exposed by default, and the guide and the threat
  model (B5) name the *Expose* tab to take it out.
