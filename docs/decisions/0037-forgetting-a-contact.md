---
status: proposed
date: 2026-12-03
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
* its chat's draft, retained on `homeassistant/draft/contact/<key>` (`drafts.py:173`), and
  messages to it still in the outbox (`outbox.py:131`, `:307`), also across a restart
  (`state.py:1040`).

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
forgets it. For a key no longer on the radio, a *former contact*, it only forgets; the radio is
not asked. A protected contact (a target or a command sender) is refused as today; forgetting it
would undo the configuration.

### The fan-out

After the radio confirmed the removal (or at once for a former contact), in this order:

1. **The journal**: `forget: {<key>: <started>}` in the state file, saved at once. A start with
   an entry runs the steps again; each step is idempotent. The entry goes after the last step.
2. **The outbox**: queued messages to the key are withdrawn, each with a final `delivery` event
   `failed`, reason `contact_forgotten`. A message on the air finishes, and its result is
   recorded nowhere: the observer keeps the key in memory, for the rest of the run, as one whose
   history it does not write.
3. **The history**: in one transaction, the messages with its key (both ways), its positions,
   its readings and its node row.
4. **The recent messages**: its entries leave the 50, refilled from the history, and the
   `history` document is published again.
5. **The heard node**: its record leaves the heard nodes.
6. **Its state**: telemetry schedule, presence ages, advert check, kept document, and the
   poller's and the contact manager's memory of it.
7. **The slug** of its device, and its draft (the retained topic cleared).
8. **The marks**: `included` is dropped; `excluded` stays.
9. **The refused commands**: its entries keep the key prefix and lose the key and the name.
10. **Retained topics**: `contacts/<key>` and the Homie node, as a removal clears them today.

### What stays, on purpose

* **The `excluded` mark**: a "do not ask" record, so adding the key again does not ask it.
* **The look-alike memory** of 24 hours (`LOOK_ALIKE_MEMORY_S`, `inbox.py:47`): a security
  warning, no message.
* **Channel messages**: they name no key, only a claimed name.
* **Direct messages the gateway could not attribute**: a six-byte prefix that matched no single
  contact (`inbox.py:274`) left no key to delete by.
* **Copies outside the gateway**: backups, the broker's persistence, the journal, and Home
  Assistant's recorder. The confirmation and the guide say how an administrator purges the
  recorder.

### Events

* `removed` with the new key `forgotten`: `true` when the fan-out ran; `false` for a plain
  remove.
* `forgotten` (a new `event_type`) for a former contact.
* Reason `not_forgotten` (`removed` or `forgotten`) when the history could not be written: off,
  broken or of a newer version. The other steps ran; the journal keeps the entry, and the next
  start tries the history again.

### Home Assistant and the command line

* Every contact's device gets a button *Remove and delete*, announced like *Remove from radio*,
  with the payload `{"forget": true}`. The dashboard's *Remove* uses it, after a question that
  names what goes (the chat, its history, positions and readings) and what stays (the list
  above).
* `contacts remove --forget KEY` and `contacts forget KEY` (a former contact);
  `history export --contact KEY` writes a copy first.

### Public interfaces

| Interface | Change | Compatible |
| --- | --- | --- |
| MQTT, `contacts/<key>/remove` | new optional `forget` | yes: a new key; without it, as today |
| MQTT, `contact` event | new key `forgotten`; new `event_type` `forgotten`; new reason `not_forgotten` for it | yes |
| MQTT, `delivery` event | new reason `contact_forgotten` | yes: a new value |
| Home Assistant | a new button per contact | yes |
| Command line | `contacts remove --forget`, `contacts forget`, `history export --contact` | yes |
| State file | a new section `forget` | yes: an older version ignores it |

### Consequences

* Good, because *Remove* on the dashboard does what a household expects: the person is gone
  from the gateway, and privacy.md's promise holds.
* Good, because a restart or a broker outage in the middle finishes the forget.
* Bad, because a forget cannot be undone; the question says so, and `history export --contact`
  keeps a copy first.
* Bad, because copies outside the gateway stay: the guide names them.

### Confirmation

* A fixture that fills every store of the list for one key and one other key: after the forget,
  a search of the state file, the history and the retained topics finds the first key only where
  this record lists it, and the other key everywhere as before.
* The journal: a stop after each step, then a start, ends in the same state.
* A delivery result after the forget writes no history row.
* The plain remove changes nothing it changed before (the existing tests).
* The events, the button, the CLI and the dashboard's question in every shipped language.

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

### Refinements of this record, for the review of this pull request

* **The key in memory after a forget**: kept for the rest of the run, so that a late result
  writes nothing; never stored.
* **Unattributed direct messages stay**: the analysis counted messages by key; one without a key
  cannot be attributed by its claimed name without deleting someone else's.

### As built

The record is built in steps for 2.3.0a3. Each step adds here what it built and where it differs
from the text above.

