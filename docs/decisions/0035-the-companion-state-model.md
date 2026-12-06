---
status: accepted
date: 2026-12-04
decision-makers: maintainers
---

# The companion state model: presence, positions that age, and confirmed movement, in one module

## Context and Problem Statement

Today (2.2.0, `b02a3d8`) the gateway keeps four separate rules about a companion:

* **Heard.** `heard_at` follows adverts and messages at once. Telemetry answers alone move it at
  most once an hour (`HEARD_REFRESH_S`, `core/mesh.py:29`). Nothing says that a companion went
  silent.
* **Telemetry positions** expire after two unanswered requests in a row, or when the last answer
  is older than `max(1 h, 3 × interval)` ([ADR 0024](0024-telemetry-values-in-home-assistant-expire.md)).
  The tracker then turns `unavailable`, and the document keeps the values (`views.py:144-158`).
* **Advert positions** never expire by time (`views.py:166-171`, `docs/companions.md:204-206`).
  The radio's record keeps a position after its companion stopped sharing it: an advert without
  one leaves the old one in place (`src/helpers/BaseChatMesh.cpp:193-196` at
  `companion-v1.18.0`). [ADR 0025](0025-positions-in-adverts-checked-from-the-packet-log.md)
  errs to warn while the newest advert is unchecked. The documented way out is to remove the
  contact and add it again (`docs/companions.md:195-199`).
* **Movement** has two rules. The observer publishes a new telemetry fix from 20 m on
  (`FIX_MOVED_M`, `core/mesh.py:28`). The scheduler counts a companion as moving from 50 m on
  (`MOVED_M`, `core/telemetry.py:50`). Drift at rest beyond 20 m becomes a route on the map. The
  next request counts from the last request, not from the last report (`core/telemetry.py:492`).

Three issues of the 2.2.0rc2 release check meet here:

* #168: a companion flashed again and silent for days kept a position warning on *Overview*,
  twice and without an age.
* #184: the gateway should clear the old advert position itself; a position should expire when
  reports stop; the last known one should stay on the map with its age.
* #177: a companion at rest should draw no route; the interval should count from the last
  report, polled or pushed.

Their analyses drafted three state machines, three timers and three new entities per companion.
How does the gateway decide once whether a companion is around, where it is and whether it
moves, so that every front end shows one cause and one message?

## Decision Drivers

* Presence ([ADR 0024](0024-telemetry-values-in-home-assistant-expire.md)): a `person` never
  follows a position that nobody confirmed.
