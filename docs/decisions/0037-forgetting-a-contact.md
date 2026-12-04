---
status: accepted
date: 2026-12-04
decision-makers: maintainers
---

# Forgetting a contact

## Context and Problem Statement

*Remove* keeps ADR 0017's promise: the contact leaves the radio and Home Assistant. It never
touched what the gateway itself keeps about the contact. The analysis of #166 found these traces
after a removal, on the emulated radio and in the code (lines at `9743591`, 2.3.0a2):

* the history database: messages both ways (`message.contact_key`), positions, readings and the
  node row (`history.py:42-91`); the `history` document and the observer's 50 recent messages,
  which *Chats* and *Latest chats* read (`observer.py:232`, `:1325`);
* the heard nodes: a contact heard lately moves there when it leaves the radio
  (`core/mesh.py:183-217`);
* the `included` telemetry mark (`state.py:572`), so adding the key again resumes telemetry
  without a new decision;
* the slug of its Home Assistant device, kept 90 days (`state.py:408`);
* its telemetry schedule (`state.py:836`, `core/telemetry.py:443`), presence ages
  (`state.py:516`), advert checks (`state.py:463`) and kept documents (`state.py:433`);
* the refused-command entries, with key, prefix and name (`views.py:785`, `state.py:167`);
* messages to it still in the outbox (`outbox.py:131`, `:307`), also across a restart
  (`state.py:1040`).

Its chat's draft, retained on `homeassistant/draft/contact/<key>`, is no trace: it goes with its
device (`drafts.py:173-180`).