**The request, the fan-out and the events (#166).** `Observer.forget` runs the steps; the
contact manager takes `forget`, and the outbox, the poller (with telemetry off, the saved
schedule), the contact manager, the devices and the inbox each forget their part as listeners of
`observer.on_forget`. Built as decided, with these readings of the text:

* **The order.** The journal entry, written at once; the listeners (the outbox first); the
  history's rows; the recent messages, refilled from the history, and `history`; the heard node;
  the presence, kept document, advert check and the observer's memories of the key;
  `included`; the retained topic, unless this run cleared it already; the journal entry goes.
  The steps of a removal run after the whole table read, so that the state of that read
  (`retained_contacts`) is in the state file the journal's last write writes.
* **The key in memory** stays only until the contact is added again: from then on its messages
  are recorded as any contact's. The outbox marks the message on the air, by its id: it ends
  `failed` with `contact_forgotten` where it would be put back (an alert, the stop), and the
  stop's save of the queue, written at once, leaves it out.
* **A start** finishes the journal's entries at its first table read, once the listeners are
  wired and the heard nodes are back from the history. An entry whose contact is on the radio
  again (added while the gateway was stopped) is dropped with a warning: forgetting a contact the
  radio holds would delete what this run records of it.
* **What stays besides the list above**: the newest accepted command time of a former command
  sender (`command_timestamps`; a sender in the configuration is protected and cannot be
  forgotten), which guards against a replay as the look-alike memory guards against a
  look-alike; and a removal of its device that waits for Home Assistant's next start, which is
  what takes the device away. A forgotten contact that advertises again is a heard node as any
  other, under `heard_nodes`.
* **`forgotten` in every `contact` event**: `null` where it does not apply, as `request`, `id`
  and `reason` are.

**The command line (#166).** `contacts remove --forget KEY` sends `{"forget": true}`, says on
standard error what goes and what stays, and succeeds on `removed` or `forgotten` without a
reason (`not_forgotten` fails: the history stayed). `history export --contact KEY` writes only
the contact's rows of the table it exports. `contacts forget KEY` is left out: `contacts remove
--forget` forgets a former contact as the request does, by its full key (the contacts' index no
longer lists it, so a label cannot name it).

**Home Assistant and the dashboard (#166).** Every contact's device has *Remove and delete*
(`button.<prefix>_<slug>_forget`, payload `{"forget": true}`) beside *Remove from radio*, with
the same availability. The dashboard's *Remove* presses it, after a question that names what goes
(the chat, positions and readings), what stays (whether the contact may be asked) and Home
Assistant's own history, and that it cannot be undone; *What removing does* says the same. The
words for the event `forgotten` and the delivery reason `contact_forgotten` come with the first
step. The guide's *Privacy* names the action `recorder.purge_entities` for the contact's own
entities; the gateway's entities hold the messages of many contacts and go only with their age.

### Amendments

* Amended on 2026-12-04 (#166), the journal: a remove with `forget` writes its entry before the
  radio's write, not after the radio confirmed the removal, so that a lost link or a stop does
  not lose the forget, as the driver *No half-forgotten contact* asks. A request that ends
  `failed` with `outcome_unknown` (or `internal_error`) keeps it, and the next table read
  decides, in this run or at the next start: the contact gone, it is forgotten, and `removed`
  carries `forgotten: true` (with `request: null` once the request's own result went out); on
  the radio with no removal on its way, the entry is dropped with the warning a start gives,
  and nothing is deleted. A removal known not to have happened (`refused`, the radio's error,
  `not_confirmed`) drops the entry with its result, and so does a request without `forget` for
  the same contact sent after one with it, a plain remove or an add: the latest request counts.
  The same rule ends the entry of a forget whose history could not be written (`not_forgotten`)
  when the contact is added again in the same run, so that a later plain remove and a restart
  do not forget it. A history off by configuration still leaves the entry, as decided: rows of
  an earlier period may be in the database file. Confirmed by `tests/test_forget.py`, also with
  a stop after each step of the forget, as the confirmation asks.
* Amended on 2026-12-04 (#166), a former contact: its forget is taken on any firmware, since
  the radio is not asked; the firmware gate applies to the requests that write, and a remove
  with `forget` of a contact still on the radio is refused `untested_firmware` as before
  (`[contacts] manage = false` still refuses both: the administrator's switch). The forget
  waits until the observer handled the table read that found the contact gone, as the result
  of a write does, and forgets it only if the radio still lacks it; that read no longer makes
  it a heard node again after the forget.
* Amended on 2026-12-04 (#166), a start with an entry: the history's recent messages and node
  row of its contact are not restored into `history` and the heard nodes before the first
  table read, which decides the entry; nothing is deleted before it. That holds wherever the
  recent messages are read from the history before that read, also when the start applies the
  channels shown. An entry that read drops (the contact on the radio again) gives the recent
  messages back from the history, without those of the entries the same read forgets; while
  the history cannot be read, the recent messages stay as they are.
* Amended on 2026-12-04 (#166), the ledger of commands: step 9 also deletes, of a former
  command sender, the time step of its newest accepted code (`command_code_steps`) and the
  times of its wrong codes (`command_code_failures`), which kept its full key in the state file
  and which the list above did not name. Both are bookkeeping of one key's commands. The newest
  accepted command time stays, as *As built* lists it: it refuses a replay of a whole message,
  which the step guarded too, and a forgotten contact is no command sender in the configuration
  (one there is protected), so no code of it is checked until an administrator names it again.
* Amended on 2026-12-04 (#166), the copy before a forget: `history export --contact KEY` writes
  the contact's rows of one table, so a copy takes one run for each of `--table messages`,
  `positions` and `readings`, and the node row has no export. The warning of `contacts remove
  --forget`, the help of `--contact`, the dashboard's question and the guides say so, where
  they named one run as the copy.