* One cause, one message (#168): the fact that matters now outranks older facts, and every fact
  shows its age.
* No old position comes back once a companion stopped sharing it
  ([ADR 0025](0025-positions-in-adverts-checked-from-the-packet-log.md)).
* Privacy: positions reach the gateway only, and the time a last known position stays visible is
  bounded ([ADR 0018](0018-telemetry-pulled-from-the-households-companions.md),
  [privacy.md](../privacy.md)).
* The radio: a write by the gateway never undoes a removal, an advert or a path the radio took in
  between, and `manage = "observe"` writes nothing
  ([ADR 0020](0020-managed-radio-profile-for-the-observer.md)).
* Airtime: the lanes and shares of [ADR 0018](0018-telemetry-pulled-from-the-households-companions.md)
  stay as they are.
* Home Assistant: a component is never conditional and never disabled by default (a disabled
  entity clears the whole device, [platform notes](../platform-notes.md#home-assistant-mqtt)); a
  `person` reads only device trackers.
* The public interfaces only grow ([ADR 0023](0023-public-interfaces-kept-by-a-snapshot.md)).
* DRY and KISS: one module, one entry point, one tick, no new timer.

## Considered Options

The model:

* One pure module with one entry point, fed with the precise time of every report and run by
  the observer's existing tick.
* One rule per issue, where each issue's data lives today: presence in the views, expiry in the
  observer, motion in the scheduler.
* Presence and ages in the dashboard only, from *Last heard* (the template rule of 2.2.1,
  extended).

The last known position:

* A sensor *Last known position* per companion, with coordinates only while the position is last
  known.
* The tracker kept available after expiry, with a forced state or a growing accuracy.
* A second `device_tracker` for the last position.

The clear of an old advert position:

* A fresh read of the one record and the write, in one hold of the command lock, by the contact
  manager's worker, with the radio's push order deciding.
* A write-back from the last table read (the plan of 2.2).
* A read after the write, compared with the write.
* `IMPORT_CONTACT` of the logged advert.

The position at rest:

* The reported fix where the companion came to rest.
* The mean of the fixes at rest.
* Every fix 20 m or more from the last published one (today).

## Decision Outcome

Chosen option: "one pure module with one entry point, run by the observer's tick", with
the *Last known position* sensor, the fresh read in one lock hold, and the reported fix at rest.
It is the only option that gives every front end the same states from one set of times, adds no
timer, and lets new sources and consumers join without new rules.

### The module

* **One pure, total module**, `core/companion.py`, keeps one record per contact of the radio.
  The observer, the poller and the contact manager feed it; the views read it.
* **One entry point**, `reported(key, at, source)`, takes every report with the gateway's
  precise time. The sources: `advert` (a pushed `ADVERT`, and a newer `last_advert` in the first
  table read of a run, at the advert's own time when it lies within the stop and not in the
  future), `message` (its `received_at`), `telemetry` (an accepted answer, with or without a fix),
  `path` (`PATH_UPDATED`, except the path of the gateway's own flood). `pushed` joins with a
  push subscription (see *Open decisions*).
* **Facts it reads, never owns**: the telemetry state and interval of the scheduler
  (ADR 0024 unchanged), the advert check (ADR 0025), whether the radio is live, and the
  configuration.
* **Outputs**, each orthogonal to the others: `presence`, `recent`, `position_state` and
  `motion`. `telemetry_state` stays the scheduler's. Membership stays with the contact manager: a
  removed contact has no document (as today); forgotten (#166) and replaced (#167) contacts are
  events, not presence values.
* **One tick.** The observer's tick (`observer.py:536`) recomputes every contact and publishes
  the documents that changed. The bridge's status loop calls it every 60 s, and every 30 s under
  systemd's watchdog: the loop sleeps `min(60 s, watchdog / 2)` (`bridge.py:76`, `:346`, `:356`),
  and the shipped unit sets `WatchdogSec=60` (`deploy/systemd/meshcore-home-gateway.service:30`).
  Each tick adds the time that elapsed since the last one, never a fixed minute. Telemetry
  outcomes arrive through the poller's step, as today. No new timer.
* **Ages, not times, across a restart.** The module saves its ages in the state file, as the
  schedule does (ADR 0024), and beside them the age of each contact's newest advert
  (`advert_heard_at`, *Positions*): a restart revives nothing. Presence counts only the time the
  gateway listens, so a stop expires none of it; a position's currency counts true time (*Which
  clock counts*, under *Positions*). An age below zero (the clock went back) counts as zero. The
  state file holds no position beyond what it holds today (a current companion's kept document).
* **One set of times decides every state, and every front end reads the result.** The cost, a
  module that grows with each consumer, is held by keeping each rule only in its tables; the
  module is 261 lines.
* **A start without saved ages.** A contact without an entry of the module in the state file (the
  first start of 2.3 after 2.2, a state file lost or unreadable, a contact added while the
  gateway was stopped) takes its last report from what the gateway kept before, the newest of:
  the `heard` time and `heard_via` the observer restores from the history
  (`observer.py:228-232`, `_restore_contact`, `core/mesh.py:150-156`); the last answer of the
  saved schedule (`answered_age_s`, ADR 0024); and the record's `last_advert`, when it is not in
  the future. Its silence is the time from that report to the gateway's stop, the newest
  `saved_at` of the state file's records (`state.py:839`, `:931`); the stop itself is not
  silence. Without a saved stop the silence runs to the start: it errs to quiet, never to heard.
  `never` is only for a contact with none of these. So after the update into 2.3 *Heard* and
  *Last heard* agree from the first tick.

### Presence (#168)

| `presence` | Condition | Asked companion | Other contact |
| --- | --- | --- | --- |
| `heard` | silent for less than W, and, if asked, fewer than two unanswered requests in a row since its last report | W = `max(1 h, 3 × its interval)`, ADR 0024's bound | W = 24 h |
| `quiet` | not `heard`, silent for less than L | L = 24 h, the telemetry day | L = 7 days |
| `long_quiet` | silent for L or longer | | |
| `never` | no report since it became a contact | | |

* **Asked** means a candidate the poller asks now. While telemetry is off or paused, the gateway
  asks nobody, and every contact counts as not asked.
* **Silence counts only while the gateway listens.** The tick adds the elapsed time to each
  contact's silence while the radio is live. Time with the gateway stopped or its radio away is
  not silence: the gateway heard nothing, so it says nothing about the companion. A newer
  `last_advert` in the first table read after a stop is a report (above). This keeps the rule of
  2.2.1 ("after a start each companion has a day to be heard", decided for the patch) in the
  gateway, and makes it exact.
* **Thresholds are fixed.** They reuse ADR 0024's bound and the telemetry day; there is no new
  setting. So presence and position currency cannot drift apart, and nobody has to tune a knob
  whose effect only shows after days. Erring to quiet after a start without saved ages never
  claims a companion is heard that was not.
* **`recent`** is `true` while a contact is silent for less than 24 h, the telemetry day,
  whether it is asked or not. It is not a presence value: an asked companion is `quiet` from
  W on and still `recent` until the day is over. It is the one fact that decides whether a
  companion's advert position is a problem (*What the dashboard shows*, below), so the module
  owns the 24 hours, and the dashboard and the *Overview* count read the same output.
* `heard_at` keeps its meaning and its hourly step while answers come. It also follows a path
  update at once, with `heard_via` `path`: a path the companion sent is hearing from it. When a
  companion turns `quiet`, `heard_at` catches up to its last report. So the time shown beside a
  silence is exact, and *Last heard* writes one more recorder row per silence, not one per
  answer.

### Positions (#184)

Every published position has a **report time**, `position_reported_at`. It is defined by two
other keys, so that it cannot drift from them:

* for a position from telemetry, it equals `position_received_at`, which already publishes "the
  newest telemetry answer that carried a position (also when it did not move)" (`views.py:150`,
  [mqtt-api.md](../mqtt-api.md), contact document);
* for a position from adverts, it equals `advert_heard_at`, a new key: the gateway's time of the
  newest advert it heard from the contact, which carried the position (a checked advert without
  one ends it).

`advert_heard_at` is published for every contact type and whatever the position's source, so a
warning can say how old a companion's advert is while its position comes from telemetry, and a
site's advert says when the site was last heard. It is on the gateway's clock, not the contact's
(`last_advert`), which an unsynced companion gets wrong. It survives a restart: the state file
keeps its age beside the module's ages. Where the key a report time needs is `null` (no advert
heard yet, or ages or a schedule restored after the clock went back), the fix's own time stands in
(`Fix.at`, `core/mesh.py:231-251`). `position_received_at` keeps its meaning and stays a
telemetry time; extending it to adverts would change what it means.

| `position_state` | Condition | Map |
| --- | --- | --- |
| `current` | telemetry: current by ADR 0024, and reported less than 2 × the interval ago; a companion's advert: reported less than 1 h ago | the tracker's marker |
| `ageing` | telemetry: still current by ADR 0024, but no fix reported for 2 × the interval or longer | the tracker's marker; lists show the age in grey |
| `last_known` | not current because reports stopped (silence), and reported less than the horizon ago | a blue-grey clock marker at the last position |
| `fixed` | the advert position of a repeater, room server or sensor: a site, without expiry (as today) | the tracker's marker |
| `null` | withdrawn, older than the horizon, or no position | none |

* **Silence ages a position.** It is ADR 0024's rule for telemetry (two unanswered requests, the
  time bound, telemetry paused, the radio away), and 1 h after its report for a companion's
  advert position (`CURRENT_MIN_S`, `core/telemetry.py:74`). An advert is a one-off broadcast with
  no answer behind it, so it gets ADR 0024's least bound. A household that wants a `person` to
  follow a companion uses telemetry, and the dashboard flags sharing in adverts as a problem
  anyway.
* **Withdrawal ends a position at once, without a last known one.** Withdrawal means a checked
  advert without a position; answers that are current but carry no fix for more than an hour
  (`no_position`, `LOCATED_S`, `core/telemetry.py:76`); an exclusion from telemetry; a removal
  from the radio; or telemetry switched off in the configuration. `position_state` becomes
  `null` at once: the tracker turns unavailable, and *Last known position* carries no
  coordinates. A lost fix withdraws nothing: the firmware keeps reporting the last valid one
  (`src/helpers/sensors/EnvironmentSensorManager.cpp:927-955` at `companion-v1.18.0`). So
  withdrawal is the owner's choice, not ageing, and the gateway honours it at once. The fold
  names the reason (GPS off, location not allowed, excluded), so the end is transparent.
* **The last known position.** *Last known position* holds a time only while the tracker no
  longer stands behind the position (`ageing`, `last_known`). So it writes rows per absence, not
  per answer, and while the position is current the tracker carries it. Its position is the
  newest the companion reported, with that report's time: an excursion that silence ended
  included (*Movement*).
* **The coordinate keys keep their documented rule.** `latitude`, `longitude`, `altitude_m`,
  `position_at` and `position_source` stay "its newest known position", and "a position from
  telemetry expires (`position_current`); the document keeps it" (`docs/mqtt-api.md`, contact
  document; `views.py:144-148`, `:163-168`). So the document still holds an expired telemetry
  position in `last_known`, after `no_position`, with telemetry switched off and past the
  horizon, as 2.2 does. A checked advert without a position, an exclusion and a removal already
  take the coordinates away today (`core/mesh.py:231-239`, `:332-350`; a removed contact has no
  document). `position_state` says whether the gateway still stands behind them; every entity and
  card follows `position_state`, never the bare coordinates. Setting them to `null` would change
  what `latitude` means ("its newest known position"), which is breaking within 2.x
  ([compatibility](../development.md#compatibility)). The broker is the household's, and every
  entity follows `position_state`. It waits for 3.0
  ([#252](https://github.com/dkuenzel/meshcore-home-gateway/issues/252), *Revisit when*).
* **The horizon** is `[telemetry] last_known_days`, 7 by default, 0 to 30. It bounds how long
  Home Assistant shows a silent companion's last known position: after it, `position_state` is
  `null`, and no entity carries the position. 0 shows no last known position: silence then ends
  a position as withdrawal does. With the history on, the horizon is never longer than
  `[history] positions_days`. The horizon applies with or without the history; without the
  history the gateway also loses the position at a restart, as it loses today's expired values.
  The horizon is a privacy retention, not part of the ageing: it bounds what the map shows now.
  The recorder's retention and its documented exclusions bound the past, for the tracker as for
  the *Last known position* sensor.
* **The horizon's default is a change for existing installations.** Up to 2.2 no last known
  position shows (as `0` would). The settings registry therefore records the key's first default
  with the effect *widens* against that behaviour
  ([ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md)): a new
  installation shows last known positions for 7 days, and the update into 2.3 asks before it
  shows them; an unattended update writes `last_known_days = 0`.
* **Which clock counts.** Two clocks, each for its own question. Presence counts only the time
  the gateway listens (*Presence*). A position's currency counts true time, as ADR 0024's saved
  schedule does (`Scheduler._restore`, `core/telemetry.py`: the age of the last answer plus the
  time stopped): a short restart expires nothing, since the ages are saved; a radio that is away
  ages it, and so does a stop longer than the bound, since nobody confirmed the position
  meanwhile (a `person` must not stay `home` on a position nobody confirms). The first answers
  confirm it again within minutes. The horizon is a retention and follows the wall clock, as the
  history's purge does. Every time shown is a wall time.

### Movement (#177)

One movement rule replaces the two of today (`FIX_MOVED_M`, `MOVED_M`). It applies to telemetry
fixes only; advert positions follow ADR 0025.

* **The reference** is the telemetry fix the gateway publishes, and nothing else (R1). The poller
  passes it with every answer (`telemetry_poller.py`, `rest=`), and the scheduler takes it
  whenever it differs from its own: after a restart the companion rests there, in the class
  saved; after an advert took its place, or none is published, the next fix is published; after
  silence settled an excursion (R4, below), the companion is on a trip from it. So the rule and
  the document never disagree about where a companion rests.
* **At rest** the published position is the reported fix where the companion came to rest: the
  last fix of its trip, with the accuracy of 15 m (`TELEMETRY_ACCURACY_M`, `views.py:28`). It is
  not a mean. Each answer with a fix refreshes the report time, never the coordinates.
* **An excursion** is a fix farther than the rest radius R from the reference. R is
  `[telemetry] rest_radius_m`, 50 m by default (today's `MOVED_M`), 25 to 500. The gateway holds
  the fix in memory and asks once more after the moving interval (a probe, inside the lanes).
* **A probe within R drops the excursion.** It is neither published nor stored.
* **A probe beyond R confirms the move.** The excursion fix and the probe fix are published, so
  the trip starts where the move was seen. Every fix of the trip is then published, and only the
  fixes of a trip draw a line.
* **An answer changes the published fix only when the rule publishes it** (R2), whatever the
  source of the position it would replace: a kept, held or dropped fix replaces no position, one
  from an advert included. Where there is none, the answer's fix is taken; the rule publishes it
  at any rate, as it has no reference.
* **Silence settles a held excursion** (R4). When the position turns `last_known` while a fix is
  held (the probe and its retry went unanswered: a companion that left range right after one
  far fix), the held fix becomes the published one, with its own time, and is stored. The last
  known position is then the newest place the companion reported, not where it rested before it
  left. Silence settles the hold rather than dropping it, because a resting companion within
  range answers its probe: a probe unanswered right after a far fix is itself evidence of a
  departure. The rare case, a stray fix, a lost probe and its retry, and then silence, shows the
  stray place as the last known position, with its own time. While the companion is silent the
  tracker does not show the settled fix, as it is unavailable in `last_known`, and a `person`
  never follows the sensor. The companion counts as on a trip from that fix, so its next fix is
  published at once, and a companion that comes home goes from unknown to home without passing
  through the far place. An answer without a fix within the hour of it makes it current, as it
  does for the last fix of a trip (ADR 0024); a companion answers without one only with its GPS
  off or its location not allowed, since the firmware otherwise reports its last valid fix. A
  withdrawal (with the horizon at 0, silence itself), or an advert whose position took the place
  of the fix the excursion was measured from, discards the held fix instead.
* **A trip ends** with two answers within R of each other (today's `STILL_POLLS`). The interval
  then doubles from the moving interval up to the rest interval (90 s, 3, 6, 12, 15 min next to
  the gateway), instead of jumping.
* **The interval counts from the last report**, polled or pushed: `due = last report + interval`.
  An unanswered request keeps its back-off from the request. Adverts, messages and paths end a
  back-off, as today (`core/telemetry.py:340-356`), and never postpone a request.
* **Published**: `motion` (`resting` or `moving`, `null` for a contact without a telemetry
  position) and `motion_since`. A probe counts as resting and the settling as moving: the inner
  states stay private, and a later value is a compatible addition.
* **Restart**: the class is saved as today; the reference is the published fix, which the first
  table read restores from the history (R1). No new position is stored. A held excursion is
  saved as on a trip: its fix lives in memory only, and the scheduler does not see a settle, so
  after the restart the next fix is published at once, from the settled fix or from the rest.
* **A position a companion broadcasts** is its newest report and replaces a telemetry fix
  (ADR 0025). The rule starts again from the next answer, so such a companion draws a point per
  advert, one more reason to stop sharing.
* **Each hold, drop, confirm and settle** writes one debug line with its distance in metres from
  the published fix, never a coordinate: the measurement of R in the field, without a new
  interface.
* **Hints** (a path change, a message over another path) are an extension point of the model,
  off in this increment.

R is twice the cell of the payload plus a receiver's error and half Home Assistant's default home
zone, so drift at rest stays inside it. The probe delays only the start of a move from rest, since
trip fixes and an arrival during a trip are published at once. The published fix is what the
companion reported, with 15 m accuracy, so zones work as before.

Telemetry carries no accuracy or fix age (`src/helpers/sensors/EnvironmentSensorManager.cpp:684-689`
at `companion-v1.18.0`: latitude, longitude and altitude only), so the gateway can judge a fix only
by the next answer. The probe guards the start of a move, where a false zone change does the most
harm. A stray fix during a trip or at its start draws one spike and may touch a zone for one
interval, as with any GPS tracker in Home Assistant. A speed gate (Traccar's `filter.maxSpeed`)
would catch only jumps of kilometres within 90 s, a lot of machinery for little.

### The automatic clear (#184)

The radio's record keeps no position that its newest checked advert lacks. The firmware has no
command that changes only the position: `ADD_UPDATE_CONTACT` (9) writes the whole record, and
adds a key that is not in the table (`MyMesh.cpp:194-217`, `:1328-1348` at `companion-v1.18.0`).
So the clear is designed against the race.

* **When**, all of:
  1. the record holds a position;
  2. the gateway checked the record's newest advert (ADR 0025), and it carries none;
  3. the radio is connected, and the profile writes: tested firmware with `manage = "auto"`, or
     `"always"`; never with `"observe"`;
  4. no push for this key in the last 10 s, one attempt per contact and advert, one clear per
     contact per 10 minutes.

  It is triggered where the observer logs "its advert carries no position (the radio's record
  keeps an older one)" (`observer.py:723-733`), and by a sweep when the session becomes live.
  Only companions qualify: they are the only type whose adverts are checked
  (`core/mesh.py:24-25`).
* **Who.** The observer marks the contact for a clear, and the contact manager's single worker
  does it. The worker takes jobs one at a time (`contact_manager.py:329-347`), so a clear never
  overlaps an add or a removal by the gateway. The marks are a set of keys beside the queue of
  requests, never in it: that queue holds at most 8 (`MAX_WAITING`, `contact_manager.py:67`,
  `:117`), and a full one refuses a household request as `busy` (`:159`). The worker takes a
  marked clear only while no request waits, one at a time. So a sweep at connect never takes a
  household request's place. The worker sees the session only after the profile's own contact
  writes at connect (ADR 0020).
* **How, in one hold of the session's command lock:**
  1. `GET_CONTACT_BY_KEY` (30) reads that one record as the radio has it now
     (`MyMesh.cpp:1371-1377`). `ERR_NOT_FOUND` ends the clear: the contact is gone. The answer's
     frame number is s0 (`radio/session.py:766-778` numbers every frame).
  2. The fresh record must hold a position and the checked `last_advert`; otherwise a newer
     advert came, and its own check decides later.
  3. `ADD_UPDATE_CONTACT` with the record's own bytes 0–134 and eight zero bytes: the position
     0, 0 and no `lastmod`, so the radio stamps the change. The write is withdrawn, unsent, when
     a push for this key (`ADVERT`, `PATH_UPDATED`, `CONTACT_DELETED`) arrived after s0
     (`_command(..., unless=...)`, `radio/session.py:847-875`); it is tried once more after 10 s.
  4. Its `OK` is frame s1. The firmware writes pushes and answers to one link in the order it
     handles them: `MyMesh::loop` handles the link and the radio in one thread
     (`MyMesh.cpp:2415-2434`), and writes pushes at once (`:342-411`). So a push for this key
     between s0 and s1 is a change the radio made between the read and the write. The gateway
     then undoes its own effect: `CONTACT_DELETED` → `REMOVE_CONTACT`; `PATH_UPDATED` →
     `RESET_PATH`; `ADVERT` → that newer advert counts as not checked, which errs to warn
     (ADR 0025) until the next advert. It never writes logged data back. The order is inferred
     from the code; the session's tests show what the gateway does for each order, and a
     firmware test of it is tracked in
     [#253](https://github.com/dkuenzel/meshcore-home-gateway/issues/253). A wrong inference
     costs at most a warning until the next advert, ADR 0025's class of an advert the gateway
     could not check.
* **Then** the table read that every contact write triggers shows the record without a position.
  The observer publishes; the `contact` event `position_cleared` (key, prefix and name, never a
  coordinate) and one info line follow. The name is the one the observer keeps, canonical by
  default ([ADR 0034](0034-untrusted-text-from-the-mesh.md)).
* **Bounds.** A clear takes a token of the contact manager's radio-work budget
  (`contact_manager.py:70`, `:356`), and only while more than half of the burst is left, so the
  household's requests come first. It waits for the next tick otherwise.
* **Visibility.** The `settings` document lists the contacts whose record still holds a position
  their newest checked advert lacks (`contacts_old_advert_position`, `…_total`): waiting, failed,
  or not written under `observe`. `probe --list profile` gains the line kind
  `old_advert_position`.
* **What others see.** The radio writes its contacts file within 5 s (`LAZY_CONTACTS_WRITE_DELAY`,
  `MyMesh.cpp:112`). Its stored advert is the newest, which carries no position either
  (`BaseChatMesh.cpp:190`). Nothing is transmitted. The next advert with a position brings it
  back, and the check warns.
* **The codec** gains `get_contact_by_key` and `contact_without_position(record)`. Both work on
  a record the radio sent; the codec gets no general contact writer, so ADR 0020's deny list keeps
  its meaning.

### The advert check survives radios that clear withdrawn positions (G0)

A proposed firmware change (U1, see *Open decisions*) makes an advert without a position clear
the stored one. With it, `from_record` (`core/adverts.py:86-93`) reads a record that turned to
0, 0 as proof of a flagged advert, and `outcome` lets that evidence win over the adjacent log
(`core/adverts.py:133`). The warning then never ends: 3 of 9 advert tests fail against such a
build, 2 of them for this reason (the harness run of 2026-11-15 in the analysis on #189).

* A record that turned to **none** stops being evidence on its own when an adjacent log exists:
  the adjacent log decides, which at receive delay 0 is never a forged copy (ADR 0025).
* A record that turned to **another position** stays evidence: both firmwares need the flag for
  it.
* Without a log, a change to none still errs to warn.
* The gateway's own clear writes 0, 0 without a newer advert, so `from_record` ignores it
  (`core/adverts.py:89`).
* The firmware tests build a second, patched companion as a variant in
  `tests/firmware/sources.toml`, pinned like the first
  ([ADR 0026](0026-gateway-tested-against-the-real-firmware-built-natively.md)).

G0 needs no detection of the firmware and changes nothing on stock firmware. It must merge before
the gateway's radio runs a firmware with U1, from a fork or from an upstream release.

### Home Assistant

| Entity | Change |
| --- | --- |
| *Heard* (`sensor`, new; unique ID `…_presence`, entity ID `sensor.mesh_<slug>_heard`) | device class `enum`, options `heard`, `quiet`, `long_quiet`, `never`; state `presence`; the attribute `recent`; no entity category; unknown for a document of an older version |
| *Last known position* (`sensor`, new; unique ID `…_last_position`, entity ID `sensor.mesh_<slug>_last_position`) | device class `timestamp`, icon `mdi:map-clock-outline`, no entity category; state `position_reported_at` while the position is `ageing` or `last_known`, else unknown; the attributes `latitude`, `longitude`, `gps_accuracy` (telemetry only) and `position_source` only while `last_known` |
| *Position* (`device_tracker`) | available while `position_state` is `current`, `ageing` or `fixed`; a document without the key keeps today's rule (`position_current is not false`, `mqtt/contact_devices.py:119-123`); new attributes `motion` and `motion_since` |
| *Position in adverts* (`binary_sensor`) | new attribute `advert_heard_at`, so a warning can say how old the advert is: the card of a position broadcast to everyone shows it beside each device |
| *Last heard* | unchanged; exact once the companion is quiet (above) |
| *Position in adverts* on the gateway's device | new attributes `recent` and `recent_total`: the companions that carry their position and are `recent` (heard within the last day) |

* **Announced for every companion and every contact of a type the gateway asks, enabled.** They
  come with the device, are never disabled by default, and stay once announced (the keep rule,
  `mqtt/contact_devices.py:239-242`). The tracker of every such contact is announced from the
  start too, in the same pre-release (#169 step 1); today it appears with the first position
  (`mqtt/contact_devices.py:417`).
* **At most one entity of a contact carries coordinates at a time.** The tracker carries them in
  `current`, `ageing` and `fixed`; the sensor only in `last_known`. An unavailable tracker carries
  no position attributes (core `helpers/entity.py:1124-1130`, 2026.10.2). The rule of
  `mqtt/contact_devices.py:12-14` becomes "at most one entity per contact at a time".
* **A sensor never moves a `person`**: a `person` reads only `device_tracker` entities and skips
  unavailable ones (core `components/person/__init__.py:85`, `:93`, 2026.10.2). So a sensor can
  never put anyone in a zone, and the presence trap of ADR 0024 stays closed. A tracker kept
  available, or a second tracker, would reopen it; a disabled-by-default entity would clear the
  device, so both new entities are enabled.
* **The last known sensor shows its age without a state per minute**: Home Assistant renders a
  timestamp relative ("3 hours ago") in rows, tiles and more-info.
* **Motion gets no entity of its own** (the maintainer's decision): it is a document key and two
  tracker attributes. Its changes fall on fixes that are published anyway, so they add few
  recorder rows.
* **Not exposed to Assist by default**: enum and timestamp sensors are not among the domains and
  classes Home Assistant exposes by default (`homeassistant/exposed_entities.py`, 2026.11.0).
* **Recorder**: *Heard* writes one row per change of presence; *Last known position* about five
  rows per absence; nothing per answer.
* **Homie**: each contact's node gains `presence` and `position-state` (enums with the documents'
  values). `position` keeps the coordinates while the document has them.

### What the dashboard shows

**One cause, one message.** Every card that names a companion reads its state through one macro.
The highest state below is the one message; the states and facts below it show muted, with
their age, and raise no problem.

| Precedence | State | The row says |
| --- | --- | --- |
| 1 | the gateway offline, or its radio away | one line at the top ("The radio is away since 09:05"); no companion row raises a problem |
| 2 | a former contact (on its chat page) | "No longer a contact of this radio" |
| 3 | `long_quiet` | "Not heard for 5 days" |
| 4 | `never` | "Not heard yet" |
| 5 | the advert fact, while the companion is `recent` | "Its position is public", amber, with the advert's age and the way out |
| 6 | `quiet` | "Not heard for 3 h" |
| 7 | the other facts: battery, position state, and the advert fact once the companion is not `recent` | each with its age (below) |
| 8 | `heard` | the facts as today |

* **The advert fact.** It is a problem (amber, with the advert's age and the way out) while the
  companion is `recent`, `quiet` included: a position broadcast to everyone matters while the
  companion may still be out there sending it. Otherwise it is a grey dated line in the details.
  The row reads the contact's `recent`; the *Overview* problem "a position broadcast to everyone"
  reads the gateway's `recent` attribute, which counts the same output, not a template rule. This
  is 2.2.1's decided rule (#168: a companion not heard for 24 h leaves the problem, and its advert
  fact stays visible, muted and dated), now decided by the gateway.
* **The status line names; the row explains.** The status line says "Needs a look: Bob's position
  is public". The row carries the mark, the advert's age and the action. No card repeats the
  status line's sentence.
* **Positions in lists** (*Where everyone is* on *Overview* and *Map*):
  * `current`: the place, "since 10:31";
  * `ageing`: the place, then grey "position from 10:31";
  * `last_known`: grey `mdi:map-clock-outline` and "last known 3 hours ago", with the zone's name
    when it lies in a zone;
  * `null`: "no position", with the reason in the fold (GPS off, location not allowed,
    excluded).
* **The map.** The generated map lists each companion's *Last known position* beside its tracker,
  with `color: blue-grey` and `label_mode: icon`. `blue-grey` (#607d8b) is the one theme colour
  measured at 3:1 or more against white, near-black and both assumed map land tones (4.37, 4.32,
  3.81 and 3.65, computed for #184's analysis; WCAG 1.4.11). The browser check measures no
  colour: its screenshots show the marker on the real tiles, for a person to compare. The
  tracker's trail leads to it. Fewer lines appear, because only trips draw.
* **Words beside every icon** (WCAG 1.4.1), rows in two columns at 360 px, every new text in the
  catalogs, and a text for every value of `presence`, `position_state` and `motion` in every
  language, by the guard test of codes and texts
  ([design §6.12](../design.md#612-translations)).
* **Texts that change.** "A device whose position is not current has no marker, only its line"
  becomes "A device not heard from shows where it was last, in blue-grey with a clock, for N
  days". N is the horizon in effect: `telemetry.last_known_days` of the `config` document, at
  most `history.positions_days` while the history is on. At 0 the sentence is left out, and the
  old one stays. The text says no more than the data carries. The advert card drops "remove its
  contact and add it again": the gateway clears the record itself.
* **What waits for the redesign** (2.4, #170): the marks on every card, and the *now* map without
  lines and the *trips* map. 2.3 changes the cards that show these facts today.

### Public interfaces

| Interface | Change | Compatible |
| --- | --- | --- |
| MQTT, `contacts/<key>` | new keys `presence`, `recent`, `position_state`, `position_reported_at`, `advert_heard_at`, `motion`, `motion_since`; a new value `path` of `heard_via` | yes: new keys and a new value |
| MQTT, `contacts` | new keys `advert_carries_position_recent`, `…_recent_total` | yes |
| MQTT, `contact` event | new `event_type` `position_cleared` | yes: a new value |
| MQTT, `settings` | new keys `contacts_old_advert_position`, `…_total` | yes |
| MQTT, `config` | new keys `telemetry.rest_radius_m`, `telemetry.last_known_days` | yes |
| MQTT, Homie | new properties `presence`, `position-state` | yes |
| Configuration | new optional `[telemetry] rest_radius_m` (50, 25–500) and `last_known_days` (7, 0–30) | yes: new optional settings |
| Command line | new line kind `old_advert_position` in `probe --list profile` | yes |
| Home Assistant | two new entities per contact; new attributes of the tracker and of both *Position in adverts* sensors | yes: new entities and attribute keys |

No key, value, entity or option is removed or renamed, and no key changes its type or meaning
([compatibility](../development.md#compatibility)). In particular the coordinate keys keep the
documented "a position from telemetry expires (`position_current`); the document keeps it"
(`docs/mqtt-api.md`, contact document): a withdrawn position, and one past the horizon, ends in
`position_state` and in the entities, not in the coordinates (*Positions*, above).
`position_reported_at` adds no second meaning to a telemetry time: it is `position_received_at`
for telemetry, and a test keeps the two equal. These behaviours change, listed under *Changed*:

* A companion's advert position expires 1 h after its report; a `person` that relied on it turns
  `unknown` after that hour.
* `position_at` keeps its meaning, "when the position last changed"; it changes with a confirmed
  move instead of every 20 m.
* `position_current` keeps every value and its meaning; `null` still means "no position, or one
  from adverts". The documentation's "which does not expire by time" goes; `position_state` tells
  whether an advert position is current.
* `heard_at` follows path updates (`heard_via` `path`), and catches up to the last report when a
  companion turns quiet.
* The gateway writes contact records under the managed profile without a request.
* A new installation shows last known positions for 7 days; an existing one only once its
  administrator takes the new default (ADR 0036).

`make interface` records the additions. The behaviours are checked by tests, not by the snapshot.

### Consequences

* Good, because a silent companion says so, with its age, and its old facts stop raising
  problems: one cause, one message on every card.
* Good, because a companion that stops answering leaves the map by itself and stays visible,
  dated, at its last place for up to `last_known_days` (7 by default).
* Good, because a withdrawn position never comes back, and the workaround "remove the contact and
  add it again" goes.
* Good, because a companion that stopped sharing no longer warns after an advert the gateway
  missed: the record now says what its newest advert carried, so ADR 0025's fallback becomes
  exact.
* Good, because a resting companion draws no route: in a simulation with assumed noise, 1 to 2
  points a day instead of about 24 to 61 (#177's analysis).
* Good, because one module serves the later consumers without new rules: *Enrolling*'s
  "answering" check (2.3a4), #167's replace candidate ("heard after OLD's last report"), #188's
  "heard again", and pushed reports.
* Bad, because the gateway now writes contact records on its own initiative, under the managed
  profile. It writes only what the companion's own newest checked advert says, never a position;
  `manage = "observe"` is the only way to stop it.
* Bad, because every Home Assistant user sees each companion's presence, and its last known
  position for up to `last_known_days` (T7). The recorder keeps both for its `purge_keep_days`
  (10 days by default), longer than the horizon.
* Bad, because a confirmed move shows one probe later: 90 s next to the gateway, up to about
  5 minutes over three repeaters. A zone change waits as long.
* Bad, because an unconfirmed excursion is data the gateway received and drops when its probe
  lies within R. A companion that leaves range right after one far fix shows that fix as its last
  known position once silence settled it (R4), and on the tracker only as the last fix of a trip
  shows: after an answer without a fix within the hour of it. A stray fix right before a silence
  shows there as well.
* Bad, because without fix quality the gateway cannot tell three classes of outlier from a real
  move: a stray fix during a trip (every fix of a trip is published), a jump that coincides with
  the start of a real move (the probe confirms both), and an offset that lasts longer than one
  probe, as GPS indoors can (confirmed as a short trip). Each heals by itself: two answers within
  R end a false trip, and none can lock a companion out the way a speed filter can.
* Bad, because a companion that answers again after silence from a place beyond R of its last
  known position is probed before that place is published: until the probe, the last known
  position shows as current (90 s next to the gateway). The probe protects the common case, a
  companion back at home whose first fix after silence, or after its own restart, is an outlier.
* Bad, because a restarted companion reports the position saved with its settings until its GPS
  has a fix in this boot (O3: `examples/companion_radio/MyMesh.cpp:981` sets the sensor's position
  from the settings at start, at `companion-v1.18.0`). Outdoors the probe usually catches it, as a
  cold fix comes within a minute; indoors it persists and is confirmed, so a companion that
  rebooted elsewhere within the mesh's range can show at its saved place, often home. Telemetry
  says nothing about a reboot or a fix's age; the fix is upstream (*Revisit when*).
* Bad, because a companion's advert position is current for an hour only. A household that shares
  positions in adverts on purpose sees them turn last known.
* Bad, because two new entities per companion add to the device page and the entity list.
* Bad, because the retained document still carries a withdrawn position, and one past the
  horizon, as 2.2 does: a broker client that reads `contacts/<key>` reads the newest known
  position as long as the gateway keeps it (in memory, and across a restart from the history for
  `positions_days`). The horizon bounds what Home Assistant shows,
  not what the bus keeps. Ending it in the document is a breaking change and waits for 3.0
  ([#252](https://github.com/dkuenzel/meshcore-home-gateway/issues/252)).
* Neutral, because a push lost on a TCP link during the few milliseconds of a clear can leave the
  older advert's fields in the record until the next advert. It is the class of ADR 0025's
  "an advert the gateway could not check".

### Trust boundaries

* **B1, the air.** A contact outside the household (T3) can make the gateway clear its own
  record's position, at most once per 10 minutes, by an advert without one. A stranger (T1)
  cannot: only checked adverts of a contact count. The clear only erases a position from a
  record, and never writes one. A forged unflagged copy decides only in ADR 0025's residual case,
  and G0 keeps the adjacent log deciding. Nothing new is transmitted.
* **B2, the radio's link.** The gateway sends one new read (30) and a contact write (9) outside
  connect, under ADR 0020's firmware gate. It trusts the firmware's push order, inferred from the
  code; a wrong inference costs at most a warning until the next advert, and a firmware test of
  the order is tracked in [#253](https://github.com/dkuenzel/meshcore-home-gateway/issues/253).
* **B3, the broker.** The documents gain keys. No new request is accepted.
* **B4 and B5, Home Assistant and its users.** Presence and last known positions reach every
  user (T7) and the recorder (T8), and not Assist by default. `privacy.md` describes what the
  released gateway keeps, so the pull request that implements this record adds there: *Heard*
  and the attributes of *Last known position* are recorded for the recorder's `purge_keep_days`
  (10 days by default, longer than the horizon); every Home Assistant user sees last known
  positions on the map for up to `last_known_days`; the retained document keeps the newest
  position as in 2.2; and the recorder exclusions for both sensors.
* **B6, the container.** The state file gains ages, the age of each contact's newest advert among
  them, never a position. The history gets fewer rows at rest, and an unconfirmed excursion only
  once silence settled it as the last known position.
* **B7, the project.** Not touched.

The threat model's rows T3 (a bounded clear of its own record) and T7 (presence, and last known
positions for up to `last_known_days`) say so, from 2.3 on.

### Confirmation

* **Pure units** of `core/companion.py`: every transition by time, report and failure; asked and
  not asked; listening and deaf time; restored ages; the clock going back; an interval change;
  ticks 30 s and 60 s apart giving the same states; `recent` for asked and other contacts,
  `quiet` and `recent` at once included. A start without saved ages: from a state file and a
  history written by 2.2 (the silence counts to the saved stop, never `never` for a contact the
  history heard), from the record's `last_advert` alone, with a future `last_advert`, without a
  saved stop, and one contact without an entry beside others with one.
  Properties (hypothesis): without a new report the states never move towards `heard` or
  `current`; a report with a fix always gives `current`; a withdrawal always gives `null`;
  `last_known` never follows a withdrawal; noise within R never changes the published fix.
* **The movement rule through the real scheduler and observer** (hypothesis, answers near, far
  and without a fix, requests unanswered, adverts with a changed position, exclusions and
  restarts, in any order): after each answer the scheduler's reference is the telemetry fix the
  observer publishes; a held fix shows as `current` or `ageing` only once its probe confirmed it,
  and one silence settled only as the last fix of a trip does, after answers without a fix within
  the hour of it; a last known telemetry position lies within R of the newest fix reported. A
  companion that comes home after a settled excursion, also across a restart, never shows the far
  place as current.
* **The scheduler**: probe timing, the settle doubling, the base on the last report, the lanes
  still bounding, a restart.
* **Codec**: golden frames for command 30 and for the cleared record (bytes 135–142 zero, no
  `lastmod`).
* **Session** on a fake transport: a push before the write withdraws it; a push between write and
  `OK` gives `REMOVE_CONTACT`, `RESET_PATH` or an unchecked advert; no other command runs between
  read and write.
* **Contact manager**: a removal queued during a clear runs after it; a clear of a removed
  contact writes nothing; `observe` writes nothing; the budget's half; a sweep with more
  candidates than the queue holds (nine), then a household add and a removal: neither is refused
  `busy`, and both run before the remaining clears.
* **Views**: `position_reported_at` equals `position_received_at` for every telemetry position
  and `advert_heard_at` for every advert position; `advert_heard_at` for every contact, and its
  age across a restart in the state file; the coordinates of a 2.2 document are kept
  after `no_position`, with telemetry switched off and past the horizon, while `position_state`
  is `null`.
* **Advert check (G0)**: the rule table on both firmware behaviours; the harness suites against
  the stock and the patched companion.
* **Emulated radio** (`tests/radio_emulator.py` gains command 30): share, stop, checked advert,
  record 0, 0, one `position_cleared`; the sweep after a restart; states over a set clock in the
  documents and retained topics.
* **Real firmware** (ADR 0026): command 30 answers the record; the cleared record survives a
  reboot; `lastmod` moves; an advert delivered while the write is queued arrives before the `OK`
  (not built yet: [#253](https://github.com/dkuenzel/meshcore-home-gateway/issues/253)).
* **Home Assistant contract tests** on 2026.10.2 and 2026.11.0: the tracker unavailable and the
  sensor with coordinates in `last_known`; a `person` follows only `current` and `ageing`; a 2.2
  document keeps today's behaviour; an advert-only tracker turns unavailable after an hour; the
  map card with `color: blue-grey` and `label_mode: icon` loads on both. Both options and the icon
  `mdi:map-clock-outline` are in the frontends 20260930.4 and 20261028.4 (a string check of the
  bundles, 2026-11-15).
* **Dashboard rules**: every card naming a companion reads its state; no card repeats the status
  line; every icon has a word; a `quiet` companion that is `recent` keeps its advert problem, and
  the row and the *Overview* count agree for it; the map's help text names the horizon in effect
  and leaves out the sentence at 0; mutants.
* **Codes and texts**: the guard test of
  [design §6.12](../design.md#612-translations) covers `presence`, `position_state`, `motion` and
  the `position_cleared` event in every shipped language.
* **Browser check** in every language at 360×800 and 1280×800, light and dark: the blue-grey
  marker at 3:1 against the real map tiles, or another theme colour.
* **Hardware checklist** ([testing.md](../testing.md#hardware-checklist), steps 31, 38 and 41),
  before 2.3.0 ([#256](https://github.com/dkuenzel/meshcore-home-gateway/issues/256)): stop
  sharing, advert nearby, see `position_cleared`; walk out of range and watch *Heard*, `ageing`,
  `last_known` and the `person`; drive out of range from rest and see the last fix reported as
  the last known position, with its time; switch GPS off and see the position end without a
  marker; 24 h at rest indoors draws one point, and the debug lines give the distances of each
  hold.

## Pros and Cons of the Options

### One module, one entry point, the existing tick

* Good, because one set of times decides every state, and every front end reads the same result.
* Good, because new sources (`pushed`) and consumers join through the entry point, not new rules.
* Bad, because the module grows with each consumer, so its tables must stay the only place a rule
  lives.

### One rule per issue

* Good, because each change stays where its issue's code is today.
* Bad, because it builds three timers, three entities and three ADRs over the same times, and
  their thresholds drift apart.

### The dashboard alone

* Good, because it needs no gateway change; it is the template rule decided for 2.2.1.
* Bad, because only Home Assistant gets it, `heard_at` moves hourly, and a template cannot clear
  a record or stop a route.

### A *Last known position* sensor

* Good, because a `person` can never follow it, and the map shows it without a custom card.
* Bad, because it is one entity more per companion.

### The tracker kept available after expiry

* Good, because it adds no entity.
* Bad, because a `person` follows it (the presence trap), and a growing accuracy widens zones
  (core `components/device_tracker/entity.py:362-390`, 2026.10.2).

### A second tracker

* Good, because the map shows it.
* Bad, because a user can add it to a `person`, and it gets zone states.

### The fresh read in one lock hold, with the push order

* Good, because it closes the removal and profile races by design and detects the advert and
  path races exactly.
* Bad, because it adds a read command and a two-command transaction to the session.

### A write-back from the last table read

* Good, because it is simple.
* Bad, because a removal in between brings the contact back with its old flags, and a newer
  advert or path in between is overwritten.

### A read after the write

* Good, because it is simple.
* Bad, because the write already erased what an advert in between brought.

### `IMPORT_CONTACT` of the logged advert

* Good, because the radio checks the signature.
* Bad, because it imports a raw packet (ADR 0020's deny list in spirit), and a radio with client
  repeat on floods it again.

### The reported fix at rest

* Good, because a position stays what the companion reported (`docs/mqtt-api.md`, contact
  document), and the 15 m accuracy keeps zones as they are.
* Bad, because a single fix at rest carries its own error.

### The mean at rest

* Good, because a mean of fixes minutes apart lowers the error.
* Bad, because a computed mean is not what the companion reported, which arguably changes what a
  position means.

### Every 20 m (today)

* Good, because nothing changes.
* Bad, because drift becomes routes, and two movement rules disagree.

## More Information

Rewritten in place before acceptance on 2026-12-04, after the review of 2.3.0a3 (#177): the
published telemetry fix as the movement rule's only reference, a held excursion settled by
silence and saved as on a trip, `advert_heard_at` for every contact and across a restart, the two
clocks, and the reasons for what stays. Accepted on 2026-12-04.

### Amendments

* Amended on 2026-12-05 (#273): no reader words `position_state` and `motion`. The dashboard
  reads Home Assistant's tracker and the *Last known position* entity, which show where a device
  is and since when, and no card maps the two codes to texts; *Contacts* words `presence`, and the
  contact card the event `position_cleared`. The guard of codes and texts
  ([design §6.12](../design.md#612-translations), `tests/test_codes_and_texts.py`) checks those two
  in every shipped language and holds the other two as worded by no reader, with that reason; a
  card that maps them later is declared there with its words.

* Amended on 2026-12-05 (#184): the precedence table on the other cards, as *What the dashboard
  shows* decides. One macro, `unheard()`, says a companion's *Heard* in the same words on every
  card that reads it: first on *Where everyone is* (*Overview* and *Map*), before the position;
  after the time on *Contacts*, in *People and devices* and in *Sensors*; in a chat page's head in
  place of "heard 10:31", with "since 10:31" in small print. One macro, `position()`, says the
  position state on *Where everyone is* and in a chat page's *About*, which said only the place
  before. *Contacts* names the position (row 7) only while it is not current, "Where: position
  from 10:31" or "Where: last known 3 h ago", before the battery. The battery needs no age and no
  word of its own: Home Assistant shows it only while the answers are current
  ([ADR 0024](0024-telemetry-values-in-home-assistant-expire.md)), so it is never stale. The
  advert fact stays on its card; on the other cards it comes with the marks of the redesign (2.4,
  #170), as *What waits for the redesign* decides. The rows keep to a phone 360 pixels wide by the
  width model of the tests; the browser check at 360 px comes with the release.

* Amended on 2026-12-05 (#278): what a restart restores, and the reference of a schedule that saw
  no fix. With telemetry on, a start restores a position from telemetry only of a contact whose
  saved schedule knows its newest answer with a position, readings only of one whose newest answer
  it knows, and neither from before the schedule last forgot the contact's answers (an exclusion,
  an inclusion, an add): the history keeps what an exclusion or a removal withdrew, and *Restart*
  under *Movement* ("the first table read restores from the history") brought it back. With
  telemetry off the start does not check the saved schedule, and brings them back, not as current
  (#292). After the clock went back while the gateway was stopped no saved answer can be dated,
  and with telemetry on every one counts as forgotten at the start: no readings or position from
  telemetry come back, where the history's newest came back before, not as current. So a schedule
  restored then leaves no position from telemetry without its report time, one of the cases where
  *Positions* above lets the fix's own time stand in; ages restored then can still leave a
  position from adverts without it. A schedule of 2.3.0a4 or earlier saved no time of a forget:
  for a contact saved right after a move, or saved by 2.3.0a4 with a fix held, a minute before its
  newest answer with a position stands in for one. 2.3.0a2 and 2.3.0a3 saved a held fix as at
  rest: their entries cannot show one. A schedule that knows no answer of the contact with a
  position (a new one, or one that forgot its answers) never saw it rest anywhere: it counts as on
  a trip from the published fix, whose next fix is published at once, also within a run after a
  day as no candidate. The reading "In memory none (a restart): the companion rests at the one
  restored from the history, in the class saved" under *As built* holds only for a schedule with
  such an answer. The schedule is written at once when it forgets a contact's answers, at the
  contact's first answer and its first with a position after that, when a fix is held for its
  probe and when a request of that probe goes unanswered, so that a crash brings back neither
  answers forgotten nor the companion as answering beside a fix that silence settled (R2, R4), and
  loses no first answer.
* Amended on 2026-12-05 (#253): the order of a push and the clear's `OK` is tested on the
  firmware, not only inferred from its code. Step 4 of *How* inferred that the radio writes
  pushes and answers to one link in the order it handles them, so that a push for the contact
  between the read's `CONTACT` and the write's `OK` is a change made between the read and the
  write. `tests/firmware/test_clear_and_push_order.py` shows it on `companion-v1.18.0`, the
  release that `tests/firmware/sources.toml` pins, with the gateway's session and the radio idle:
  with the default receive delay 0, B's advert, or B's path packet, that reaches the radio with
  the write waits for the same pass of its loop, which takes the packet first
  (`MyMesh.cpp:2415-2421`). Its `ADVERT` or `PATH_UPDATED` comes before the `OK`, and the write
  has put back the advert time or the older path the read found; the session reports the push
  and, for the path, sends `RESET_PATH`. A packet after the `OK` pushes after it, and what it
  brought stands. With a receive delay above 0 the radio still takes a direct packet, and a flood
  whose computed delay is under 50 ms, first in that pass; only a flood with a delay of 50 ms or
  more waits for a later pass (`MyMesh.cpp:273-276`, `Dispatcher.cpp:241-257`). With a delay base
  of 10 the test shows that B's zero-hop advert, a direct packet, and the path packet on a clear
  signal, whose delay is below 0, push before the `OK`, and that the path packet on a weak
  signal, queued for about 550 ms, pushes after it and its path stands. While the radio sends a
  packet of its own a pass serves the command without taking a packet, and the packet's change
  and its push come after the `OK` as well. Either way the order of the frames says when the
  record changed. In the service (`tests/firmware/test_advert_check.py`) the advert of the race
  counts as carrying a position until B's next advert is checked, with one `position_cleared`
  and no `position_in_advert`. `tests/test_contact_manager.py` shows that the contact manager
  tells the observer that the advert was not checked after a clear with an `ADVERT` push, alone or
  with a `PATH_UPDATED`, and not after one without a push or with a `PATH_UPDATED` only (#295).
  Not shown: `CONTACT_DELETED`, which needs a full table and is written at once in the pass of the
  advert that overwrites the contact (`MyMesh.cpp:342-349`, #294), and a radio over TCP, whose
  interface sends pushes and answers from one queue in that order and drops a frame while the
  queue is full (#296); for that the *Neutral* consequence above stands. Step 4's undo of
  `CONTACT_DELETED` falls short when the table is full and overwrite-oldest is on: the write then
  adds the contact again in the place of the oldest other non-favourite, which the radio deletes
  and reports with a `CONTACT_DELETED` for that one (`MyMesh.cpp:1338-1342`,
  `BaseChatMesh.cpp:88-101`), and `REMOVE_CONTACT` frees the place without bringing that contact
  back. It takes a new node's advert within the few milliseconds of a clear while the cleared
  contact is the oldest non-favourite. The maintainer decided on 2026-12-06 to keep the clear so
  (#293): with overwrite-oldest on, the radio pushes out its oldest non-favourite at every new
  node, so that contact was next in line anyway. The facts are in
  [platform-notes.md](../platform-notes.md#meshcore-companion-firmware).

### Amended records

Each carries a dated amendment line of 2026-11-15 that names this record as a proposal for
2.3.0a2:

* [ADR 0018](0018-telemetry-pulled-from-the-households-companions.md): the interval counts from
  the last report; one movement rule (50 m, confirmed by a probe) decides both the class and what
  is published.
* [ADR 0020](0020-managed-radio-profile-for-the-observer.md): a new enforced row, "contacts keep
  no position their newest checked advert lacks", written outside connect by the contact
  manager's worker under the same firmware gate.
* [ADR 0024](0024-telemetry-values-in-home-assistant-expire.md): its bound is also the end of
  `heard` for an asked companion; a companion's advert position expires 1 h after its report;
  `position_state` says whether an expired position is still last known, up to the horizon, and
  the *Last known position* sensor shows it then; the document keeps it, as before.
* [ADR 0025](0025-positions-in-adverts-checked-from-the-packet-log.md): advert positions expire by
  time; the clear makes the fallback exact; a record that turned to none is no evidence when an
  adjacent log exists (G0).

### Decisions

Decided by the maintainer on 2026-11-15, as recommended in the analyses on #168, #177 and #184
and in the 2.3 plan, whose decisions
[design §13.1](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/design.md#131-release-23-the-foundations-and-updates-that-ask) numbers:

| Decision | Outcome |
| --- | --- |
| The gateway clears old advert positions itself (#184) | yes, under the managed profile only, race-free as above; no extra setting |
| Withdrawal ends a position at once (#184) | yes, without a last known marker |
| The horizon (#184) | 7 days, `last_known_days` 0–30; every Home Assistant user sees last known positions; an existing installation once its administrator takes the new default (ADR 0036's consent rules, decision 5 of the 2.3 plan) |
| Advert positions expire (#184) | after 1 h |
| Infrastructure positions (#184) | `fixed` |
| The rare advert race (#184) | errs to warn until the next checked advert |
| The quieter *Overview* warning (#168) | a companion not heard for a day leaves it (2.2.1), now decided by the gateway |
| Presence thresholds (#168) | fixed, from ADR 0024 and the telemetry day |
| New entities (#168, #177, #184) | *Heard* and *Last known position*, enabled, for every companion; motion as a key only |
| The motion model (#177) | 50 m; a move confirmed before it is published; the reported fix at rest; excursions dropped; the lanes kept; a *now* and a *trips* map in 2.4 |
| The release shape (decision 1 of the 2.3 plan) | 2.3.0a2, after 2.3.0a1's text module and before *Enrolling* (2.3.0a4), which reads `presence` |

Refinements of this record, for the review of this pull request:

* **`presence_since` is not published.** #168's proposal listed it as new data. `heard_at`
  catches up to the last report when a companion turns quiet, so the time beside a silence is
  exact without it, and Home Assistant records when *Heard* changed. One time fewer to keep in
  step with the others.
* **`recent` is new.** It carries 2.2.1's 24 hours as an output of the module, so the advert
  fact of a row and the *Overview* problem read one fact. It keeps the decided rule: the advert
  warning ends after a day, not when an asked companion turns `quiet` after an hour. The
  gateway's attributes are `recent` and `recent_total`, not `heard`, which already names a
  presence value.
* **The coordinates stay in the document.** #184's proposal named only additive interfaces. A
  withdrawn position, and one past the horizon, therefore ends in `position_state` and in the
  entities, and the coordinate keys keep 2.2's rule.
* **`position_reported_at` is defined by `position_received_at` and `advert_heard_at`**, so the
  telemetry time has one meaning in two keys.
* **A start without saved ages** takes the last report from what 2.2 kept, so the update into
  2.3 does not show every companion as `never`.
* **The horizon's default asks existing installations** (*Positions*), by the consent rules the
  maintainer decided for a default that widens.
* **The published telemetry fix is the movement rule's only reference** (R1), and an answer
  changes it only when the rule publishes it (R2): the review of 2.3.0a3 found a held fix
  published and stored while the position came from an advert, where the scheduler's reference
  and the published fix had parted (#177). Keeping the rule's verdict and the published fix in
  one place closes that class, not only the case found.
* **Silence settles a held excursion** (R4): a last known position is the newest place the
  companion reported, with its time, as decided for #184, not where it rested before it left.
  Keeping the drop and only stopping the report time on a hold was considered: true, but it loses
  the departure and parts `position_reported_at` from `position_received_at`. Keeping a settled
  fix off the tracker until a probe confirms it was considered too: it needs a second rule of
  currency for that one fix, kept across a restart, for a departure followed by the GPS switched
  off within the hour; the settled fix ages as the last fix of a trip instead.
* **`advert_heard_at` for every contact, across a restart**: an advert position heard minutes
  before a restart stays current after it, and the advert card can say how old each advert is.
  The key is new in 2.3, so its meaning is fixed before 2.3.0. The record's `last_advert` was
  considered instead: it is on the contact's clock, which an unsynced companion gets wrong.

### As built

The record is built in steps within 2.3.0a2. Each step adds here what it built and where it
differs from the text above. Each reading below is the simplest that keeps the decided guarantee.

**Presence (#168).** `core/companion.py` keeps the records; the observer feeds them and owns the
listening clock (the session's connect to its end, monotonic), and the state file keeps the
ages in its section `companions`, written every 5 minutes and at the stop, with a `saved_at`
that counts as a stop like the others'. Built as decided, with these readings of the text:

* **A contact added while the gateway runs** takes its last report from what the gateway kept,
  as one added while it was stopped: the time it was heard as a node, its record's advert.
  `never` is for a contact with none of these, so that *Heard* and *Last heard* agree for a
  contact added just after its advert was heard.
* **An advert during the stop** of a contact with saved ages is a report with a silence of zero
  at the first table read: the stop is no silence, so the time from the advert to the start is
  none either.
* **The silence of a seeded contact** counts to the stop, and on from there with the time the
  radio was live in this run, for a contact added late in a run; a report from this run counts
  from itself.
* **Asked** is the poller's: its status is `on`, and the contact is one of its candidates, which
  leaves out the excluded, look-alikes and types not asked. W uses the interval the poller would
  use now (`Scheduler.interval_s`).
* **The rows of the dashboard** (*What the dashboard shows*) are a later step; this one publishes
  `presence` and `recent` for them, and *Heard*.

**The dashboard reads presence (#168).** The status line and the card of a position broadcast to
everyone take the gateway's `recent` (the attributes of *Companion position in adverts*) instead
of 2.2.1's rule on *Last heard* and the gateway's start; both attributes are `null` for an index
of an older gateway, and then every companion counts (ADR 0025 errs to warn). *Contacts* says,
after a contact's time, how long it was not heard while it is `quiet` or `long_quiet`, and *not
yet* for `never`. The other rows of the precedence table (battery, position state, the map's
lists) follow with the positions (#184), whose `position_state` they read.

**Positions, first step (#184).** `core/companion.py` gives `position_state` from the fix's
source, its report time, the telemetry state, the poller's interval and the horizon; the observer
recomputes it at each publish and its tick, and before the first table read for the documents of
the last run. Built as decided, with these readings of the text:

* **Ageing needs the poller's interval**: while the poller asks nobody (telemetry paused), a
  telemetry position that ADR 0024 still counts as current stays `current`; the scheduler ends it
  at the bound of its answers.
* **`advert_heard_at` across a restart** is its age, `advert_age_s`, in the state file's section
  `companions`, beside the contact's ages. The first table read takes it, unless the contact
  heard a newer advert in this run; none comes back while the clock is behind the save, and the
  fix's own time stands in, as decided for a missing time. A saved age that is not valid is left
  out alone.
* **The tracker keeps needing a position**: available while `position_state` is `current`,
  `ageing` or `fixed`, and the document has coordinates.
* **Later steps**: the automatic clear and G0, the tracker of every companion from the start
  (#169), the rows of the dashboard and its map, and motion (#177).

**The advert check on radios that clear (G0, #184).** `core/adverts.py` lets the adjacent log
decide when the record turned to none, as decided. The patched companion is
`companion-clears`: the pinned sources with `tests/firmware/patches/clears.patch`, three lines in
`BaseChatMesh.cpp`, built beside the stock one by `tests/firmware/Makefile`; `sources.toml` names
it, and gets no table of its own, since the fetch reads each of its tables as a repository. The
tests whose outcome depends on the variant run on both companions, not the whole suite twice, as
#180 plans for its builds: the firmware's facts of adverts (the variant clears, the release
keeps), and the advert check's stop and restart, where the variant shows no older position in
the record and the check is the same.

**The automatic clear (#184).** The session reads and writes in one hold of its command lock
(`clear_position`), the contact manager's worker takes the clears, and the observer marks them.
Built as decided, with these readings of the text:

* **The marks follow each table read**: the observer names every companion whose record keeps a
  position its newest checked advert lacks, with the record's advert time; the first read of a
  session is the sweep. A mark waits 10 s before its first attempt, since the advert's push came
  moments before, and the write would be withdrawn.
* **The budget's half** is read as what a clear leaves: it takes a token only while half of the
  burst stays for the requests after it, so a sweep clears five contacts from a full burst and
  then one a minute.
* **One attempt per contact and advert in a session**: a reconnect tries again; one withdrawn
  by a push gets one more after 10 s.
* **The advert of the race**: the contact's check counts as carrying until its next advert is
  checked, without a `position_in_advert` event, as the record holds the older advert again.
* **`probe --list profile`** prints `old_advert_position` lines (key, `clear` or `kept`, name)
  from the radio's table and the checks the state file keeps; the installer does not show
  them yet.
* **The firmware tests** show command 30, the record written back without its position, its
  last-modified time and a reboot, and the clear in the service at step 41; the order of a push
  and the write's `OK` stays inferred from the code, and the session's tests show what the
  gateway does for each order; the firmware test of the order is
  [#253](https://github.com/dkuenzel/meshcore-home-gateway/issues/253).

**The tracker from the start (#184, #169 step 1).** Every companion's device, and that of a
contact of a type the gateway asks, announces its tracker with the device; it is unavailable
until the document has a position the tracker may show. A repeater's and a room server's comes
with its first position, as before.

**The positions on the dashboard (#184).** *Where everyone is*, on *Overview* and *Map*, and the
map's help read the positions, as decided, with these readings of the text:

* **The state comes from the entities**: the tracker and the contact's *Last known position* on
  the same device. The tracker available and the sensor without a time is `current` or `fixed`,
  with a time `ageing`; the tracker unavailable and the sensor with coordinates is `last_known`,
  without them `null`. A contact without the sensor (a repeater, a gateway before 2.3) keeps the
  words of 2.2.
* **Grey is small print**: the markdown card has no colour of its own; the times of `ageing` and
  `last_known` stand in `<small>`, as the other muted facts of the dashboard.
* **The rows carry words, not the clock icon**: the clock is the map's marker; a row says "last
  known 3 h ago" in the words of *Contacts* ("not heard for 3 h"), minutes, hours or days.
* **The zone of a last known position** is the smallest zone, not passive, whose radius holds it,
  measured with 111195 m to a degree, near enough over a zone; *Home* reads "at home".
* **N days** in the map's help is the horizon from the configuration sensor: `last_known_days`,
  while the history is on at most `positions_days`; "a day" for 1; the sentence of 2.2 at 0 and
  for a gateway before 2.3.
* **The advert card** never said "remove its contact and add it again" (no version of the
  template has it); that way out stands in
  [companions.md](../companions.md#positions-in-adverts), which now keeps it for a gateway that
  only observes and for a companion that cannot advert near the radio.
* **Not yet**: the precedence table on the other cards (the battery, a position state beside
  the presence) and the browser check at 360 px, which comes with the release.

**One movement rule (#177).** `core/companion.py` holds the rule (`moved()`, `pace_s()`). The
scheduler keeps each contact's `Movement` and says with each answer what its fix does: `keep`,
`hold`, `drop`, `confirm` or `publish`. The observer holds an excursion's fix in memory and
publishes and stores it only on `confirm`, right before the probe's, or when silence settles it,
at the publish that finds the position `last_known`. `[telemetry] rest_radius_m` is R. Built as
decided, with these readings of the text:

* **Beyond R** is farther than R; a fix exactly R away is within it.
* **A trip ends** with two answers in a row within R of the fix before. While settling, a fix
  beyond R of the rest fix is an excursion again, probed as at rest, so a stop at a crossing
  costs at most one probe and loses no point.
* **A probe without a fix** decides nothing: the excursion stays held until an answer with one.
* **The reference** is the telemetry fix the observer publishes (`Observer.telemetry_fix`),
  passed with every answer (`Scheduler.answered(..., rest=)`). In memory none (a restart): the
  companion rests at the one restored from the history, in the class saved. None published (an
  advert took its place, or there was none): the next fix is published, the class kept. Another
  fix (silence settled an excursion): on a trip from it.
* **The class kept** in the state file is the trip's (`still`); the settling starts again at
  rest after a restart. A contact with a held fix is saved as on a trip (`still` 0): the held fix
  is lost with the restart, and silence may have settled it, so the next fix is published
  whichever reference the history restored. Resting there would hold a companion's arrival home
  and show the settled far fix as current until the probe.
* **Due from the answer**: from when it came, as its age counts. A sign of life still brings the
  next request to an interval after the last request.
* **`motion` and `motion_since`** come from the scheduler, which keeps the value published and
  when it last changed (the time of the answer that changed it), and saves both in the state
  file. A probe counts as resting; the settling counts as moving while its interval is below the
  resting one. The document shows them while its position is from telemetry; a restated
  document of an earlier version, and an exclusion, give `null`. The tracker carries them as
  attributes, `null` for a document of an earlier version.

### Open decisions

Two decisions of the release plan for 2.3 are still open
([design §13.1](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/design.md#131-release-23-the-foundations-and-updates-that-ask)). This record
depends on neither.

* **Household overrides** (decision 2 of the 2.3 plan) is recorded in
  [ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md), which owns the
  settings. Until it is decided, `rest_radius_m` and `last_known_days` are file settings that the
  administrator sets.
* **The upstream firmware route** (#177, #189; decision 10 of the 2.3 plan). Recommended: three
  small contributions in order: U1 the advert clear, U3 push subscriptions after an issue, U4 a motion
  wake later. G0 lands in 2.3 whatever is decided: it is right on stock firmware, and it is needed
  before the gateway's radio runs any firmware with U1. The source `pushed` and a subscription
  manager wait for a protocol shape upstream agrees to. Polling stays the default. A fourth item
  joins the list: GPS in telemetry only after a fix in this boot, or with the fix's age (O3).

### Revisit when

* the hardware checklist or a week of use shows W, L, the hour or the 7 days wrong in a busy
  mesh;
* MeshCore releases U1: the clear then never fires on that firmware, and stays for older radios
  until the firmware floor passes it;
* MeshCore offers pushed telemetry for companions (ADR 0018's own revisit clause);
* the firmware gains a command that writes only the position, or reports an advert's content;
* noise measurements show 50 m too small or too large (the debug lines of each hold give the
  distances), or the telemetry carries a fix age or an accuracy;
* MeshCore reports GPS in telemetry only after a fix in this boot, or with the fix's age (O3,
  proposed upstream on #189): a restarted companion's saved position then no longer reaches the
  gateway as a fix;
* Home Assistant changes how a `person`, the map's entity options or availability work;
* 3.0 is planned ([#252](https://github.com/dkuenzel/meshcore-home-gateway/issues/252)): whether the
  coordinates of a withdrawn position, and of one past the horizon, become `null` in the
  document.

### Sources

The gateway at `b02a3d8` (2.2.0): `core/mesh.py`, `core/telemetry.py`, `core/adverts.py`,
`views.py`, `observer.py`, `bridge.py`, `contact_manager.py`, `radio/session.py`,
`protocol/codec.py`, `mqtt/contact_devices.py`, `mqtt/homie.py`, `dashboard.yaml`;
`docs/companions.md`, `docs/mqtt-api.md`, `docs/development.md` (compatibility),
`docs/platform-notes.md`. MeshCore `companion-v1.18.0` (`81dbae5`):
`examples/companion_radio/MyMesh.cpp`, `src/helpers/BaseChatMesh.cpp`. Home Assistant core
2026.10.2 and 2026.11.0, frontends 20260930.4 and 20261028.4. The analyses and the maintainer's
decisions on #168, #177, #184 and #189 (2026-11-15), which cite the practice of OwnTracks,
Traccar, Meshtastic, Zigbee2MQTT and ZHA.

Related: [ADR 0014](0014-the-gateway-as-the-households-mesh-observer.md),
[ADR 0017](0017-contacts-on-the-radio-each-with-its-own-device.md),
[ADR 0029](0029-what-a-contact-is-trusted-with.md),
[ADR 0031](0031-household-chat-problems-and-settings-on-the-generated-dashboard.md).