So `privacy.md`'s "Off: remove the contact" is not true. 2.2.1 says so in the remove dialog, the
*Help* page and the docs (#166). The maintainer decided on 2026-11-15, as proposed: removing a
contact removes and deletes what the gateway keeps about it, after a confirmation that says what
goes; the refused-command entries keep only the key prefix; forgetting drops `included` and
keeps `excluded`; a plain remove keeps both, as today.

## Decision Drivers

* **The promise is checkable**: after a forget, nothing the gateway keeps names the key, except
  what this record lists as staying, each for a reason.
* **The public interfaces stay**: `contacts/<key>/remove` without the new option means what it
  means today ([ADR 0023](0023-public-interfaces-kept-by-a-snapshot.md)).
* **No half-forgotten contact**: a restart, a lost link or a late delivery result in the middle
  of it neither stops the forget nor writes the contact back.
* **Security memories stay**: the look-alike memory and the `excluded` mark protect the household
  and hold no message.

## Considered Options

* A `forget` option on the remove request, and one fan-out with a journal.
* A topic of its own, `contacts/<key>/forget`.
* Deleting the chats only.
* As today: the docs say what stays.

## Decision Outcome

Chosen: **a `forget` option on the remove request, and one fan-out with a journal**, because one
request does what the household means by removing someone, and the plain remove stays as it is.

### The request

`contacts/<key>/remove` with `{"forget": true}` (and `id` as before). `forget` is a boolean;
anything else is `invalid_request`. It removes the contact from the radio as today, then
forgets it. For a key no longer on the radio, a *former contact*, it only forgets: nothing is
written to the radio, whose table is read to see the key gone. A former contact is therefore
forgotten on any firmware; a remove with `forget` of a contact still on the radio is refused
`untested_firmware` as a plain remove is, and `[contacts] manage = false`, the administrator's
switch, refuses both. A protected contact (a target or a command sender) is refused as today;
forgetting it would undo the configuration.

### The journal

`forget: {<key>: <started>}` in the state file, saved at once: for a contact on the radio before
the radio's write, so that a lost link or a stop does not lose the forget; for a former contact
before its steps. The entry goes after the last step. Each step is idempotent, so running them
again is safe. The latest request for a contact counts:

* **Removed.** The fan-out runs after the table read that found the contact gone, once the
  observer handled the whole read, so that the state of that read (`retained_contacts`) is in
  the state file the journal's last write writes. A former contact waits for the read the same
  way and is forgotten only if the radio still lacks it; that read no longer makes it a heard
  node again.
* **Not known.** A request that ends `failed` with `outcome_unknown` or `internal_error`, or no
  result at all (a stop), keeps the entry, and the next table read decides, in this run or at
  the next start: the contact gone, it is forgotten, and `removed` carries `forgotten: true`
  (with `request: null` once the request's own result went out).
* **Not removed.** A removal known not to have happened (`refused`, the radio's error,
  `not_confirmed`) drops the entry with its result, and so does a request without `forget` for
  the same contact sent after one with it, a plain remove or an add. An entry whose contact is
  on the radio at a table read, with no removal on its way, is dropped with a warning and
  nothing is deleted: forgetting a contact the radio holds would delete what this run records
  of it. Adding a contact again in the same run ends the entry of its forget that ended
  `not_forgotten`, so that a later plain remove and a restart do not forget it.
* **A start with entries** finishes them at its first table read, once the listeners are wired
  and the heard nodes are back from the history. Until that read it holds back the recent
  messages and the heard node of their contacts, wherever it reads them from the history (also
  when it applies the channels shown), and deletes nothing. An entry the read drops gives its
  contact's recent messages back from the history, without those of the entries the same read
  forgets; while the history cannot be read, the recent messages stay as they are.

### The fan-out

`Observer.forget` runs the steps in this order:

1. **The listeners of `observer.on_forget`**, the outbox first:
   * the outbox withdraws the queued messages to the key, each with a final `delivery` event
     `failed`, reason `contact_forgotten`. A message on the air finishes; the outbox marks it by
     its id and ends it so where it would be put back (an alert, the stop), and the stop's save
     of the queue, written at once, leaves it out;
   * the poller drops its telemetry schedule (with telemetry off, the saved schedule), and the
     contact manager its memory of the key;
   * the devices drop the slug of its device; a removal still pending stays until Home
     Assistant took it;
   * the refused commands keep the key prefix of its entries and lose the key and the name; of a
     former command sender, the time step of its newest accepted code (`command_code_steps`) and
     the times of its wrong codes (`command_code_failures`) go.
2. **The history**: in one transaction, the messages with its key (both ways), its positions,
   its readings and its node row. With `[history] enabled = false` the same rows go from the
   file an earlier run left, which is opened for writing and never made or moved aside; without
   a file there is nothing to delete.
3. **The recent messages**: its entries leave the 50, refilled from the history, and the
   `history` document is published again.
4. **The heard node**: its record leaves the heard nodes.
5. **Its state**: presence ages, kept document, advert check, and the observer's memories of
   the key.
6. **The marks**: `included` is dropped; `excluded` stays.
7. **Retained topics**: `contacts/<key>`, unless this run cleared it already. The Homie node goes
   as a removal clears it, and the draft goes with its device.
8. **The journal entry** goes.

The observer keeps the key in memory, never stored, until the contact is added again: a late
result of a message that was on the air writes no history row. From the add on, its messages
are recorded as any contact's.

### What stays, on purpose

What stays either protects someone, cannot be attributed to the contact, carries the removal
out, or is outside the gateway's reach. Anything else that names the key goes.

* **It protects someone.**
  * The `excluded` mark: a "do not ask" record, so adding the key again does not ask it.
  * The look-alike memory of 24 hours (`LOOK_ALIKE_MEMORY_S`, `inbox.py:47`): a security
    warning, no message.
  * The newest accepted command time of a former command sender (`command_timestamps`): it
    refuses a replay of a whole message. A sender in the configuration is protected and cannot
    be forgotten, so no code of a forgotten one is checked until an administrator names it
    again; its code steps and wrong codes protect nobody and go.
  * The key prefix of its refused commands, until newer ones replace them
    (`REFUSALS_KEPT`, `core/commands.py:159`).
* **It cannot be attributed.**
  * Channel messages: they name no key, only a claimed name.
  * Direct messages the gateway could not attribute: a six-byte prefix that matched no single
    contact (`inbox.py:288`) left no key to delete by, and a claimed name cannot be told apart
    from someone else's.
* **It carries the removal out.**
  * The journal entry, until the forget is done.
  * A removal of its device that waits for Home Assistant's next start, at most 30 days
    (`REMOVAL_KEEP_S`, `state.py:343`): it is what takes the device away.
* **It is outside the gateway's reach.**
  * Backups, the broker's persistence and the system log (journald).
  * Home Assistant's recorder. The dashboard's question names Home Assistant's own history; the
    guide says how an administrator purges the contact's own entities with
    `recorder.purge_entities`. The gateway's entities hold the messages of many contacts and go
    only with their age.
  * Home Assistant's device and entity registries: the IDs of its device and entities, with the
    full key, and the name, area and labels given to it, which adding the contact again gives
    back ([platform notes](../platform-notes.md#home-assistant-mqtt)).

A forgotten contact that advertises again is a heard node as any other, under `heard_nodes`.

### Events

* `removed` with the new key `forgotten`: `true` when the fan-out ran; `false` for a plain
  remove; `null` in every other `contact` event, as `request`, `id` and `reason` are where they
  do not apply.
* `forgotten` (a new `event_type`) for a former contact.
* Reason `not_forgotten` (`removed` or `forgotten`) when the history's rows could not be
  deleted: the history broken or of a newer version, or with the history off a file left that
  cannot be used or written (of a newer version, no database, read-only). The other steps ran;
  the journal keeps the entry, and the next start tries again.

### Home Assistant and the command line

* Every contact's device has a button *Remove and delete* (`button.<prefix>_<slug>_forget`,
  payload `{"forget": true}`) beside *Remove from radio*, with the same availability. The
  dashboard's *Remove* presses it, after a question that names what goes (the chat, positions
  and readings), that only a no to asking the contact for its position stays, that Home
  Assistant's own history keeps them for a few days, that it cannot be undone, and that *Remove
  from radio* keeps the chat until it ages out. *What removing does* says all of it but the
  last, which the question gives when it is asked. The dashboard offers no plain remove: with
  manual add the radio holds only whom the household added, so a plain remove has no job
  there, and a forget brings forward, by at most the days `[history]` keeps them (30 by
  default), what their age deletes anyway.
* `contacts remove --forget KEY` sends `{"forget": true}`, also for a former contact by its full
  key (the contacts' index no longer lists it, so a label cannot name it). It says on standard
  error what goes and what stays, and that a remove without `--forget` keeps the chat until it
  ages out. It succeeds on `removed` or `forgotten` without a reason; `not_forgotten` fails, the
  history having stayed.
* `history export --contact KEY` writes only the contact's rows of the table it exports.

### Public interfaces

| Interface | Change | Compatible |
| --- | --- | --- |
| MQTT, `contacts/<key>/remove` | new optional `forget` | yes: a new key; without it, as today |
| MQTT, `contact` event | new key `forgotten`; new `event_type` `forgotten`; new reason `not_forgotten` for it | yes |
| MQTT, `delivery` event | new reason `contact_forgotten` | yes: a new value |
| Home Assistant | a new button per contact | yes |
| Command line | `contacts remove --forget`, `history export --contact` | yes |
| State file | a new section `forget` | yes: an older version ignores it |

### Consequences

* Good, because *Remove* on the dashboard does what a household expects: the person is gone
  from the gateway, and privacy.md's promise holds.
* Good, because a restart, a lost link or a broker outage in the middle finishes the forget.
* Bad, because a forget cannot be undone; the question says so, and names *Remove from radio*,
  which keeps the chat until it ages out.
* Bad, because copies outside the gateway stay: the guide names them, and how to purge the
  recorder.

### Confirmation

* `tests/test_forget.py`: a fixture fills every store for one key and another: the state file,
  the history, the ledger of commands, the devices, the drafts and the Homie node. After the
  forget, a search of the state file, the history and the broker's retained messages finds the
  first key only in the state file, in the sections the test lists as staying
  (`command_timestamps`, and `ha_contact_devices` until Home Assistant's next start), and the
  other key as before. A late delivery result writes no history row.
* `tests/test_forget.py`, the journal: a stop after each step, then a start, ends as a whole
  forget; a lost link, a stop before the read-back, a removal that did not happen and a later
  plain remove or add each end as *The journal* says.
* `tests/test_forget.py` and `tests/test_history.py`, with the history off: the wiring gives
  the file only then; no file, a file left, and a file of a newer version.
* The plain remove changes nothing it changed before (the existing tests).
* The events, the button, the command line and the dashboard's question in every shipped
  language.

## Pros and Cons of the Options

### A topic of its own

* Good, because the request says what it does in its topic.
* Bad, because two topics remove a contact, and Home Assistant's broker user needs a new ACL line.

### Deleting the chats only

* Good, because smaller.
* Bad, because positions and readings are the more sensitive data.

### As today

* Good, because nothing is deleted by mistake.
* Bad, because a household cannot make the gateway forget someone without a shell.

## More Information

* #166: the analysis, the maintainer's decision of 2026-11-15, and 2.2.1's interim texts.
* [ADR 0017](0017-contacts-on-the-radio-each-with-its-own-device.md): adding and removing
  contacts, which this extends.
* [ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md): *deletes* means
  stored data; this request deletes only on a person's answer.

Revised before acceptance on 2026-12-04 (#166), and accepted on 2026-12-04.
