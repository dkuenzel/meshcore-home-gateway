# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). The MQTT API, the configuration
format, the command line and Home Assistant discovery are public interfaces
([compatibility](docs/development.md#compatibility)).

## [Unreleased]

## [2.3.0] - 2026-12-07

Home Assistant shows where each companion of the household is and how fresh that is: whether it is
heard, whether its position is current, ageing or the last known one, and whether it moves. A move
counts only once the next answer confirms it, and every card of the dashboard reads the same state
(#168, #177, #184). *Enrolling* brings a new phone companion into this home's mesh: for 30 minutes
and up to 2 hours the radio advertises to the radios nearby, *Add heard node* offers the nodes
heard meanwhile first, and the mode ends by itself (#268). *Remove and delete* forgets what the
gateway kept of a contact (#166). *Gateway update* says when a new version is out, with the daily
check on, and the *Gateway* page shows what the gateway finds wrong (#185). The dashboard's tables
and the chat page fit a phone (#149, #195, #204), and names and texts that other nodes send are
bounded where they reach Home Assistant, and cleaned by default (#179, #254).

It ships the program of 2.3.0rc1, which the maintainer checked before this release on Home
Assistant 2026.12.0 with Mosquitto 2.1.2: the update, Home Assistant in everyday use, the dashboard
at 360 px in English and German, and the companion state model on the hardware (#256). CI, with the
Home Assistant contract tests on 2026.10.2 and 2026.11.0, and the tests against the real firmware,
checked it.

For the administrator ([deployment.md](docs/deployment.md#update-reconfigure-remove)): update with
the installer's `--update`, from 2.0 on straight to this version; from 1.x, update to 2.2.1 first.
The update now asks about each setting this version changed in a way that gives a right, publishes
more or deletes stored data, and about each of its recommendations, and keeps the configuration
before as `config.toml.<old version>` (#186,
[ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)). Two of
them widen what the gateway shares: `[telemetry] last_known_days` shows every user of Home
Assistant where a device no longer heard was last, and `[updates] check` lets GitHub see the
container's public address once a day; an update without a person keeps both off. After the update,
make the dashboard again and give Home Assistant's broker user the lines that the installer's notes
name. From a pre-release of 2.3, the review asks again about the two settings that widen, with the
value in effect preselected; from 2.3.0a1 and 2.3.0a2, *Gateway update* cannot show this release.
An answers file with this version's `review.KEY=WORD@X.Y.Z` lines is refused by 2.3.0a4 and
earlier. From 2.3.0rc1 nothing changes.

Known limits: of a refusal and an accepted command within one second, the dashboard's *Latest of
each kind* can show the refusal again after a restart of Home Assistant or its reconnect to the
broker (#160). A chat's target or a command sender cannot be removed from Home Assistant (#167).
The advert reaches only the radios in direct range ([ADR
0033](docs/decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)). During
*Enrolling*, a repeater that hears the gateway but not the new device can drown the device's first
answer, which then shows `no_answer` until the device sends its advert again (#288). With telemetry
off, a restart after an exclusion and an inclusion of a contact brings back its old readings and
position, with their old time (#292). The installer's checklists of target contacts and command
senders show about six letters of each name in an 80x24 terminal (#191).

The sections of 2.3.0rc1 to 2.3.0a1 below list every change since 2.2.1.

## [2.3.0rc1] - 2026-12-06

The first release candidate of 2.3.0: the program of 2.3.0a4 and, since then, the versioned
answer of the settings review (#281,
[ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md#amendments)),
the restore at a start that brings back no value an exclusion or a removal withdrew and never a
held fix as current (#278,
[ADR 0035](docs/decisions/0035-the-companion-state-model.md#amendments)), and two fixes of Homie
that the end-to-end scan of text from the mesh found (#254,
[ADR 0034](docs/decisions/0034-untrusted-text-from-the-mesh.md#amendments)). The release check
of 2.3.0 runs with it; it has had none yet.

For the administrator: update with the installer's `--update`; the dashboard and the
configuration stay as in 2.3.0a4. `config review` now prints its answer lines with the version
of their question, `review.KEY=WORD@X.Y.Z`; an answers file that holds such a line is refused by
the programs of 2.3.0a4 and earlier, so a roll back to one of them needs the line without the
version ([deployment.md](docs/deployment.md#unattended-installation)). At the first start after
the update, a contact that 2.3.0a4 saved with a fix held, or right after a move, may show no
position from telemetry until its next answer, which is published at once.

### Added

- `meshcore-home-gateway config review` prints each item's answer lines with the version of its
  question, the recommendation's or the changed default's: `review.KEY=WORD@X.Y.Z`, for the
  answer it preselects and for the others. An answers file, `--apply` and `--plan` take it, and
  such a line answers the question of that version only. A later question about its key is
  decided as if the line were absent: a later release's recommendation that grants, widens or
  deletes stays open for a person, unless `review=keep` keeps it as it keeps every item without a
  line. The log of an unattended update names the line and why it does not answer; that log also
  suggests the line with its version. A line without a version keeps its meaning and answers
  every question of its key, so write the line in an answers file as the report prints it. A
  version that is no X.Y.Z is refused as a malformed line is, by the installer before it does
  anything. The programs of 2.3.0a4 and earlier refuse a line with a version. `--json` gives each
  item's version as `since`
  ([ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md#amendments),
  amended, #281).

### Fixed

- Readings and a position from telemetry that an exclusion or a removal withdrew came back at
  the gateway's next start (#278). The history keeps them, and the start restored them, though
  the contact was included or added again and had not answered since, or had answered without
  them. They came back as the contact's values since 1.1.0a2, and the position as its last known
  position since 2.3.0a2. With telemetry on, a start now restores readings only for a contact
  whose saved schedule knows its newest answer, and a position from telemetry only for one whose
  schedule knows its newest answer with a position; neither from before the schedule last forgot
  the contact's answers. Fewer values, never more: a start that cannot use the saved schedule, or
  whose schedule dropped the contact after a day as no candidate, restores none of them. Neither
  does a start after the clock went back while the gateway was stopped, which cannot date any
  answer; before, such a start brought back the history's newest readings and position from
  telemetry, not as current. The schedule is written at once when it forgets the answers (an
  exclusion, an inclusion, an add, also while telemetry is off), and at the contact's first
  answer and its first answer with a position after that, so that a crash brings back no
  withdrawn values and keeps the new ones. A contact the radio's table adds again starts without
  its earlier readings and position from telemetry at any table read: also at the first one after
  a start, or at a later one after a start that found it gone. With telemetry off, a start does
  not check the saved schedule yet, and still brings back values an exclusion or a removal
  withdrew, not as current (#292).
- A far fix could show as current while the companion's answer at home was held (#278,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md#amendments) R2, R4). The movement
  rule rested at the published fix also where the contact's schedule knew no answer of it with a
  position: after an exclusion and a restart, which brought the withdrawn fix back, after a start
  that could not use the saved schedule, or after a day as no candidate (a contact with the same
  key prefix came and went). Since 2.3.0a2 with a far fix of a trip, since 2.3.0a4 also with one
  that silence had settled. Such a schedule now counts the companion as on a trip from the
  published fix, so its next fix is published at once. The schedule is also written at once when
  a fix is held for its probe and when a request of that probe goes unanswered, so that a crash
  cannot restore the companion as answering beside a far fix that silence settled meanwhile. A
  schedule saved by 2.3.0a4 or earlier cannot show whether such a far fix came back. For a
  contact saved right after a move, or saved by 2.3.0a4 with a fix held, the first start of this
  version with telemetry on restores no position from telemetry from more than a minute before
  its newest answer with a position, and its next fix is published. 2.3.0a2 and 2.3.0a3 saved a
  held fix as at rest, so their schedules cannot show one: a far fix that one of them brought
  back and held an answer against can still show as current after the update, until a probe
  confirms the next answer at home.

- Homie: with `[messages] clean_received = false`, a contact whose name starts with U+FEFF gave
  its node a `$name` that starts with it, which a reader takes for a byte order mark: Homie 5.0.0
  forbids one, and 4.0.0, which the gateway announces, asks for UTF-8. `$name` now goes without
  it; one further on stays a character of the name (#254).
- Homie: the echo on `<key>/send` of a text taken on `send/set` was the payload as it came,
  control and direction characters too. Homie 4.0.0 asks for "the assigned and processed
  payload": the echo is now the text composed and canonical, as every send takes it whatever
  `clean_received` says, before `ascii_only` and the cut to the radio's limit. A payload that is
  not UTF-8, which the gateway refuses, has none (#254).

## [2.3.0a4] - 2026-12-05

The fourth pre-release of 2.3: *Enrolling* (#268,
[ADR 0038](docs/decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)), a household
mode that ends by itself for bringing a new phone companion into this home's mesh. While the
switch *Enrolling* is on, for 30 minutes and up to 2 hours, the radio advertises zero hop and
without a position every 10 minutes, *Add heard node* offers the nodes heard meanwhile first, and
a device added meanwhile is asked for telemetry at once. Also the finding `update_check_failing`
and *Gateway update*'s line on security fixes (#185), the installer's notes after every update
and the settings review without *Export first*
([ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)),
a companion's presence first and its position's state on every card of the dashboard (#184,
[ADR 0035](docs/decisions/0035-the-companion-state-model.md)), and the fixes of a review of 2.2.1
to 2.3.0a3: the update check, the release workflow, forgetting a contact, the bounds of received
text, the installer and its review. It had no release check: CI, with the Home Assistant contract
tests on 2026.10.2 and 2026.11.0, and the tests against the real firmware, checked it.

For the administrator: update with the installer's `--update`. After a pre-release of 2.3 its
review asks again about the two defaults of 2.3.0 that widen, `[telemetry] last_known_days` and
`[updates] check`, with the value in effect preselected; an update without a person keeps what
the pre-release had. Make the dashboard again after the update. A roll back to a pre-release
before 2.3.0a4 clears the retained topic `enrolling` first
([deployment.md](docs/deployment.md#update-reconfigure-remove)).

### Added

- The finding `update_check_failing` (a warning, fixed in the container's system): a daily update
  check that kept failing, or never ran, went unnoticed, since *Gateway update* showed no update,
  as when there is none. The finding says when no check succeeded within 72 hours of the gateway
  running, counted from its start or the last success, with the last check's error, or `not_run`;
  the dashboard and `doctor` show it. `checked.json` records `succeeded_at`, and the `update`
  document's `checked_at` is now when a check last succeeded, no longer when one last ran (#185,
  [ADR 0039](docs/decisions/0039-the-daily-update-check-and-the-update-entity.md#amendments),
  amended).
- *Gateway update*'s summary opens with *It fixes a security problem.* when a version after the
  installed one fixed one: `release.json` carries `security_since`, the versions whose changelog
  section links one of this repository's GitHub security advisories, as
  [SECURITY.md](SECURITY.md#our-own-findings) now has the release that ships a fix do (#185).
- The versions on the dashboard's *Settings* name the *Newer version* while the gateway's daily
  check found one (its *Gateway update* is on), in one line after the gateway's own; the fold tells
  the administrator that Home Assistant lists it under *Settings → System → Updates* with what it
  brings, a page only for the administrator. Make the dashboard again after the update (#185,
  [ADR 0040](docs/decisions/0040-findings-as-codes-where-the-household-is.md#amendments), amended).
- *Enrolling* on MQTT and the command line: a request on `advert/send` with the key `enrolling`
  (`on`, `extend` or `off`, with an `id`) opens a window of 30 minutes, extends it by 30 minutes up
  to 2 hours after its start, or closes it. The window ends by itself, also across a restart, and is
  written to the state file at once. While it is open the radio advertises its name and key zero
  hop, without a position: when it opens, then every 10 minutes since its last advert, a press of
  *Send advert nearby* included, at most 12 times in any 24 hours. The retained document `enrolling`
  says whether a window is open, until when, when the next advert may go and, if it waits, why
  (`advert_waiting`); a copy of a request by its `id` within 10 minutes changes nothing, and more
  than one request a second beyond a burst of 30 is refused as `rate_limited`.
  `meshcore-home-gateway enrolling [on | extend | off]` sends such a request through the broker and
  prints the document that answers it, without an action the one retained; it exits 1 when the
  request was refused, the gateway is offline or no document came within `--wait` (30 s by default).
  After the radio's name changed, where the managed profile writes to the radio (`[radio.profile]
  manage = "observe"` stops it), the gateway sends one such advert at the next status tick, counted
  in the 12, so that companions in range that have this home as a contact take the new name (an
  `advert` event with the source `new_name`). After a factory reset or a replaced radio, which give
  it a new key, it sends none: the finding `radio_key_changed` (a warning, fixed in the MeshCore
  app) names the new key's first 12 digits, on the dashboard and in `doctor`, until a window opens,
  at most 7 days ([after a new name](docs/mqtt-api.md#after-a-new-name-after-a-new-key)). A contact
  the household adds while a window is open is listed in the document (`added`, with its name,
  type, presence, telemetry state, when it was last heard and when the radio last asked it) and
  included in telemetry at once, a `contact` event `included` with the request `enrolling` after
  the add's own (`refused` with `too_many` while `ask = "household"` keeps 1024 inclusions, as for
  `on`); a key the household excluded stays excluded. While the window lasts, each advert of such
  a device that has not answered yet asks it again, by flood also within its own flood gap, within
  the gateway's 4 floods an hour, so that *Advert* on the device is the retry after its owner
  allowed telemetry
  ([the devices added during a window](docs/mqtt-api.md#the-devices-added-during-a-window)). To
  roll back to a version before 2.3.0a4, clear it with
  `mosquitto_pub -r -n -t meshcore/<node>/enrolling`; such a version takes any Enrolling request,
  `off` too, as an advert request
  ([mqtt-api.md](docs/mqtt-api.md#enrolling-advertsend-with-enrolling-and-enrolling),
  [ADR 0038](docs/decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)).
- *Enrolling* in Home Assistant: the gateway's device has the switch *Enrolling*, on while a
  window is open, with the `enrolling` document's other keys as its attributes, and the button
  *Enrolling: 30 minutes more*, available while the window can still grow. Both publish on
  `advert/send` at QoS 0, so Home Assistant needs no new line in the broker's ACL. As *Send advert
  nearby*, every user may use them, and `[homeassistant] radio_controls = false`, or `controls =
  false`, makes them unavailable. While a window is open, *Add heard node* offers the nodes heard
  since it opened first, newest first. Home Assistant exposes the switch to Assist by default, and
  its recorder stores the attributes, the names of the devices added among them, with every
  change of the window; the guide gives the exclusion
  ([Enrolling](docs/home-assistant.md#enrolling), [privacy](docs/home-assistant.md#privacy)).
  The dashboard's *Contacts* has the part *Enrolling a new device* under *Add or remove*: the
  switch and *30 minutes more*, until when it is on, and the steps with their state: this home's
  adverts (the last, the next, or why it waits, in words, and how many of the cap went in 24
  hours) and, on the new device, adding this home, comparing the first digits of its key, allowing
  it telemetry and pressing *Advert*; while it is on, the nodes heard since it was switched on
  that *Add at once* offers, marked as there, each with whether its adverts carry its position,
  and how to add one; and each device added, whether it was heard since its add and what asking
  for its position and battery found, "asked, no answer yet" with what to check on the device. A
  radio that adds contacts by itself, and `radio_controls` or `controls` off, show as a line
  instead; a new radio key shows as a warning above it. *Settings* says that *Advert button in
  Home Assistant* covers Enrolling too. Make the dashboard again after the update
  ([Dashboard](docs/home-assistant.md#dashboard)).
- The release plan refuses a setting whose default differs from the last release's while the
  settings registry has no newer `Default` for it, so that the update review asks existing
  installations about every changed default; the interface snapshot records the version of each
  setting's newest `Default` (`since`)
  ([ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md#amendments),
  amended, #255).

### Changed

- *Gateway update* is a diagnostic entity, Home Assistant's own category for an update without
  *Install*, which Home Assistant lists only under *Settings → System → Updates*. With
  `[updates] check = false` the gateway no longer announces it and clears its retained `update`
  document; it showed the installed version as the latest, which no check confirmed (#185).
- The update check named the program's version in its `User-Agent`, though ADR 0039 says it sends
  nothing about the installation; it now sends `meshcore-home-gateway` alone. GitHub sees the
  container's address, the time and, from what the check asks for, whether a pre-release is
  installed (#185).
- *Gateway update*'s summary judges the radio's firmware by its code, as the gateway's own gate
  does, and says what it means: *It is not tested with the radio's firmware: it takes no contact
  requests.* It says so only where the firmware decides it: with `[contacts] manage` on and
  `[radio.profile] manage` not `always`. `release.json` carries `firmware_codes` in place of
  `firmware_tested`, whose version tags called a radio with a tested code and another patch
  version untested (#185).

- `advert_heard_at` in the contact document, the gateway's time of the newest advert it heard
  from the contact, is published for every contact type and whatever the position's source, not
  only for a position from adverts, and is kept across a restart, saved as its age with the
  companions' ages ([ADR 0035](docs/decisions/0035-the-companion-state-model.md)). An advert
  position heard shortly before a restart stays current after it, rather than turning last known
  by the older time of the advert in the radio's record.
- The dashboard's card of a position broadcast to everyone shows beside each device when the
  gateway heard its newest advert ("advert" and the time), from the attribute `advert_heard_at`
  of the device's *Position in adverts*; with a gateway that does not publish it, the device's
  Last heard, as before. Make the dashboard again to get it.
- The dashboard says how long the gateway has not heard a contact in the same words on every
  card that reads its *Heard*: "not heard for 3 h" or "not heard yet", first on *Where everyone
  is* (*Overview* and *Map*), before where it was; after *Last heard* on *Sensors*, as on *People
  and devices*; and in the head of its chat page in place of "heard 10:31", with since when in
  small print. The chat page's *About* says where the person is as *Where everyone is* does:
  since when, the time of an ageing position, or how long ago a last known one was reported, with
  its zone. *Contacts* names a position that is not current after *Last heard*: *Where: position
  from 10:31* or *Where: last known 3 h ago*. Make the dashboard again to get it (#184,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md), amended).
- The installer's plan for the radio's settings comes from the program: `probe --list profile`
  ends with its texts as `plan` lines, `log` ones in English and `box` ones in the command
  line's language, which the installer logs and shows as they are. The installer's own copy of
  them is gone, about 4.4 KB of the 96 KiB it may have; with a program before these texts
  (2.3.0a3 and older), reached through `--release` or `--reconfigure`, it logs the plan's lines
  as that program prints them and shows no box
  ([ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)).
- Every update by the installer ends with what to do after it, also when the settings review asked
  nothing: the new version's `config review --notes --from-version FROM` prints the notes as
  tab-separated `log` lines in English and `box` lines in the command line's language, which the
  installer logs after the self-test and, in a terminal with whiptail, shows in the update's last
  box below the version and the self-test's result, the dashboard's note always and broker lines
  that do not fit counted. The notes left the review's final screen and `--apply`'s output, and
  an update to a version without them, or one without notes, shows the box with the version and
  the self-test only
  ([deployment.md](docs/deployment.md#update-reconfigure-remove),
  [ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)).
- The note after an update and *Gateway update*'s summary name the broker's new lines for a
  broker with a topic ACL only: *With a topic ACL on the broker, Home Assistant's user needs
  these lines:* and *With a topic ACL on the broker, give it the new lines first*; a broker
  without one needs none.
- The installer keeps 4 KiB of the 96 KiB it may have free for the fixes of a release: its size
  test fails on a change that takes them, and the final summary's texts are the next to move into
  the program. With the plan's texts moved, it has 92,811 bytes, 5.5 KB left
  ([ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)).
- The findings `update_waits_for_restart` and `radio_replugged` name the container's system
  (`host`) as where to fix them, not the gateway's settings and the radio: a restart of the
  gateway or of the container fixes them. The dashboard's *Gateway* page says *Where to fix it:*
  before the place, where *Fixed in:* read as if the finding were fixed already. Make the
  dashboard again after the update (#185,
  [ADR 0040](docs/decisions/0040-findings-as-codes-where-the-household-is.md#amendments),
  amended).
- The *Findings* card of the dashboard's *Gateway* page leaves out the radio's clock, its link
  and the free disk: *Health* above it shows them by the same bounds, so one cause gives one
  message, not two. In a shell of the container, `meshcore-home-gateway doctor` still lists
  them all. Make the dashboard again after the update (#185,
  [ADR 0040](docs/decisions/0040-findings-as-codes-where-the-household-is.md#amendments),
  amended).
- With the radio disconnected, the red first line of the dashboard's *Overview* says what the
  gateway found at the radio itself, a problem the household can fix there: a radio in its
  download mode, with its reset button. A radio plugged in again stays with the administrator.
  Make the dashboard again after the update (#185,
  [ADR 0040](docs/decisions/0040-findings-as-codes-where-the-household-is.md#amendments),
  amended).
- The dashboard's *Contacts* labels the time a device was last heard *Last heard*, as the
  device's sensor in Home Assistant names it, not *Heard*, the name of the sensor that says
  whether the device was heard lately. Make the dashboard again after the update.
- One rule for the dashboard: make it again after every update of the gateway. Its version card
  on *Overview* compares the whole version, a patch release too, and says one thing either way:
  ask your administrator to make the dashboard again, with the command in its fold. Before, it
  stayed silent for a patch release, which can change the dashboard as well, and asked for an
  update of the gateway when the gateway was older, where making the dashboard with the gateway
  it runs is the fix. *Help*, the fold of *Versions*,
  [home-assistant.md](docs/home-assistant.md#dashboard) and
  [deployment.md](docs/deployment.md) state the rule alike (#185).
- The guides and the design describe the current version: what earlier versions did is in this
  changelog and the decision records, and the update steps from 1.x are in the guide of 2.2.1. An
  installation of 1.x updates to 2.2.1 first
  ([deployment.md](docs/deployment.md#update-reconfigure-remove)). The table of Home Assistant
  releases tested with lists the current minor series; the guide at each release's tag keeps its
  rows ([home-assistant.md](docs/home-assistant.md#requirements)). A release's changelog section
  opens with what changes for the household, then *For the administrator*, then *Known limits*,
  then where its pre-releases' sections are ([development.md](docs/development.md#release)).
- The 10 minutes between two adverts of the radio hold across a restart: the gateway stores the
  time of each advert in the state file, with the airtime budget's level, before it writes the
  advert, and a start takes its 10 minutes from it. Before, a restart allowed the next advert at
  once. The `advert` event has a new key `source`: `request` for a request on `advert/send`, a
  press of *Send advert nearby* too, and `enrolling` or `new_name` for the gateway's own adverts
  ([ADR 0038](docs/decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)).
- `config review`'s report says what taking an item does on a line of its own, in the words of
  the installer's dialog; it printed the effect's code in brackets inside a translated line
  (#273).
- The settings review no longer offers *Export first* (`export`, also `review.<key>=export` in
  an answers file), which 2.3.0a1 to 2.3.0a3 had: it took the item as *Take the recommended*
  does and exported nothing, and the installer starts the service right after the switch, whose
  start deletes. The item that deletes, `[messages] publish_channels = "targets"` taken from
  `"all"`, offers *Take*, *Keep* and *Decide later* with *Keep* preselected and says how many
  messages the next start deletes; its row in [configuration.md](docs/configuration.md#messages)
  says how to keep a copy first. An answers file with `export` now stops the installer before
  it does anything (#186).

### Fixed

- The gateway undoes what another broker client writes on its documents `counts`, `update` and
  `findings` too, as on its other documents
  ([securing the broker](docs/mqtt-api.md#securing-the-broker)); it read neither of the three.
- The release workflow refuses a release tag without CI passed on its commit on `main` within its
  first job's five minutes, and says why. It asked ten times with half a minute's wait after
  each, the last one too, and GitHub stopped the job before the refusal, as if the runner had
  failed; it now asks six times, half a minute apart
  ([development.md](docs/development.md#release)).
- The hourly *Release due* asks first whether the release of `main`'s version is out, and nothing
  more once it is. Each question to GitHub's API is asked again after 10, 20 and 40 s while the
  API fails: an HTTP 502 had turned a run red for a version released hours before.
- A release whose version was written by a commit before the last one of its push (past the
  ruleset of `main`) was never tagged, while CI said that *Release due* would tag it a day later:
  CI runs on the last commit of a push only, and a release is tagged on the commit that wrote its
  version once CI passed there. CI's job *tag and release* now refuses it, tags nothing and says
  how to release it: the next release candidate first, then the release again in the last commit
  of a later push ([development.md](docs/development.md#release)). A pre-release written so is
  tagged on the push's last commit as before, and *Release due* no longer fails on it every hour.
- `CONTRIBUTING.md` and the comment of CI's release job said that a release is tagged at once
  since 2026-12-01, while it waits a day after its version reached `main` since the repository is
  public again; only 2.2.1 was tagged at once.
- The development guide says how to export the rulesets of `main` and of the release tags from
  GitHub's API, so that `.github/rulesets/`, which the tests read, stays the export of the
  settings ([development.md](docs/development.md#release)).
- The release workflow marks a release as the latest one only while no release of a higher
  version is out, and a pre-release never. GitHub makes each newly published release the latest
  one, so a failed publication run again after a newer release would have made the documented
  install and update command install the older one
  ([development.md](docs/development.md#release)).
- The daily update check failed every time with `too_large`, so *Gateway update* never showed a
  new version while its `checked_at` moved on each day: GitHub lists 30 releases, each with its
  notes and every asset, about 24 KB a release, more than the check's bound of 256 KiB. An
  installed release now fetches the `release.json` of GitHub's latest release, one request of
  about 1.5 KB without GitHub's API; an installed pre-release asks the API for the ten newest
  releases, within 1 MiB. Installations of 2.3.0a1 to 2.3.0a3 cannot show the release that brings
  this fix: update them with the installer's `--update` (#185,
  [ADR 0039](docs/decisions/0039-the-daily-update-check-and-the-update-entity.md#amendments),
  amended).
- *Gateway update*'s summary says when the release's dashboard needs a newer Home Assistant than
  the installed version's: *Make the dashboard again after it; it needs Home Assistant 2026.12 or
  later.* `release.json` carried that release in `home_assistant`, and nothing read it. A sentence
  that does not fit in Home Assistant's 255 characters is left out whole, no longer cut with *…*
  (#185).
- `meshcore-home-gateway update check` run as root refuses and names
  `systemctl start meshcore-home-gateway-update-check`: as root it wrote files in `update/` that
  the gateway's user cannot read. A check that succeeded names the newest release and the
  installed version; it printed nothing (#185).
- The review's reason for the daily update check names what makes it a security recommendation:
  *Shows a new version, security fixes among them, in Home Assistant; GitHub sees this home's
  address once a day.* [deployment.md](docs/deployment.md#4-operations) has a row to check for a
  new version now, and [privacy.md](docs/privacy.md) says that the check runs only while the
  gateway runs, and that GitHub's public download count counts the checks (#185).
- *Gateway update*'s summary counts the new settings the update may ask about (*The update may ask
  about 2 new settings*), and without one says *The update asks about no new setting*. It said
  *The update asks about no setting* also where the update's review asks again about an earlier
  recommendation that the configuration differs from (#185).
- `doctor` names what only the running gateway finds, as the dashboard's *Gateway* page does: a
  radio plugged in again under another device number, a radio waiting in its download mode, the
  restart an update waits for, and a daily update check that has not succeeded for three days. It
  reads them from the gateway's `findings` document; before, it said only that the radio is not
  connected (#185,
  [ADR 0040](docs/decisions/0040-findings-as-codes-where-the-household-is.md#amendments),
  amended).
- An answer of GitHub or a `release.json` that the check cannot take (JSON nested too deep, a
  setting's `kind` or `effect` that is no text, assets that are no list) is recorded as `invalid`
  or `no_asset` in `checked.json`; the check ended with a traceback and recorded nothing (#185).
- The update check takes a `release.json` with a key, a `kind` or an `effect` it does not know, as
  later releases of 2.x may bring: it passes over the key and counts such a setting as one the
  update may ask about. Before, the whole file was `invalid`, and the check would show no update
  from then on (#185).
- The update check's unit bounds its run to 2 minutes with `TimeoutStartSec=120`: its
  `RuntimeMaxSec=120` bounded nothing, since systemd ignores it for a oneshot unit.
  `make unit-check` now fails on any warning `systemd-analyze verify` gives about the units
  (#185).
- The service no longer loads the update check's module, which fetches from GitHub, at its start:
  the command line imports it only for `update check` (#185, ADR 0039).
- The file that lets the daily update check run lies in the gateway's runtime directory,
  `/run/meshcore-home-gateway/update-check`, which systemd removes when the gateway stops: a
  stopped gateway no longer checks, and after a roll back to 2.2 the timer stops starting 2.2's
  program, which has no `update check`, at the latest once the container restarts. It was
  `/var/lib/meshcore-home-gateway/update/check`, which 2.2 never removed, so that the timer
  started 2.2's program each day for good (#185).
- [deployment.md](docs/deployment.md#update-reconfigure-remove) has a note for a roll back to 2.2,
  which leaves the retained topics `counts`, `update` and `findings` on the broker (#185).
- [deployment.md](docs/deployment.md#4-operations) says that the restart after an update counts as
  an automatic restart, whose delay grows up to 5 minutes until the next start by hand, and that
  `systemctl reset-failed meshcore-home-gateway` starts the count again without a restart (#185).
- A stray telemetry fix of a companion that also shares its position in adverts (#177,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md)): while its position came from an
  advert, the movement rule still measured from its last telemetry fix, so a fix farther than
  `[telemetry] rest_radius_m` from where it rested was held for a probe but published and stored
  at once, and stayed after the probe dropped it. The rule now measures from the position the
  gateway publishes: the next fix after an advert took its place is published, and a fix the
  rule holds never replaces a position.
- A companion that left range right after one far fix showed, once silent, the last known
  position where it had rested, though it had reported the far one (#177,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md)). Silence now settles the held
  fix as its last known position, with the time it was reported, and the companion's next fix
  is published at once, also after a restart of the gateway, so it comes home without passing
  through the far place. A held fix whose position is withdrawn, or whose place an advert takes,
  is discarded.
- An update without a person from 2.3.0a1 or 2.3.0a2 turned on what those pre-releases did not
  have, without a question and without a line in the log: the daily update check (`[updates]
  check`), and after 2.3.0a1 the last known positions (`[telemetry] last_known_days`). It now
  writes their old values, `check = false` and `last_known_days = 0`, and logs each, as an
  update from 2.2 does; a pre-release counts as having a new default only from the pre-release
  that brought it on (#186,
  [ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md#pre-releases)).
- The switch of an update (`install switch`) keeps the old configuration first, then switches
  the program and the configuration, and installs the units only after them. A step that
  failed, such as a full disk or `systemctl`, could leave the new version installed with the old
  configuration, which would have taken at its next start what the review had kept off; and the
  installer then said that the version was not installed. Now the program and its
  configuration match wherever the switch stops, and for an update the installer says that the
  switch stopped part way and to run `--update` again (#186).
- The roll back by hand in [deployment.md](docs/deployment.md#update-reconfigure-remove) puts
  back the configuration an update kept, `config.toml.<old version>`, before the restart: a
  version before 2.3 refuses the file the review wrote, and its service stayed stopped. An
  update whose self-test finds problems names that command in its log (#186).
- `--reconfigure` wrote the new configuration and password file before its settings review;
  when the review's answers were refused, or *Cancel* was chosen on its final screen, the service
  started again with the new settings while the log said it ran with its previous configuration.
  Both files are now kept until the review is done and put back before the service starts
  again, and the log says so only when they were (#186).
- The settings review of `--update`, `--review` and `--reconfigure` removes a
  `config.toml.new` that an earlier run left behind, killed between the review and the switch,
  before it writes its answers: answers that change nothing no longer put that old file in
  place of the configuration (#186).
- After a pre-release that already had a new default, `last_known_days` after 2.3.0a2 and the
  update check after 2.3.0a3, the review's dialog showed the old value as *Until now* and
  preselected *Keep*, so Enter turned off what was in effect. It now shows the value in effect
  as *Yours* and preselects taking it, as an update without a person keeps it; neither the
  dialog nor the menu before many items says that taking it shares more, since it changes
  nothing now (#186).
- The review's dialog said of a setting that widens, "Taking it publishes or keeps more of
  other people's data", also of the daily update check, which sends this home's address and
  nobody else's data. It now says "Taking it keeps, shows or sends more than now", the menu
  before many items marks such a setting "(shares more)", and the dashboard's *Settings* says
  the same under a widening recommendation; each reason says what goes where. Make the
  dashboard again after the update (#186).
- `meshcore-home-gateway config review` printed each item's answer as `KEY=WORD`, which an
  installer's answers file does not take: `--update` ignored such a line as a setting, and its
  rules then decided the item. The report now prints `review.KEY=WORD`, the answers file's
  line, and `config review --apply` and `--plan` take it too (#186).
- The dashboard's *Settings* counted a recommendation for the last known positions
  (`[telemetry] last_known_days`) or the daily update check (`[updates] check`) in its top line
  but showed neither setting, so no row said what was recommended. *Privacy* now shows *Where a
  silent device was last*, for how many days the map shows it (as on *Map*, at most the history's
  `positions_days`) or not shown, and *Versions* the *Daily check for a new version*, each with
  its recommendation. Make the dashboard again after the update (#186).
- Forgetting a contact (#166, ADR 0037): a remove with `forget` whose link to the radio broke
  after the write (`failed` with `outcome_unknown`), or that a stop cut short before the table
  was read back, removed the contact and kept all the gateway had recorded of it. The forget is
  now journaled before the radio's write, and the next table read that shows the contact gone,
  in the same run or at the next start, forgets it (`removed` with `forgotten: true`); one that
  shows it still on the radio drops the forget and deletes nothing.
- A forget that could not delete the history (`not_forgotten`) of a contact added again in the
  same run no longer forgets it at the next start: its journal entry goes when the contact is
  back, with the warning a start gives, so that a later plain remove keeps its `included` mark
  (#166).
- Forgetting a former contact (`contacts remove --forget KEY` for a contact removed before) is
  taken on firmware the gateway is not tested with: it writes nothing to the radio, and was
  refused `untested_firmware`. A contact still on the radio is refused as before, and
  `contacts list` says after its reason that a former contact is forgotten still (#166).
- A remove with `forget` of a contact the radio had just dropped itself (a full table that
  overwrites the oldest) waits for the table read that found it gone: that read no longer makes
  the contact a heard node again after the forget, with its key and name in `nodes` (#166).
- A start with a forget the last run could not finish (its history was off or broken) no longer
  publishes the contact's messages in `history`, nor its heard node, until the radio's first
  table read finishes the forget; with the radio away that could last indefinitely. If that
  read finds the contact on the radio again, the forget is dropped and its chat shows again
  (#166).
- Forgetting a former command sender also deletes the time step of its newest accepted code and
  the times of its wrong codes (`command_code_steps`, `command_code_failures` in `state.json`),
  which kept its full key. Its newest accepted command time stays, as listed (#166).
- The advice to keep a copy before a forget with `history export --contact KEY` is gone: that
  exports one table, the messages by default, so the forget still deleted the positions, the
  readings and the node row for good. The warning of `contacts remove --forget`, the dashboard's
  question before *Remove* and the guides now name the way to keep a contact's chat, positions
  and readings until they age out: a removal without forget (*Remove from radio* on its device
  page, or `contacts remove` without `--forget`). `history export --contact KEY` stays a filter
  of the table it exports. Make the dashboard again after the update (#166).
- With `[history] enabled = false`, the documented choice to record no messages, every forget
  ended `not_forgotten` (`contacts remove --forget` exited 1), and its journal entry kept the
  contact's full key in `state.json` for good, tried again at every start; so did the history
  of `contacts telemetry --forget KEY off`. Such a forget is now done when there is no history
  file, and deletes the contact's rows from a file an earlier run left, which it never makes or
  moves aside; only a file that cannot be used or written (of a newer version, no database,
  read-only) keeps the entry, so that the rows cannot come back when the history is turned on
  again (#166).
- The dashboard's question before *Remove* and *What removing does* said that the gateway keeps
  whether the contact may be asked for its position. A forget keeps only a no: a contact
  included before is not asked once added again, until someone switches it on. Both now say so.
  Make the dashboard again after the update (#166).
- What a forget keeps: privacy.md and the entry of 2.3.0a3 said that it deletes the contact's
  state in `state.json`, and the Home Assistant guide that the gateway keeps nothing of it. A
  removal of its device that waits for Home Assistant's next start (at most 30 days) stays, as
  the MQTT API and ADR 0037 list; both guides now say so. The guides also state the rule of what
  stays (it protects someone, cannot be told apart from other people's, carries the removal out,
  or is outside the gateway's reach) and name what their lists left out: the key prefix of its
  refused commands, the forget's entry in `state.json` until it is done, Home Assistant's device
  and entity registries, which keep its full key, name, area and labels and give them back when
  it is added again, and the system log (journald), which they called the journal (#166).
- Names that read alike through a Cyrillic or Greek letter with marks, such as a Cyrillic o with a
  diaeresis for `ö` or a Cyrillic e with an acute for `é`, through the Greek lunate sigma for `C`
  or `c`, or through the long s for `f`, now compare equal: such a heard node is `name_taken` and
  marked in *Add heard node*, and such a contact's device gets its 8 key digits. Names compare by
  Unicode's skeleton (UTS #39) as the standard defines it, on the decomposed name and before
  compatibility normalisation, with all 1,454 entries of `confusables.txt` 15.1.0 whose
  prototype is ASCII letters and digits. Some device names in Home Assistant change once: a
  contact whose name now reads like another's gains its 8 key digits, unless someone renamed the
  device ([ADR 0034](docs/decisions/0034-untrusted-text-from-the-mesh.md), #179).
- A channel text that filled its room could lose its last byte or two on the radio, cut inside
  a character, while the gateway reported it `sent`, when another app had given the radio a name
  of more than 31 bytes: the radio keeps 31 bytes, the last possibly inside a character, and
  puts all of them before the text, while the room left out the part of a character that the
  radio's name drops since 2.3.0a1. The room now counts the bytes the radio holds, so the gateway
  cuts such a text itself, as `[messages] truncate` says, or refuses it (#199).
- The `contact` event of an add request that wrote nothing, refused or ended by a bug, carried
  the name its link or card claimed as it came, also with `[messages] clean_received`: control,
  escape and direction characters, hidden tags and any length, also in the attributes of Home
  Assistant's `event.meshcore_home_gateway_radio1_contact` and its logbook. The gateway now reads
  a claimed name as the add writes it, canonical, on one line and at most 31 bytes, where it
  parses the link or card, so every result of the request and `contacts add` on the command line
  name it so. A claim drawn as nothing alone, such as zero-width spaces, and a bare key have the
  name `null` in every result but `added`: the result of a write the radio refused or did not
  confirm named them by the key's first 12 digits, which the add writes in their place
  ([ADR 0034](docs/decisions/0034-untrusted-text-from-the-mesh.md), #179).
- A channel text that claimed a name whose first character alone takes more than 31 bytes, such as a
  long joined emoji, a letter with many marks or a black flag with a run of tags, gave that name
  uncut in `sender_name`, up to 128 bytes. Such a text now claims no name: `sender_name` is `null`,
  and the text keeps the claim. With `[messages] clean_received`, a claimed name that the cut to 31
  bytes left ending in a character that draws as nothing, such as a zero-width space, no longer
  keeps it, in the `received` event and the history (#199).
- With `[messages] clean_received`, the `command` event carried its `args` as they came, with
  control, escape and direction characters and hidden tags, while `received` carried the same
  message's text canonical. `args` is now canonical too; the command is still judged on the text
  as it came ([ADR 0034](docs/decisions/0034-untrusted-text-from-the-mesh.md), #176, #179).
- With `[messages] clean_received`, the `history` document, and so the attributes of *Message
  history*, showed the sent messages that the history kept before the update as they were kept:
  their contact's name with control and direction characters, and a text an automation relayed
  with hidden tags. It shows them canonical too now, as the received ones; the history's rows
  stay as they are (#179).
- The entry of 2.3.0a1 that says "A name or text that a sender cut inside a character ends
  without that character" holds for names only, as ADR 0034 decides: a message's text cut inside
  a character still ends with the replacement character U+FFFD (#179).
- The log line of each connect printed the radio's name, firmware version and model as the radio
  sent them, so a terminal escape in a name that another app or a client of the radio's TCP link
  set reached the terminal or the journal as an escape. They are printed quoted and escaped now,
  as every name in the log is, and so is the firmware version in the warning about untested
  firmware (#179).
- The row *Received texts cleaned* on the dashboard's *Settings* page said only that control and
  direction characters are removed from received texts, and the reason the update review and
  `config review` give for recommending `[messages] clean_received` spoke of what strangers
  write, while the setting also cleans names, the household's own contacts' too. The row is now
  *Received names and texts cleaned* (de *Empfangene Namen und Texte bereinigt*), and it and the
  review explain the setting with one sentence: *Removes control, direction and hidden
  characters from received names and texts; emoji stay.* (de *Entfernt Steuer-, Richtungs- und
  versteckte Zeichen aus empfangenen Namen und Texten; Emoji bleiben.*). Make the dashboard again
  to get it ([ADR 0034](docs/decisions/0034-untrusted-text-from-the-mesh.md), #179).
- The installer's note on the daily update check said to switch it off with `[updates] check =
  false` but not that the service reads it at its start; it now ends with *then restart the
  service*. It is shown at a new installation only: a reconfigure, which never asks about the
  check, showed it again
  ([ADR 0039](docs/decisions/0039-the-daily-update-check-and-the-update-entity.md#amendments),
  amended).
- The dashboard took the radio's clock for off from 5 minutes on, the gateway's finding from a
  minute on: in between, *Gateway* said *on time* in its parts and listed the clock among its
  findings, and *Overview* said nothing, though the gateway sends no advert while the radio's
  clock is more than a minute ahead. *Overview*, its clock card and the parts of *Gateway* now
  take the finding's bound, `findings.CLOCK_OFF_S`, when the dashboard is made. Make the
  dashboard again after the update (#185,
  [ADR 0040](docs/decisions/0040-findings-as-codes-where-the-household-is.md#amendments),
  amended).
- The dashboard's help and the guides said that *Remove* on *Contacts* keeps the chat and the
  gateway's history of the contact; it deletes them, as its question says (#166). Make the
  dashboard again after the update.
- The manual installation of the README and of deployment.md's *What the script does* linked the
  program and installed the unit by hand, without the daily update check's units, so
  `update_check_failing` (`not_run`) followed after three days; they use `install switch` now.
  The manual update of other Linux systems reviews the settings and switches with the reviewed
  configuration ([deployment.md](docs/deployment.md#3-other-linux-systems)).
- privacy.md said that a sender's newest accepted command time is kept while it is a sender; it
  is kept without end, also after a forget. configuration.md did not name exit 1 of
  `config review`, and the design named an option `--role` of `broker acl`, which has none.
- `config review --apply` wrote the file again when its answers changed no line: taking a changed
  default that the file does not set, as an unattended update does for a neutral one such as
  `[messages] clean_received`, rewrote it without its comments and with a copy of the old one,
  at each update. Such answers write no file now, as ADR 0036 says, nor does *Keep* again of a
  question that a pre-release asks again while its kept mark is in the file (#255).
- An answers file stopped every unattended update after the one that its `review.KEY=keep` line
  answered: kept, the key was no longer a question, and a line for a key that is none was refused.
  Since an installation's answers are passed again at each update, a line for a key that the
  review asks about, but not now, waits for a later update, with a line in the log; a key that
  it never asks about is still refused
  ([ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md#amendments),
  amended, #255).
- *Settings* on the dashboard did not say that taking the recommended `[messages]
  publish_channels = "targets"` deletes stored messages at the next start, as the installer's
  dialog says; the chats' row says it now (#273). Make the dashboard again after the update.

## [2.3.0a3] - 2026-12-03

The third pre-release of 2.3: the daily update check and findings as codes (#185,
[ADR 0039](docs/decisions/0039-the-daily-update-check-and-the-update-entity.md),
[ADR 0040](docs/decisions/0040-findings-as-codes-where-the-household-is.md)), and forgetting a
contact (#166, [ADR 0037](docs/decisions/0037-forgetting-a-contact.md)). A check in units of its
own looks for a new version once a day, and Home Assistant shows it as *Gateway update*, with
how many settings the update may ask about; the gateway publishes what `doctor` checks as
findings, which the sensor *Findings* and the dashboard's *Gateway* page show; *Remove and
delete* forgets what the gateway kept of a contact. Also the activity counters (#170), the
nodes heard in detail (#173), the restart after an update replaced what the service loaded, and
a radio plugged in again or waiting in its download mode, named in the log and as a finding. It
had no release check: CI, with the Home Assistant contract tests on 2026.10.2 and 2026.11.0, and
the tests against the real firmware, checked it.

For the administrator: update with the installer's `--update`. Its review asks about
`[updates] check`, which lets GitHub see the container's public address once a day; an update
without a person keeps it off. Make the dashboard again after the update.

### Added

- Forgetting a contact: `contacts/<key>/remove` with `{"forget": true}` removes the contact from
  the radio and then deletes what the gateway keeps of it: its messages both ways, positions,
  readings and node row in the history, its entries in `history`, its heard node, its state in
  `state.json`, the slug of its device, its `included` mark, and its key and name in the refused
  commands, which keep the prefix. Messages still queued to it end `failed` with the new reason
  `contact_forgotten`. A key no longer on the radio, a former contact, is only forgotten, with
  the new `contact` event `forgotten`. `removed` carries the new key `forgotten` (every
  `contact` event has it, `null` where it does not apply), and the reason `not_forgotten` says
  that the history could not be written; a journal in `state.json` (`forget`) finishes a forget
  at the next start. The `excluded` mark, the look-alike memory, channel messages and the copies
  outside the gateway stay ([privacy](docs/privacy.md), #166,
  [ADR 0037](docs/decisions/0037-forgetting-a-contact.md)).
- `contacts remove --forget KEY` forgets a contact, also one removed before (by its full key), and
  `history export --contact KEY` writes a copy of its rows first (#166).
- Every contact's device in Home Assistant has *Remove and delete* beside *Remove from radio*,
  and the dashboard's *Remove* uses it, after a question that says what goes, what stays and
  that it cannot be undone. Make the dashboard again after the update (#166).
- Activity counters: the retained document `counts` counts the messages received and sent,
  direct and on channels, the commands accepted and refused, the adverts heard and the telemetry
  answers, since `since` and across restarts (`counts` in `state.json`). Home Assistant shows them
  as eight diagnostic sensors with the state class `total_increasing`, whose long-term statistics
  give the counts per day; they hold no keys, names or texts
  ([activity counters](docs/mqtt-api.md#activity-counters-counts), #170).
- Heard nodes in detail: each entry of `nodes` has `adverts_7d`, the node's adverts heard on the
  last 7 days (each advert once), and `shares_position`, whether its newest advert carries a
  position, never where; the history keeps both, and with `heard_nodes = "keys"` they are `null`.
  *Nodes heard* in Home Assistant has the `nodes` document as its attributes: its recorder stores
  strangers' names, keys and signal with every change, and [privacy.md](docs/privacy.md#other-people)
  gives the pattern that keeps them out (#173,
  [ADR 0032](docs/decisions/0032-heard-nodes-kept-with-name-signal-and-time-by-default.md),
  amended).
- The gateway finds an ESP32 radio's boot line between the frames and logs that the radio
  restarted, and as an error that it restarted into its download mode, where it waits for a
  firmware upload and answers nothing, with what to do (#180,
  [troubleshooting](docs/deployment.md#5-troubleshooting)).
- After an update replaced Python, paho-mqtt or a library the service loaded, such as OpenSSL,
  the service restarts itself once no message is queued or being delivered, and says what was
  replaced: under systemd it exits with status 75 for a start (#185,
  [operations](docs/deployment.md#4-operations)).
- A radio plugged in again under another device number than the container got at its start is
  named in the log's `radio: cannot connect`, with its new name and number and the restart of
  the container that brings it back; sysfs tells, which the container sees (#185,
  [troubleshooting](docs/deployment.md#5-troubleshooting)).
- The daily update check ([ADR 0039](docs/decisions/0039-the-daily-update-check-and-the-update-entity.md),
  #185): `[updates] check`, on by default since 2.3.0, which an update from 2.2 asks about
  before it turns it on, as GitHub then sees the container's public address once a day; the
  command `update check`, which fetches the newest release's `release.json` into the state
  directory (a pre-release only while one is installed); and `release.json` as an asset of each
  release, codes and numbers only. The check runs in units of its own,
  `meshcore-home-gateway-update-check.service` and `.timer`, which the program carries and
  `install switch` installs: once a day at a random hour, as the service's user without the
  radio, the devices and the configuration, writing only `update/` of the state directory, and
  only while the service has written there that the check is on
  ([operations](docs/deployment.md#4-operations), [privacy](docs/privacy.md#where)). The
  service reads what the check found and publishes the retained `update` document
  ([mqtt-api](docs/mqtt-api.md#update-update)); Home Assistant shows it as *Gateway update*,
  with a summary in the gateway's language: how many settings the update may ask about, the
  broker's new lines, the radio's firmware when the release is not tested with it, and the
  dashboard. It offers no *Install*.
- Findings as codes ([ADR 0040](docs/decisions/0040-findings-as-codes-where-the-household-is.md),
  #185): what `doctor` checks, the service now checks too and publishes as the retained
  `findings` document ([mqtt-api](docs/mqtt-api.md#findings-findings)), each finding a code with
  its level and where it is fixed (the gateway, the installer, the host, the radio or a
  companion's app): the configuration's warnings at the start, the host's free space, automatic
  security updates and a waiting restart hourly, the radio's clock, link and firmware with each
  state document, and while the radio cannot be reached because it was plugged in again under
  another device number or an ESP32 radio waits in its download mode. Home Assistant shows them
  as the diagnostic sensor *Findings*, and the
  dashboard's *Gateway* page lists them in words, each with where it is fixed; `doctor` prints
  the same in the command line's language.

## [2.3.0a2] - 2026-12-03

The second pre-release of 2.3: the companion state, in one module (#168, #177, #184,
[ADR 0035](docs/decisions/0035-the-companion-state-model.md)). Each contact's presence; positions
that age, with a *Last known position* for `[telemetry] last_known_days`; one movement rule that
publishes a move only once the next answer confirms it, and `motion`; the gateway's own clear of
an old advert position on the radio; every companion's tracker from the start; and the
dashboard's rows and map for these states. Also the update review after a pre-release (#186). It
had no release check: CI, with the Home Assistant contract tests on 2026.10.2 and 2026.11.0, and
the tests against the real firmware, checked it.

For the administrator: update with the installer's `--update`. Its review asks about
`[telemetry] last_known_days`, which shows every user of Home Assistant where a device no longer
heard was last, for 7 days; an update without a person keeps `0`, as up to 2.2. Make the dashboard
again after the update.

### Added

- The gateway deletes the position a companion's record on the radio keeps from an older
  advert, once it checked that the companion's newest advert carries none: the radio no longer
  keeps a place the person stopped sharing. Under the managed profile only (not with
  `[radio.profile] manage = "observe"`), without a new setting, one contact at a time while no
  contact request waits and within half of the radio-work budget. The `contact` event
  `position_cleared` follows (key, prefix and name, never a coordinate); the `settings`
  document lists the contacts still waiting (`contacts_old_advert_position`, `…_total`), and
  `probe --list profile` prints them as `old_advert_position` lines (#184,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md)).
- Presence: whether the gateway heard from each contact lately, `heard`, `quiet`, `long_quiet`
  or `never`, from the time since its last report (advert, message, telemetry answer, or a path it
  sent) while the radio was connected; time with the gateway stopped or the radio away is no
  silence. A companion the gateway asks is `heard` within the bound of its answers and while
  fewer than two requests in a row went unanswered, any other contact within a day. The contact
  document has `presence` and `recent` (heard within the last day), the index
  `advert_carries_position_recent` and `…_recent_total`, each companion the sensor *Heard*
  (`sensor.mesh_<name>_heard`, attribute `recent`), the gateway's *Companion position in adverts*
  the attributes `recent` and `recent_total`, and each Homie node the property `presence`. The
  state file keeps each contact's silence, no time and no position, so a restart changes
  nothing; the first start after an update takes the last reports from the history and the saved
  schedule (#168, [ADR 0035](docs/decisions/0035-the-companion-state-model.md)).
- Positions that age: each contact's document has `position_state` (`current`, `ageing`,
  `last_known`, `fixed` or `null`), `position_reported_at` and `advert_heard_at`. A position
  nobody confirms any more stays last known for `[telemetry] last_known_days` (7 by default, 0
  to 30, with the history on at most its `positions_days`): each companion's new sensor *Last
  known position* (`sensor.mesh_<name>_last_position`) shows when it was reported and, while the
  tracker is unavailable, where, on the map, to every user of Home Assistant. A withdrawn
  position shows none. *Position in adverts* has the attribute `advert_heard_at`, each Homie node
  the property `position-state`, the `config` document `telemetry.last_known_days` (#184,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md)). The update into 2.3 asks before
  it shows last known positions; an unattended update writes `last_known_days = 0`, which shows
  none, as up to 2.2.
- The dashboard shows positions that age. The map shows each companion's *Last known position*
  beside its tracker, in blue-grey with a clock, and its help says for how many days. *Where
  everyone is* says "position from 10:31" for a position without a newer one for two rounds of
  asking, "last known 3 h ago" with the zone it lies in for a last known one, and "no position",
  with the reasons in its fold. Make the dashboard again after the update (#184,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md)).
- `[telemetry] rest_radius_m` (50 m, 25 to 500), the rest radius of the movement rule below,
  and `telemetry.rest_radius_m` in the `config` document (#177).
- `motion` (`resting` or `moving`) and `motion_since` in each contact's document while its
  position is from telemetry, and as attributes of its tracker: whether the companion rests or
  is on a trip, by the movement rule below (#177,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md)). No entity of its own.

### Changed

- One movement rule for positions from telemetry (#177,
  [ADR 0035](docs/decisions/0035-the-companion-state-model.md)). At rest the published position
  stays where the companion came to rest, and an answer within `[telemetry] rest_radius_m` (50 m)
  refreshes only its time, instead of a new position from 20 m on. A fix beyond it is asked again
  after the moving interval and published, with that answer's, only when that answer is beyond it
  too: a single stray fix is neither published nor stored, so a companion at rest draws no line.
  Every fix of a trip is published; two answers within the radius of each other end it, and the
  interval then doubles from the moving one back up to the resting one (3, 6, 12, 15 minutes next
  to the gateway) instead of jumping. Each request is due an interval after the answer before it,
  not after the request.
- Every companion's device in Home Assistant has its tracker (`device_tracker.mesh_<name>`) from
  the start, also a sensor's with `[telemetry] ask_types`, `unavailable` until it has a
  position; a repeater's and a room server's still comes with its first position (#184, #169).
- `heard_at` follows a path the contact sent at once, with `heard_via` `path`, and catches up to
  the last report once the contact is no longer `heard`: its telemetry answers alone still move it
  at most once an hour while it is (#168).
- The dashboard: the gateway decides which companions leave the problem *a position broadcast to
  everyone*, those not heard for a day while it listened (the attribute `recent`), instead of a
  rule of the dashboard on *Last heard* and the gateway's start; the time the gateway was stopped
  no longer counts for a day after each start, and a companion never heard is listed as not heard
  yet. *Contacts* says, after the time, how long a contact with *Heard* was not heard while it is
  quiet, and *not yet* for one never heard. Make the dashboard again after the update (#168).
  `recent` and `recent_total` are `null` while the index comes from a gateway before 2.3.
- A companion's position from adverts is current for an hour after the gateway heard the
  advert: its tracker then turns `unavailable`, and a `person` that relied on it turns `unknown`.
  The tracker follows `position_state` (available while `current`, `ageing` or `fixed`); a
  document of an earlier version keeps the rule before. The site of a repeater, room server or
  sensor does not expire (#184).
- The check for positions in adverts keeps working on a radio whose firmware clears a contact's
  position when its advert carries none, a change proposed for MeshCore: a record that turned to
  no position is no longer proof on its own of an advert with one while that advert's own log
  decides, so the warning ends when the companion stops sharing (#184).

### Fixed

- The update review after a pre-release (#186, ADR 0036): an update from 2.3.0a1 to a later
  pre-release or to 2.3.0 gives its notes after the update (the dashboard made again, and the
  broker lines of the release), which it left out as the same release; and *Keep* answered while
  a pre-release was installed no longer ends a question that grants or widens at the release, as
  the maintainer decided for a pre-release.

## [2.3.0a1] - 2026-12-01

The first pre-release of 2.3: updates that ask. The settings registry with its recommendations,
`config review` and the update review of the Proxmox installer, `install switch` and `broker acl`
(#186, [ADR 0036](docs/decisions/0036-the-settings-registry-recommendations-and-the-update-review.md));
`[airtime] burst_s` derived from the radio's settings (#181); the bounds of names and texts from
the mesh in every place they reach (#179,
[ADR 0034](docs/decisions/0034-untrusted-text-from-the-mesh.md)); and the dashboard's tables and
the chat page's field fitted to a phone (#195, #204, #149). It had no release check: CI, with the
Home Assistant contract tests on 2026.10.2 and 2026.11.0, and the tests against the real firmware,
checked it.

For the administrator: update with the installer's `--update`. It asks about each setting this
version changed in a way that gives a right, publishes more or deletes stored data, and about
each of its recommendations, and keeps the configuration before as `config.toml.<old version>`;
without a terminal, or with `--answers`, it follows the rules of an update without a person. Make
the dashboard again after the update, and give Home Assistant's broker user the lines the update
names.

### Added

- `[settings] kept`: the recommendations an administrator answered with *Keep mine*, as
  `"KEY@X.Y.Z"`, so that an update does not ask about them again; it changes no behaviour of the
  gateway. *Recommended values and changed defaults* in `docs/configuration.md` lists every key
  whose default changed during 2.x and every recommended value, written from the new settings
  registry (#186).
- `meshcore-home-gateway config review`: what this version recommends or changed, against a
  configuration file, with the answer line for each item; `--apply` writes the answers back,
  `--apply --unattended` follows an answers file's `review` lines and the rules of an update
  without a person, `--state-dir` counts what taking an item deletes, and `--list` and `--plan`
  give the installer's dialogs. After a pre-release, a changed default that grants or widens is
  asked about again
  ([configuration.md](docs/configuration.md#recommended-values-and-changed-defaults), #186).
- `meshcore-home-gateway install switch`, run as root by the staged program in the container:
  the program under its versioned name, `current.pyz` and the command pointing at it, the unit,
  then the configuration the review wrote, the old one kept with its mode and owner.
- The Proxmox installer reviews the settings at `--update`: before the switch, the new version
  asks in a terminal about each setting it changed in a way that gives a right, publishes more or
  deletes stored data, and about each of its recommendations, with a final screen to update or
  cancel; without a terminal or with `--answers` it applies the rules of an update without a
  person and the answers' new keys `review` and `review.<key>`. A new configuration is put in
  place after the program, the old one kept as `config.toml.<old version>`. `--review CTID` asks
  the same with the installed version, and `--reconfigure` ends with it
  ([deployment.md](docs/deployment.md#update-reconfigure-remove), #186).
- `meshcore-home-gateway broker acl [--since X.Y.Z]`: the topic ACL lines of Home Assistant's
  broker user for the configuration, from one table with the version each line came with; the
  example in `docs/mqtt-api.md` comes from it. An update names the lines that are new since the
  installed version, and that the dashboard should be made again (#186).
- The `config` document gains `review`: the recommendations the file leaves open and those the
  administrator kept, of the settings it shows, as codes and values; the others are counted
  ([mqtt-api.md](docs/mqtt-api.md#configuration-config), #186). The sensor *Configuration* in
  Home Assistant has it as an attribute.
- *Settings* on the dashboard marks a setting that differs from what this version recommends:
  a line at the top, what is recommended since when and why under the setting, a value kept on
  purpose, and how many recommendations concern settings the page does not show. Nothing
  changes until the administrator decides. Make the dashboard again to get it (#186).

### Changed

- The repository is public again since 2026-12-01: its release pages, `main` and the installer's
  addresses need no GitHub login, and releases are attested again. 2.2.1, released while it was
  private, has no attestation: check its files against its `SHA256SUMS`. A release waits a day
  after its version commit again; a pre-release is tagged at once, as before.
- The Proxmox installer no longer writes `homeassistant.discovery`, `homeassistant.device_name`
  and `messages.ascii_only` at their defaults, at a new installation and at `--reconfigure`: a
  file that does not set them follows the program's defaults. A value that an answer, a dialog or
  the file before set stays written (#186).
- `[messages] clean_received` is on by default: names and texts from the mesh are canonical where
  they enter ([ADR 0034](docs/decisions/0034-untrusted-text-from-the-mesh.md)). Nothing stored
  is deleted; the history keeps what it kept. A file that sets `clean_received = false` keeps
  texts as they came (#179, #186).
- `[airtime] burst_s` is derived by default: unset, the gateway fits it to the radio's settings
  at each connect, so that an advert and a long message fit in together, at least 10 s and at
  most `budget_s_per_hour`. EU/UK Narrow and every faster preset keep 10 s; slower ones get 11
  to 29 s, and the slowest the cap, 36 s by default. A burst that grows adds no airtime at once,
  and the hourly budget stays as it was. A value set in the file stays exact. `state` gains
  `airtime_burst_s` and `airtime_burst_source` (`configured` or `derived`), which *Airtime
  available* shows as attributes; the `config` document's `airtime.burst_s` is the burst in
  effect, *Settings* says when the gateway sets it, and `probe` and `check-config` say so too.
  The update into 2.3 asks about it only where the state directory tells that the derived burst
  differs from 10 s ([configuration.md](docs/configuration.md#radio-presets), #181).
- A name is at most the 31 bytes the radio keeps of one, cut between whole characters where the
  gateway reads it: the radio's own name (`radio_name`), a contact's, a heard node's from its
  advert, and the sender a channel text claims (`sender_name`), which could be longer (#199).
- A name or text that a sender cut inside a character ends without that character instead of
  with the replacement character U+FFFD (#179).
- The command line, the labels of *Add heard node* and the CSV export keep emoji sequences and
  the flags of England, Scotland and Wales whole instead of breaking them at their joiners. A
  CSV cell that starts with a fullwidth `＝`, or with spaces or a tab before `=`, `+`, `-` or
  `@`, is also marked as text (#179).

### Security

- With `[messages] clean_received`, names and texts from the mesh are canonical
  ([ADR 0034](docs/decisions/0034-untrusted-text-from-the-mesh.md)): besides control, escape and
  direction characters they lose Unicode tags outside the three subdivision flags, which hide
  text from people but not from a language model, combining marks past 30 on a letter, and
  characters that draw as nothing unless they stand alone between two visible ones (a direction
  mark also at an edge, #198); a run of spaces of any kind is one. Emoji and every script stay.
  The `history` document now shows the messages the history kept before canonical too. Texts the
  gateway sends and names it writes to the radio follow the same rules, whatever the setting
  says (#179).
- Names that read alike are marked as taken more often, whatever `clean_received` says: a capital
  `I` or a digit for a letter (`AIice`, `A1ice`, `B0b`), `rn` for `m`, and a control character
  between the letters, by Unicode's skeleton of look-alikes (UTS #39, `confusables.txt` 15.1.0); a
  name that holds a direction override counts as taken whatever its letters. Such a contact's
  device name in Home Assistant gains its 8 key digits, unless someone renamed the device. A name
  drawn as nothing alone, such as a Hangul filler, is now no name: its device shows by its key
  (#179).

### Fixed

- On a phone, the label of a chat page's field, *Write to …* with the chat's name, was wider
  than the field once the name had about 20 letters, and Home Assistant drew it over the field.
  The field is now labelled *Write here* (de *Hier schreiben*), and the page's title names the
  chat; the chat's help and *Help* quote the new label. The entities keep their names. Make the
  dashboard again to get it (#204).
- On a 360x800 phone, the newest open message of a full chat stood partly behind the field and
  *Send* until the page was scrolled: a thread opened six messages of 60 characters. A thread
  now opens its newest messages as far as they fit above the field on a phone, at most six, as
  estimated from the length of their texts and the reasons of problems, and fewer under the note
  that older messages are no longer kept; the others are in its fold. *Latest messages* follows
  the same rule. Make the dashboard again to get it (#149).
- On a phone, several cards were wider than the screen and scrolled sideways: a table cannot
  break a long name, and *Contacts* had four columns. Names now stand in lists, set apart in
  bold: the contacts and sensors on *Contacts*, the chats on *Overview* and *Chats*, who is where,
  the devices whose adverts carry a position, the nodes you can add, the newest events and the
  radio's name on *Gateway* (*Name on the radio*, *Wanted name*, *State of the name*), and the
  versions. A thread shows a received message at the edge and a sent one indented, as its fold
  says, instead of left and right. The tables of *Settings* have two columns, the explanation
  and the keys under the value. The contract tests measure every table in English, German and
  the pseudo-language against a 360 px wide phone. Make the dashboard again to get it (#195).
- CI runs the Home Assistant contract tests on 2026.11 too. The series' lock had never been
  written, so its job only noted that it was missing; the entries since 2.1.0rc1 that name
  2026.11.0 among the contract tests CI ran are wrong on that point (#115). After the contract
  tests of each series, CI renders the dashboard's cards with the hostile names in a copy of the
  frontend's Markdown pipeline and fails on an element or a URL the template did not write
  (#179).

## [2.2.1] - 2026-12-01

The fixes from the maintainer's use of 2.2.0rc2 and from a review of names and texts from the
mesh (#166, #168, #174, #175, #176, #179, #181, #190), and two fixes of the dashboard generator. It
ships the program of 2.2.1rc2, which the maintainer checked on Home Assistant 2026.11.3 before this
release. CI, with the Home Assistant contract tests on 2026.10.2 and 2026.11.0, and the tests
against the real firmware, checked it. The repository is private since 2026-11-22: this release
has no attestation of its build provenance, and its files need a GitHub login.

For the administrator, before or after the update from 2.2.0
([deployment.md](docs/deployment.md#update-reconfigure-remove)): while the repository is private,
update from a clone at the tag `v2.2.1` ([deployment.md](docs/deployment.md#install)). After the
update, make the dashboard again to get its texts. At a slow radio preset, set `[airtime] burst_s`
to the value that the log or `probe` names, and restart the service (#181). Switching on
`[messages] clean_received` is recommended (#179). Nothing else changes; the configuration and the
public interfaces stay as in 2.2.0. From 2.2.1rc2 nothing changes.

Known limits: on a 360x800 phone, the newest message of a full chat stands behind the field until
the page is scrolled (#149), several tables are wider than their card (#195) and the label of a
chat page's field is wider than the field (#204). Of a refusal and an accepted command within one
second, the dashboard's *Latest of each kind* can show the refusal again after a restart of Home
Assistant or its reconnect to the broker (#160). A chat's target or a command sender cannot be
removed from Home Assistant (#167). The advert reaches only the radios in direct range
([ADR 0033](docs/decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)). The
installer's checklists of target contacts and command senders show about six letters of each name
in an 80x24 terminal (#191). The sections of 2.2.1rc2 and 2.2.1rc1 below list every change since
2.2.0.

### Security

- A release is tagged as soon as CI passed on the commit that wrote its version, while the
  repository is private and its maintainer its only user. Until now a release waited a day after
  that commit, time to stop a merged change before it was signed and published. The release
  workflow still publishes a release only on that commit of `main`, once CI passed on it
  ([SECURITY.md](SECURITY.md#how-the-repository-and-the-releases-are-protected),
  [ADR 0022](docs/decisions/0022-releases-tagged-by-ci-on-main.md)).
- A release made while the repository is private, 2.2.1 the first, has no attestation of its
  build provenance: GitHub attests in a private repository of a personal account only on
  Enterprise Cloud. Its notes say so. Check its files against `SHA256SUMS`; the release workflow
  still builds them twice, on two kinds of runner, and compares them
  ([ADR 0013](docs/decisions/0013-signed-releases-with-github-artifact-attestations.md), #201).

## [2.2.1rc2] - 2026-11-22

The second release candidate of 2.2.1: the program of 2.2.1rc1 and two fixes of the dashboard
generator. It has had no release check. Make the dashboard again after the update; nothing else
changes, the configuration and the public interfaces stay as in 2.2.0.

### Fixed

- The dashboard was not made, in any language, when a contact's name made its page's title end
  in "www" (as "Xwww" or "Foo www"), or when `[mqtt] node_id` ended in "www": a text then held
  "www." once the title or the node ID was filled in, which the check of the translations
  refuses, and the English text was refused as well. A German dashboard also showed such a text
  in English. A node chooses its own name. The translations are now checked as their translators
  wrote them, before the gateway fills in a value; a value follows its own rule. A translation
  that puts a full stop and a letter right after a value is refused, as a card could show a web
  address there.
- A node could choose a name that gave its contact the slug a later contact of the same name
  gets with its key's first four digits, and two keys can share those digits. The later contact
  then had the same slug as another: its chat page was left out of the dashboard and both
  contacts asked Home Assistant for the same entity IDs. A contact now gets the first four digits
  of its key that no other contact's slug ends in; slugs already given stay as they are.

## [2.2.1rc1] - 2026-11-16

The release candidate of 2.2.1: the fixes from the maintainer's use of 2.2.0rc2 and from a review
of names and texts from the mesh, #166, #168, #174, #175, #176, #179, #181 and #190. It has had no
release check yet: 2.2.1 ships this program after the maintainer has used this candidate.

For the administrator: make the dashboard again after the update to get its texts. At a slow
radio preset, set `[airtime] burst_s` to the value that the log or `probe` names, and restart the
service (#181). Switching on `[messages] clean_received` is recommended (#179). Nothing else
changes; the configuration and the public interfaces stay as in 2.2.0.

Known limits: on a 360x800 phone, the newest message of a full chat stands behind the field
until the page is scrolled (#149). Of a refusal and an accepted command within one second, the
dashboard's *Latest of each kind* can show the refusal again after a restart of Home Assistant or
its reconnect to the broker (#160). Removing a contact keeps its chats and its history, which the
dashboard now says (#166); a chat's target or a command sender cannot be removed from Home
Assistant (#167). The advert reaches only the radios in direct range
([ADR 0033](docs/decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)); at a
slow preset none goes until `burst_s` is raised, which the log and `probe` now name (#181). The
installer's checklists of target contacts and command senders show about six letters of each
name in an 80x24 terminal (#191).

CI, with the Home Assistant contract tests on 2026.10.2 and 2026.11.0 and the tests against the
real firmware, checked it; the browser check of #166 and #168 ran on 2026.10.2 and 2026.11.0, and
every dialog of the installer was checked against the real whiptail in English and German
(#190).

### Fixed

- At a slow radio preset, where the radio's advert and a long message do not fit into
  `[airtime] burst_s` together, an advert sent on request was refused every time
  (`airtime_budget`) and nothing said why. Each connect now warns in the log and names the
  `burst_s` that holds both; `probe` prints the same on its line `burst`, against the
  configuration's `burst_s`. The new section *Radio presets* of
  [configuration.md](docs/configuration.md#radio-presets) gives the times and the `burst_s` for
  common presets, also where a long message alone exceeds the default. At such a preset, set
  `[airtime] burst_s` to the value the log or `probe` names and restart the service (#181).
- Removing a contact keeps its chat and what the gateway's history holds of it, but the
  dashboard did not say so, and privacy.md named removing a contact as the way to stop keeping
  it. The question before *Remove*, the fold *What removing does* and *Help* now say that the
  chat and the history stay, and the fold tells the administrator where the guide says what can
  be deleted at once; privacy.md, the guide and mqtt-api.md say what a removal keeps and what
  `contacts telemetry --forget KEY off` deletes. Make the dashboard again to get the texts
  (#166).
- A direct message from a sender with a code secret that starts with a command word and ends in
  no code, such as chat ("Arm wrestling tonight?"), counted as a wrong code: five within an hour
  locked that sender's commands until the first of them was an hour old, and the log warned that
  someone may be guessing its codes. Such a message makes no guess at the code. It is still
  refused as `code_missing` and listed among the refused commands, but it no longer counts
  toward the lock; 5 wrong codes within an hour lock a sender as before. The guide's new section
  [Commands from a companion](docs/home-assistant.md#commands-from-a-companion) tells the
  household how to send a command, with its code, what the answers and refusals mean and what
  locks a sender; *Help*'s line on commands links to it. Make the dashboard again to get the
  link (#176).
- A position outside ±90° latitude or ±180° longitude in a contact's record, in an advert or in
  the radio's own self info was taken as it came: the firmware stores what a node sends without a
  check. The contact document published it, Home Assistant's tracker took it and computed a
  distance to home, and the map got an impossible marker. Such a pair is now no position, by the
  same check that already dropped one from a telemetry answer; an advert that carries one still
  counts as carrying a position, as one with 0, 0 does (#179).
- A companion no longer heard, such as one flashed again, kept the warning of a position
  broadcast to everyone on *Overview* for good, and the first line and the card said the same
  twice. A companion whose *Last heard* is more than a day old, while the gateway has run for
  more than a day, now leaves that problem: most likely it broadcasts nothing. After a start of
  the gateway every companion counts for a day, as the gateway did not hear what came while it
  was stopped. The card names who and what to do, not the problem again, and lists each device
  with its state and when it was last heard; a silent one as not heard for so many days, since
  when, with the fact that its adverts carried its position until then, muted. With only silent
  devices the card is a blue note. Make the dashboard again to get it (#168).
- The installer cut off a text longer than its box without a mark. In German, the question before
  a radio over TCP without authentication ended at "TCP trotzdem verwenden": the question with
  `tcp_unauthenticated = true` and what *Nein* does were not shown. Its yes/no boxes of 12 rows
  now have 14 and show 8 lines instead of 6. After a refused login, the program's message with
  its warnings and hint pushed the question whether to enter the broker settings again out of
  its box; the question now comes first, in a box of 24 rows, and the message is also logged.
  The radio menu cut its item "radio with WiFi firmware (TCP, no authentication)" after "no aut"
  as soon as a serial device was there, and the device's path and name to 37 columns: the menus
  now show their items without their tags, a device's name longer than 72 characters keeps its
  start and its end (each more of its end when two would read the same), and the setup's
  items start with the names the docs and an answers file give them, default and advanced.
  The plan for the radio's settings lost its last lines, contacts and the settings left alone,
  with the values the radio reports already with four contacts, and a radio's name with `\n` in
  it broke its line; its box now has 24 rows, counts the contacts instead of listing them and
  shows the radio's name without its values (the installer's output above it lists each contact
  and shows the names). The final message could lose the end of its warning about a radio over
  TCP: in German when the login and the self-test took two lines each or the radio's IPv6
  address was written out in full, and in both languages with a broker user
  name longer than the suggested one; three of its results are shorter, and the line about the
  radio now follows the message's first line, before the rows that a long user name, address or
  command makes longer. A new test wraps every text of every dialog in every
  language as whiptail does, with the longest realistic values and the program's messages in
  that language, lays out the rows of every menu, and fails when a text needs more lines than
  its box shows or a menu cuts a row. Nothing to do: the installer of this release shows them at
  the next installation or `--reconfigure`; `--update` asks nothing and shows no final message
  (#190).
- The dashboard stated one region's rule as a fact: *Gateway*'s fold *What the graph shows* and
  the row *Airtime budget* on *Settings* said that the law allows a radio only a share of each
  hour, and *Settings* spoke of settings that protect the law. The gateway restricts no radio
  setting by region or law; whoever runs it follows the rules for their band
  ([Local rules](docs/configuration.md#local-rules)). The texts now say what the budget is, the
  airtime the gateway gives its own messages in an hour and at once, which *Settings* names by
  its keys `[airtime] budget_s_per_hour` and `burst_s`, and that local rules may limit a radio's
  airtime, which the administrator follows. Make the dashboard again to get the texts (#174,
  #175).

### Security

- The documentation says what Home Assistant and its companion app make of names and texts from
  the mesh, and what to do: the more-info dialog turns an attribute that starts with `http` into
  a link (a message's `text` and `sender_name`, a *New node*'s `name`); the app renders HTML in
  a notification's message on Android and acts on a message that is one of its command words,
  for which the guide gives a recipe that keeps a forwarded text a text; Home Assistant exposes the
  temperature and humidity sensors of companions' telemetry, named as their owners chose, to its
  conversation agent by default, and so to a language model behind it. It recommends
  `[messages] clean_received = true`, which drops control and direction characters from names
  and texts where they enter; the default stays `false`. development.md and the threat model no
  longer say that names are always cleaned or that nothing from the mesh reaches an entity ID
  (#179).

## [2.2.0] - 2026-11-16

The radio sends its advert to the radios nearby on request, also from a button in Home
Assistant. Heard nodes are kept with their name, signal and time by default. The history forgets
the received messages of channels that are not published, and `clean_received` cleans names too.
Refused commands are kept and published, and the history says which sent message got the
delivery code. It ships the program of 2.2.0rc2, which the maintainer used before this release:
the update, *Send advert nearby*, messages in both directions and positions on the map. CI, the
Home Assistant contract tests on 2026.10.2 and 2026.11.0, the tests against the real firmware and
the browser checks in the pull requests of 2.2.0rc1 checked it.

For the administrator, before the update from 2.1
([deployment.md](docs/deployment.md#update-reconfigure-remove)): to keep what 2.0 and 2.1 kept
of heard nodes, set `[contacts] heard_nodes = "keys"`; the default is now `"full"`. With
`[messages] publish_channels = "targets"`, the default, the first start deletes for good the
received messages of channels that are not published: check the targets' `channel_index`, and
export a copy first to keep one. To keep *Send advert nearby* from Home Assistant's users, add
`radio_controls = false` to `[homeassistant]` right before the update and update at once. After
the update: make the dashboard again. With a broker ACL, Home Assistant's user needs
`topic write <base_topic>/<node_id>/advert/send` for *Send advert nearby*. Switching on
`[messages] clean_received` is recommended, now that heard nodes' names are published by default.
From 2.2.0rc2 nothing changes.

Known limits: on a 360x800 phone, the newest message of a full chat stands behind the field
until the page is scrolled (#149). Of a refusal and an accepted command within one second, the
dashboard's *Latest of each kind* can show the refusal again after a restart of Home Assistant or
its reconnect to the broker (#160). The card of a position broadcast to everyone stays for a
companion that is no longer heard (#168). Removing a contact keeps its chats (#166), and a
chat's target or a command sender cannot be removed from Home Assistant, which the dashboard does
not explain (#167). The advert reaches only the radios in direct range; at slow presets none
goes until `burst_s` is raised (#181). The sections of 2.2.0rc2 and 2.2.0rc1 in
[CHANGELOG.md](CHANGELOG.md) list every change since 2.1.1.

## [2.2.0rc2] - 2026-11-14

The release candidate of 2.2.0: the program of 2.2.0rc1, and a restart of the broker no longer
draws a false warning that another client wrote one of the gateway's documents. It has had no
release check yet: 2.2.0 ships this program after the maintainer has used this candidate.

For the administrator: from 2.2.0rc1, nothing changes; from 2.1, what the section of 2.2.0rc1
says.

CI, with the Home Assistant contract tests on 2026.10.2 and 2026.11.0 and the tests against the
real firmware, checked it. The browser check of 2.2.0rc1 was not run again: neither the dashboard
nor what the gateway announces to Home Assistant changed.

### Fixed

- A restart of the broker could still draw the warning that another client wrote the gateway's
  `state` or another of its documents. When the broker stopped right after it sent the gateway
  the copy of a document, paho had read the copy but not the broker's acknowledgement, and sent
  the document again after the reconnect; the gateway took that copy for another client's write,
  as its own copy had come back already. The gateway now notes which of its documents the broker
  has acknowledged, and takes a copy of any other one as its own. An older document that another
  client writes is still restored, with the warning. The system test of a broker restart failed
  now and then on this ([platform-notes.md](docs/platform-notes.md#paho-mqtt)).

## [2.2.0rc1] - 2026-11-14

The release candidate of 2.2.0. The radio sends its advert to the radios nearby on request, also
from a button in Home Assistant. Heard nodes are kept with their name, signal and time by
default. The history forgets the received messages of channels that are not published, and
`clean_received` cleans names too. Refused commands are kept and published, and the history says
which sent message got the delivery code. The dashboard says when no contact can be removed. It
has had no release check yet: 2.2.0 ships this program after the maintainer has used this
candidate.

For the administrator, before the update
([deployment.md](docs/deployment.md#update-reconfigure-remove)): to keep what 2.0 and 2.1 kept
of heard nodes, set `[contacts] heard_nodes = "keys"`; the default is now `"full"`. With
`[messages] publish_channels = "targets"`, the default, the first start deletes for good the
received messages of channels that are not published: check the targets' `channel_index`, and
export a copy first to keep one. To keep *Send advert nearby* from Home Assistant's users, add
`radio_controls = false` to `[homeassistant]` right before the update and update at once: the
installed version refuses the setting at its next start. After the update: make the dashboard again.
With a broker ACL, Home Assistant's user needs `topic write <base_topic>/<node_id>/advert/send` for
*Send advert nearby*. Switching on `[messages] clean_received` is recommended, now that heard nodes'
names are published by default ([configuration.md](docs/configuration.md#messages)).

Known limits: on a 360x800 phone, the newest message of a full chat stands behind the field
until the page is scrolled (#149). After an update or a restart, the card of a position
broadcast to everyone can show until the companion's next advert while the home radio still
remembers an old position ([companions.md](docs/companions.md#positions-in-adverts)). Of a
refusal and an accepted command within one second, the dashboard's *Latest of each kind* can
show the refusal again after a restart of Home Assistant or its reconnect to the broker, until a
command is accepted (#160, [home-assistant.md](docs/home-assistant.md#dashboard)). The advert
reaches only the radios in direct range; at slow presets, where it and a long message do not fit
into the default `burst_s` together, none goes until `burst_s` is raised
([ADR 0033](docs/decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)). After a
downgrade to 2.1, the broker keeps the retained `refused_commands` until an empty retained
message clears it ([deployment.md](docs/deployment.md#update-reconfigure-remove)).

CI, the Home Assistant contract tests on 2026.10.2 and 2026.11.0 and the tests against the real
firmware checked it. The browser check of the dashboard on both ran in the pull requests of the
heard nodes, the refused commands and the advert.

### Added

- Advert nearby: the gateway makes its radio send its advert once to the radios in direct range,
  zero hop, never a flood, never a position, nothing written to the radio
  ([ADR 0033](docs/decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)). A
  person nearby can then add this home without its QR code, and the household's companions
  learn a new name of the radio. The new MQTT request topic `advert/send` (any payload, or JSON
  `{"id": "…"}`) and event topic `advert` (`event_type` `sent`, `refused` or `failed`, with `id`,
  `reason`, `name`, `airtime_ms` and `next_at`), and the new command
  `meshcore-home-gateway advert [--wait SECONDS]` and `listen --topic advert` (`all` includes
  it). At most one advert every 10 minutes (kept in memory), charged to the airtime budget,
  which must hold a long message beside it (at slow presets, where the two do not fit into
  `burst_s`, none goes until it is raised). A request is refused (`reason`) in a wrong form
  (`too_large`, `invalid_utf8`, `invalid_request`), retained (`retained`) or empty (`empty`),
  without a connected radio (`no_radio`), on firmware the gateway is not tested with, also with
  `radio.profile.manage = "always"` (`untested_firmware`), while the radio would put its
  position into the advert (`advert_location`, its policy as the radio reports it), when the
  radio has no name (`no_name`), while another advert is being sent (`busy`), within the 10
  minutes (`too_soon`), while messages are on their way (`messages_waiting`), when the budget
  cannot pay it (`airtime_budget`), when the requests that passed these checks asked the radio
  too often (`rate_limited`, 10 in a row, then one a minute), when the radio answers the read of
  its clock with an error (`clock_unknown`) and while the radio's clock is more than 60 s ahead
  of the host's (`clock_ahead`). A radio that refuses the advert (`failed` with its error name,
  such as `table_full`) built none: its airtime is given back, and the next request may go at
  once. A copy of the request in progress, or of the one whose advert went out in the last 10
  minutes, with the same `id` gets no event; a request that ended with nothing sent leaves its
  `id` free.
- Home Assistant: the button *Send advert nearby*
  (`button.meshcore_home_gateway_<node>_send_advert`), which publishes `send` on `advert/send`
  at QoS 0, and the event entity *Advert nearby* (`event.meshcore_home_gateway_<node>_advert`,
  `sent`, `refused`, `failed`, every key of the event as an attribute) on the gateway's device.
  The button is unavailable while the gateway is offline or its radio not connected. Anyone who
  can use the Home Assistant instance can press it; with a broker ACL, Home Assistant's user needs
  `topic write <base_topic>/<node_id>/advert/send` for it.
- `[homeassistant] radio_controls` (default `true`), also in the `config` document: with `false`
  Home Assistant shows *Send advert nearby* unavailable (announced, not removed), as
  `controls = false` does too; `advert/send` on MQTT and the command line keep working.
- Dashboard: on *Contacts*, under the QR code of *Let someone add this home*, the row *Advert to
  radios nearby* with *Send* while the button can be pressed, and a line that says for 10
  minutes what became of the last advert (sent with its time and name; within the 10 minutes,
  when the last went and when the next one may go; or why not, in words, and whether it may
  have gone out); its help names the first digits of the radio's key to compare with, and that
  everyone here can send it only while they can. *Settings* shows *Advert button in Home
  Assistant*; *Help* names the row and explains each reason in *Why no advert was sent*. German
  texts.
- The retained document `refused_commands` and, with `[commands] words`, the sensor *Refused
  commands* in Home Assistant: the latest five commands the gateway refused, the newest first,
  each with its time, its reason and the sender's prefix, key and name, never the command's word,
  arguments or code, which only the household's automations need (#141). With `[messages]
  clean_received` the names are cleaned, on one line, where the gateway takes them from the
  radio, as in `received`, and at the start in the refusals a run with it off kept. It goes out
  at the start, at every connect to the broker and after each refusal published on `received`;
  the gateway keeps the refusals in its state file, so a restart keeps them, and leaves out a
  refusal that the rate of received messages leaves out.
  The sensor stays available while the gateway is offline; the recorder stores who sent a
  refused command unless it excludes the sensor
  ([home-assistant.md](docs/home-assistant.md#privacy)). After a downgrade to 2.1 the broker keeps
  the last document; an empty retained message clears it, such as
  `mosquitto_pub -r -n -t meshcore/radio1/refused_commands`
  ([mqtt-api.md](docs/mqtt-api.md#refused-commands-refused_commands)).
- The key `nonce` in each entry of the `history` document and the column `nonce` at the end of
  `history export --table messages`: `true` when the gateway ended a sent message with the
  random suffix of `[messages] confirm_nonce`, `false` when it did not, by how the message was
  sent, also across a stop that changed the setting (#142). It is `null` (empty in CSV) for a
  received message, for a message 2.1 sent and for one 2.0 left in its queue at the stop: the
  gateway does not guess it afterwards. The history database gets the column at the first
  start; after a downgrade, 2.1 leaves it empty in the rows it adds
  ([mqtt-api.md](docs/mqtt-api.md#history-history)).

### Changed

- `[contacts] heard_nodes` defaults to `"full"`: of the nodes heard but not added, other
  people's radios, the gateway publishes and keeps the name its owner chose, when each was first
  and last heard, how, and its hops, SNR and RSSI, never a position: in `nodes`, the `node`
  events, the history, the options of *Add heard node* and the attributes of the *New node*
  event. Home Assistant's recorder keeps the events, and `.storage/core.restore_state`, beyond
  the reach of a recorder exclusion, the last event and the last options, up to 20 names
  ([ADR 0032](docs/decisions/0032-heard-nodes-kept-with-name-signal-and-time-by-default.md),
  [privacy.md](docs/privacy.md#other-people)). Names are in every advert in the clear; when and
  how strongly a node was heard show how often and how near it is. Since 2.0.0 the default was
  `"keys"`, keys and types only. A configuration that sets `heard_nodes` keeps its value, and one
  that set `"full"` can drop the line; to keep what 2.0 and 2.1 kept, set `heard_nodes = "keys"`
  before the update ([deployment.md](docs/deployment.md#update-reconfigure-remove)). A node kept
  under `"keys"` gets its name back with its next advert. With `"keys"`, after a restart a heard
  node has no name until its next advert, as before: until then a node named like a contact is
  not flagged, and an add names the contact with the first 12 digits of its key
  ([configuration.md](docs/configuration.md#contacts)).
- The dashboard's *Settings* say all that `heard_nodes = "full"` keeps of the nodes heard nearby:
  keys, names, times and signal (before: keys and names). Make the dashboard again after the
  update.
- `[messages] clean_received` also cleans the names of contacts and heard nodes, where the
  gateway takes them from the radio, the history and the documents of the last run in its state
  file: without control and direction characters, on one line, in
  `sender_name` of the `received` and `command` events, the history, `pending`, the contacts'
  documents, `nodes`, the `node`, `contact` and `telemetry` events, the device names, labels and
  options in Home Assistant, and Homie. Commands are still judged on the text as it came, and the
  radio's table keeps the names as they came; messages the history kept before keep their names.
  The setting stays off by default; with heard nodes' names published by default, switch it on
  ([configuration.md](docs/configuration.md#messages), #137). A device whose name changes keeps
  its entity IDs.
- The device of a contact whose name shows nothing, made only of invisible characters such as a
  zero-width space or a soft hyphen, or drawn as nothing such as a Hangul filler, is named by the
  first 12 digits of its key in Home Assistant, and so is its Homie node; before, only an empty
  name was, and the others left a device without a name to read
  ([home-assistant.md](docs/home-assistant.md#contacts), #137).

### Fixed

- The dashboard's *Latest of each kind* on the page *Gateway* shows a refused command until the
  gateway accepts a command after it. It read the refusal from the newest message's `received`
  event, so the next message of any kind, a channel message too, hid it. It now reads *Refused
  commands*, and the line names the sender and the reason, no longer the command's word, such as
  "Bob: command refused: wrong code" (#141). A node or sender whose name shows nothing, made only
  of invisible characters such as a zero-width space or drawn as nothing such as a Hangul filler,
  is named there and in the result of a request on the page *Contacts* by the first digits of its
  key, as one without a name, and is *?* in the chats, no longer an empty bold name: the row *New
  node* showed one for such a stranger now that `heard_nodes = "full"` sends its name, and so did
  the line under *Add by key or contact link* after it was added. Make the dashboard again after
  the update.
- The dashboard's chats cut the delivery code of `[messages] confirm_nonce` from a sent direct
  message only where the history says the gateway added one (#142). They went by the setting of
  now: after it was switched on, a household's own text sent before that ends in ` #` and 8 hex
  digits showed without them, and after it was switched off, the messages sent before showed
  their code, until they left the history. A message 2.1 sent still goes by the setting of now.
  Make the dashboard again after the update.
- The dashboard's *Remove a contact* stood as a heading alone when no contact could be removed,
  as when every contact is a chat's target or a command sender, which the gateway keeps on
  purpose. It now says that no contact can be removed here, above the fold that says why. Make
  the dashboard again after the update.

### Security

- With `[messages] publish_channels = "targets"`, the default, every start deletes from the
  history database the messages received on a channel that is no target's or that
  `ignore_channels` names: what 1.x kept of every channel, and what was kept while
  `publish_channels` was `"all"`. Before, they stayed until they were `messages_days` old, in
  `history export` and in `backup`, although the documents left them out (#103). The deletion
  is for good, at the first start after the update; the log says how many went. The gateway's
  own messages stay, also to an ignored channel. Check the targets' `channel_index` before the
  update: a mistyped one deletes the received messages of the channel it was meant to name. To
  keep a copy, export the messages before the update ([deployment.md](docs/deployment.md#update-reconfigure-remove), #136).

## [2.1.1] - 2026-11-13

Fixes of the dashboard found in the maintainer's first use of 2.1.0, and of the radio's clock
after MeshCore's jump. It ships the program of 2.1.1rc2, which the maintainer used before this
release: the update, sending messages and positions on the map. CI, the Home Assistant contract
tests on 2026.10.2 and 2026.11.0, the tests against the real firmware and the browser check of
2.1.1rc1 checked it.

For the administrator: make the dashboard again after the update; nothing else changes. With
`[homie] enabled`, a node ID with `_` gets a warning at every start (#134).

Known limits of the dashboard: on a 360x800 phone, the newest message of a full chat stands
behind the field until the page is scrolled (#149). While no contact can be removed, as when
every contact is a chat's target or a command sender, *Remove a contact* shows its heading
alone. The sections of 2.1.1rc2 and 2.1.1rc1 in [CHANGELOG.md](CHANGELOG.md) list every change
since 2.1.0.

## [2.1.1rc2] - 2026-11-12

The release candidate of 2.1.1: the program of 2.1.1rc1, and the gateway also sets back a radio
clock that MeshCore's firmware made jump 28 hours ahead, and one whose contact times it stamped
ahead. It has had no release check yet: 2.1.1 ships this program after the maintainer has used
this candidate.

For the administrator: make the dashboard again after the update; nothing else changes.

CI, with the Home Assistant contract tests on 2026.10.2 and 2026.11.0 and the tests against the
real firmware, checked it. The browser check of 2.1.1rc1 was not run again for the one sentence
the dashboard's clock card changed.

### Fixed

- On nRF52 boards without a clock chip, MeshCore's clock jumps 100,663 s (27 h 58 min) ahead
  every 48.5 days of uptime (meshcore-dev/MeshCore#3565, not fixed in its 1.18.0). The gateway
  left a clock that far ahead, as more than an hour; it now sets whole jumps back at once, by
  restarting the radio as it does a clock up to an hour ahead: the sooner the clock is back, the
  fewer nodes keep the radio's adverts ahead and ignore its next ones
  ([design §6.1](docs/design.md#61-radio-session)). `doctor` and the fold of the dashboard's
  clock card say so; make the dashboard again after the update.
- A restart did not set the radio's clock back while a contact's time was ahead: the radio
  stamps a contact with its own clock at every advert and message it takes, and starts its clock
  at the newest contact time (meshcore-dev/MeshCore#3050). The gateway waited until no contact
  had changed for as long as the clock was ahead, which after a jump never comes. It now writes
  those times back first, as far back as the clock is ahead, and then restarts the radio.

## [2.1.1rc1] - 2026-11-11

The release candidate of 2.1.1: the fixes from the maintainer's first use of 2.1.0, and #134,
#143, #144 and #145. It has had no release check yet: 2.1.1 ships this program after the
maintainer has used this candidate.

For the administrator: make the dashboard again after the update; nothing else changes. With
`[homie] enabled`, a node ID with `_` now gets a warning at every start (#134).

Known limits of the dashboard: on a 360x800 phone, the newest message of a full chat stands
behind the field until the page is scrolled (#149). After an update or a restart, the card of a
position broadcast to everyone can show until the companion's next advert while the home radio
still remembers an old position ([companions.md](docs/companions.md#positions-in-adverts)).

CI, the Home Assistant contract tests on 2026.10.2 and 2026.11.0 and the browser check of the
dashboard on both checked it.

### Fixed

- On a chat's page of the dashboard, the line that says why *Send* was refused stands above the
  thread, where the field does not cover it; under the thread, the field covered it until the
  page was scrolled. While it shows, the thread starts lower. The line no longer repeats the
  text: the field keeps it, and a text sent twice is in the thread (#143). Make the dashboard
  again after the update.
- The dashboard's card of a position broadcast to everyone says what to do also when the device
  no longer shares: make sure in the MeshCore app that sharing the location in adverts is off,
  then send an advert near this home's radio. Its fold and *Help* say why the card can come after
  an update or a restart: until the gateway has read a device's newest advert, it goes by the
  position the radio still remembers for that device, from an older advert or written by another
  app. The fold also says that the card can come back while the radio remembers that position;
  [companions.md](docs/companions.md#positions-in-adverts) gives the lasting fix. The gateway's
  log says at info level when an advert it could not check turns *Position in adverts* on. Make
  the dashboard again after the update.
- The dashboard's *Overview* links to *Map* in the row under its first line, first, before
  *Gateway*, *Settings* and *Help*. Since the map lost its tab in 2.1.0, its links stood only
  under *Where everyone is*, below everything on a phone, and the map seemed gone. Make the
  dashboard again after the update.
- The help of the dashboard's *Map* says what a device whose position is not current shows: its
  marker goes, as on Home Assistant's own Map panel, but the map keeps its line, which ends in a
  dot where it was last, until that is more than 24 hours ago. It no longer calls the marker a
  dot. Make the dashboard again after the update.
- The dashboard writes numbers as its language does: in German with a decimal comma (0,4 s;
  869,618 MHz; 3,9 V), and in every language a whole number without `.0` (a duty cycle of 10, a
  budget of 36 s). The decimal mark comes from locale data, not from a translator; a number in a
  message or a name stays as it was written (#145). Make the dashboard again after the update.
- With `[homie] enabled`, a node ID with `_` gets a warning at every start, in `check-config`
  and in `doctor`: the Homie device writes `_` as `-`, so `radio_1` and `radio-1` share the
  device `homie/meshcore-radio-1`, whose topic the broker's ACL must grant with `-`
  ([mqtt-api.md](docs/mqtt-api.md#homie-homiehomie_device)) (#134).
- The privacy page and the configuration guide said that with `[contacts] heard_nodes = "keys"`,
  the default, the gateway keeps only the key and the type of a node it heard but did not add.
  Its history also keeps when each was first and last heard, how, and the time its last advert
  carried, until 7 days after it was last heard; it publishes none of them
  ([privacy.md](docs/privacy.md)). The MQTT API left out that each entry of `nodes` also
  carries `name_taken` then ([mqtt-api.md](docs/mqtt-api.md#nodes-heard-nodes)). With
  `heard_nodes = "off"`, the three pages named only the look-alikes' keys as published; the
  `nodes` document also lists the keys of heard nodes whose name is taken (`name_taken`).

## [2.1.0] - 2026-11-09

The household's chat, its problems and its settings on the generated dashboard, and German. It
ships the program of 2.1.0rc1, which CI, the Home Assistant contract tests on 2026.10.2 and
2026.11.0 and the browser check of the dashboard on both checked. As the maintainer decided, it
did not wait for their use of the candidate.

`meshcore-home-gateway dashboard` writes the dashboard again for the household, with three tabs,
*Overview*, *Chats* and *Contacts*: a page for each chat that reads like a messenger, with its own
field and *Send*; a first line that says whether everything is fine, with a card for each problem
that says what to do; each person's switch to ask for position and battery and a *Remove* that
asks first; *Settings* read only, and *Help*. For this the gateway announces new entities in Home
Assistant. German comes with this release: the command line, the installer, the names in Home
Assistant and the dashboard. The release also carries the fixes of the review of 2.0.0.

For the administrator: make the dashboard again after the update. It needs Home Assistant
2026.10 or later; the gateway and its entities keep 2026.8. With a broker ACL, Home Assistant's
user needs `topic write <base_topic>/<node_id>/homeassistant/draft/+/+/request`, or *Send* does
nothing ([mqtt-api.md](docs/mqtt-api.md#securing-the-broker)). The guide's recorder block now
keeps the texts sent and the commands out too: copy it again
([home-assistant.md](docs/home-assistant.md#privacy)). Before a roll back to 2.0, read the update
guide: 2.0 neither publishes nor clears the retained topics that 2.1 added
([deployment.md](docs/deployment.md#update-reconfigure-remove)).

Known limits of the dashboard are #141, #142 and #143. The section of 2.1.0rc1 in
[CHANGELOG.md](CHANGELOG.md) lists every change since 2.0.0.

## [2.1.0rc1] - 2026-11-08

The release candidate of 2.1.0: the household's chat, its problems and its settings on the
generated dashboard, and German. 2.1.0 ships this program.

`meshcore-home-gateway dashboard` writes the dashboard again for the household, with three tabs,
*Overview*, *Chats* and *Contacts*, and the pages *Map*, *Gateway*, *Settings* and *Help*. Each
chat has a page that reads like a messenger, with a field to write and a *Send* button.
*Overview* says in its first line whether everything is fine and names the first problem, with a
card for each problem that says what to do. *Contacts* has each person's switch to ask for
position and battery and a *Remove* that asks first, and *Settings* shows what the administrator
set, read only. For this the gateway announces new entities in Home Assistant: *Message
history*, *Messages on their way*, *Configuration*, and a draft with its *Send* button for each
chat. German comes with this release: the command line, the installer, the names in Home
Assistant and the dashboard. The release also carries the fixes of the review of 2.0.0, among
them a limit of wrong codes per command sender (#79), the delivery code of `confirm_nonce` kept
off the broker until the delivery ended (#87) and the requests a stop used to lose (#92).

For the administrator: make the dashboard again after the update. It needs Home Assistant
2026.10 or later; the gateway and its entities keep 2026.8. With a broker ACL, Home Assistant's
user needs `topic write <base_topic>/<node_id>/homeassistant/draft/+/+/request`, or *Send* does
nothing ([mqtt-api.md](docs/mqtt-api.md#securing-the-broker)). The guide's recorder block now
keeps the texts sent and the commands out too: copy it again
([home-assistant.md](docs/home-assistant.md#privacy)). Before a roll back to 2.0, read the update
guide: 2.0 neither publishes nor clears the retained `pending`, `config` and drafts that 2.1
added, and the guide gives the commands that clear them
([deployment.md](docs/deployment.md#update-reconfigure-remove)).

Known limits of the dashboard: a command the gateway refused leaves *Latest of each kind* with
the next message received (#141); the delivery code of `confirm_nonce` is cut by the setting of
now, not by that of the message's time (#142); and on a desktop screen with a long thread, the
line that says why a *Send* was refused can stand behind the field until the page is scrolled
(#143).

CI, the Home Assistant contract tests on 2026.10.2 and 2026.11.0 and the browser check of the
dashboard on both checked it. As the maintainer decided, 2.1.0 does not wait for their use of
this candidate: their use follows the release, and what it finds ships as 2.1.1.

### Added

- The attribute `manage_reason` of *Contacts* in Home Assistant, which the guide and the
  changelog of 2.0.0 already named: why requests to add or remove contacts are refused now,
  `null` while they are taken (#99).
- A warning at the start and in `check-config` for targets whose aliases differ only in `-` and
  `_`, such as `a-b` and `a_b`: Home Assistant makes the same entity IDs of them and numbers the
  later ones (`_2`). Their chat pages in the dashboard have no message field and say why, and
  `meshcore-home-gateway dashboard` names the pair.
- The entries of the `history` document name the target a message came through or went to
  (`target`), and a sent message's also the id of its delivery events (`id`), when the gateway
  accepted it (`queued_at`, also across a stop), whether its acknowledgement was `suspect`, and
  why it failed or expired (`reason`); each key is always there, `null` where it does not apply.
  The history database keeps them in new columns, which 2.0 leaves empty after a downgrade, and
  `history export` adds them at the end of `messages` (`delivery_id` for the id)
  ([mqtt-api.md](docs/mqtt-api.md#history-history)).
- The sensor *Message history* in Home Assistant: the time of the newest message, and the latest
  messages in and out as attributes. It stays available while the gateway is offline. The
  recorder stores the messages with every change unless it excludes the sensor
  ([home-assistant.md](docs/home-assistant.md#privacy)).
- The retained document `pending` and the sensor *Messages on their way* in Home Assistant: the
  messages the gateway accepted and has not delivered or given up yet, the one being sent
  included, which *Queue* never counts (#112). Each names its step (`queued` or `sent`), its
  attempts and when it was accepted: one `queued` for more than a minute waits for the radio or
  for airtime. The sensor stays available while the gateway is offline. After a downgrade to 2.0
  the broker keeps the last `pending`; an empty retained message clears it, such as
  `mosquitto_pub -r -n -t meshcore/radio1/pending`
  ([mqtt-api.md](docs/mqtt-api.md#messages-on-their-way-pending)).
- Writing from Home Assistant, then sending: a draft text and a *Send* button for each target not
  in `hidden_targets` (*Write to …*, *Send what is written to …* on the gateway's device) and for
  each companion that is no contact target (*Write*, *Send what is written* on its device). The
  gateway keeps one draft per chat, retained on `homeassistant/draft/<kind>/<chat>`, and takes
  both requests on `…/request` in the order they come, so *Send* sends the text stored just
  before it, through the same checks, queue and events as a send request. A queued message
  empties the draft; a refused one stays, to be changed. A draft unchanged for 15 minutes, and
  every draft at a clean stop, is emptied. After a downgrade to 2.0 the broker keeps the last
  drafts; an empty retained message on each clears it, such as
  `mosquitto_pub -r -n -t meshcore/radio1/homeassistant/draft/target/family`
  ([mqtt-api.md](docs/mqtt-api.md#drafts-of-home-assistants-chats-homeassistantdraftkindchat),
  [home-assistant.md](docs/home-assistant.md#writing-and-sending)). With a broker ACL, Home
  Assistant's user needs `topic write meshcore/radio1/homeassistant/draft/+/+/request`, which the
  example ACL of earlier versions lacks: without it *Send* does nothing
  ([mqtt-api.md](docs/mqtt-api.md#securing-the-broker)).
- The retained document `config` and the sensor *Configuration* in Home Assistant: the settings
  in effect since the gateway started, read only, so that the household sees what the
  administrator set. Each target with its kind, prefix, suffix, whether it is an alert or hidden
  target, and the room of a text to it; the sections `messages`, `contacts`, `telemetry`,
  `homeassistant`, `radio`, `airtime`, `history` and `commands` by an allowlist, which leaves out
  every host, port, device path, user name, password, client ID, key, the codes and the command
  words. It goes out at the start and at every connect to the radio and to the broker. After a
  downgrade to 2.0 the broker keeps the last `config`; an empty retained message clears it, such
  as `mosquitto_pub -r -n -t meshcore/radio1/config`
  ([mqtt-api.md](docs/mqtt-api.md#configuration-config)).
- `meshcore-home-gateway commands revoke KEY` removes the code secret of a key that is no longer
  in `[commands] senders` from the codes file. It refuses a key that is still a sender, which
  would then command without a code; `enrol` gives such a sender a new secret
  ([configuration.md](docs/configuration.md#commands)) (#80).
- The dashboard has a page for each chat: one per channel target, one per contact target
  without a device, and one per contact with a device that takes texts, at most 30 besides the
  contact targets'. A chat that has a message field shows it at the bottom of its page, with a
  *Send* button. The page of a contact target with a device is that contact's.
  `meshcore-home-gateway dashboard` says on standard error how many chat pages the dashboard
  has, which contacts have none, and which chat pages, switches and buttons it left out because
  a name does not fit a page's address or an entity ID.
- A chat's page shows the chat as a messenger does: received messages on the left, those sent
  from this home on the right with ✓ or ✓✓, a message not delivered, not sent or maybe forged in
  yellow with the reason in words, one on its way in italics, the newest open and the older ones
  folded, the delivery code of `confirm_nonce` hidden while the gateway adds one (in the history
  only, #87). At its top it says how to write (type,
  Return, then *Send*); under the thread, why a *Send* was refused, also when the field held no
  text, why writing is not possible when it is not (the field or its *Send*
  button disabled, unavailable or under another ID, for the administrator), and about the person
  or the chat: where the person is, the battery, asking for position and battery with how the
  device answers, the text the gateway adds before and after each message. A person removed from
  the radio or hidden keeps the page, which says how to get the contact back. These need the
  message history and the messages on their way of gateway 2.1.
- *Chats* lists every chat page under *All chats* with its newest message, one not sent yet as
  on its way, and "new" for a message received in the last 15 minutes, the contacts and channels
  that have no page yet, and all messages together under *Latest messages*. *Overview* shows the
  three latest chats and where everyone is. *Help* explains the problems and why a message was
  not sent, and opens from each tab's *What this view is for* and from each chat's help.
- *Contacts* on the dashboard, written again for the household: buttons to *Gateway*,
  *Settings* and *Help*; *People and devices*, this gateway's contacts by their devices, each with its type (person, repeater, room or sensor), its
  battery and *Asking*, how its device answers asking for position and battery, and a link to its
  chat page; *Sensors*, the readings of the contacts that report some; *Ask for position and
  battery*, a switch for each person; *Add or remove* with the result of the last request under
  the fields, the QR code under *Let someone add this home*, a *Remove* for each contact that
  asks first, naming the contact, and *Hidden contacts* with *Show again*; *Nodes heard nearby*,
  the nodes you can add. A line above the controls says why they cannot act when they cannot:
  the gateway offline or the radio disconnected (in red, as on *Overview*), `controls = false`,
  contact management off, the radio not reported yet, or firmware the gateway is not tested with
  (#99); above the switches also asking turned off in the settings. A list whose rows all hide
  shows no empty frame. Cards that find the contacts' devices in Home Assistant's registry, on
  every page, render again each minute, so a new contact or tracker shows within a minute.
- *Gateway* on the dashboard: *Health*, each part of the gateway with its state, those that need
  a look named first, the messages on their way counted as the first line of *Overview* counts
  them, and the airtime left of the hour's budget; *Radio*; *Radio settings*, with who may ask
  the radio for its battery, position and readings as the radio acts on it; *Latest of each
  kind*, the newest event of each kind, and a command the gateway refused, with the reason in
  words (`code_locked` too), until the next message arrives. *Settings*: what the administrator
  set, read only, from the sensor *Configuration*, each setting with its section and key, and
  the versions. While the gateway is offline, these cards say so instead of values that would
  read as never reported. *Help* names every page, button and switch, and says what the
  dashboard cannot do, the kinds of messages and what each word of the cards means
  ([home-assistant.md](docs/home-assistant.md#dashboard)).
- The update guide says how to roll back from 2.1 to 2.0: clear the retained `pending`, `config`
  and drafts, which 2.0 neither publishes nor clears, and make the dashboard again with 2.0
  ([deployment.md](docs/deployment.md#update-reconfigure-remove)).
- German, the first language besides English: the command line under a German locale (such as
  `LANG=de_DE.UTF-8`), the installer's dialogs from its language menu, and with
  `[homeassistant] language = "de"` the names in Home Assistant and the dashboard
  ([translations.md](docs/translations.md),
  [configuration.md](docs/configuration.md#homeassistant)).

### Changed

- A message that ended `failed` or `expired` no longer counts as a duplicate: the same text to the
  same target can be sent again at once. A `confirmed` one still does, for `dedup_window_s`
  ([mqtt-api.md](docs/mqtt-api.md#delivery-delivery)).
- `add_contact` and `contacts add` drop the invisible characters a copied key, contact link or
  card may carry before they read it: the soft hyphen, the zero-width space, direction marks and
  controls, the invisible operators and the byte order mark. The joiners stay, as part of a name
  ([mqtt-api.md](docs/mqtt-api.md#managing-contacts-add_contact-and-contactskeyremove)).
- Tested with Home Assistant 2026.11 as well. Since 2026.11 it clears a deleted device's discovery
  topic once for each of its entities; the gateway takes the copies as one deletion (#115).
- A command sender with a code secret gets at most 5 wrong codes an hour; a command without a
  code counts too, but not a command that came late (it waited in the radio or the mesh) with
  the sender's code of the time it was sent. Then the gateway refuses its commands without a
  look at the code, with the new reason `code_locked`, until the first of them is an hour old,
  and its log warns each time the sender reaches the limit; the times are in `state.json`, so a
  restart does not end it. Before, nothing counted wrong codes: a host posing as the radio over
  TCP found a code within a minute, a stolen handheld over the air in about two weeks; now a
  guesser wins with about 1 in 2,800 a day
  ([design §7.4](docs/design.md#74-residual-risks)) (#79).
- With `[messages] confirm_nonce`, the random suffix of a direct message reaches the broker only
  once its delivery ended: in the final delivery event and the history. The `queued` and `sent`
  events and `pending` show the text without it, also for a message a stop kept when the next
  start has the setting changed. Before, every event carried it from `queued` on, so a client
  that may read the gateway's topics, with a board in range, could compute the acknowledgement's
  code and forge `confirmed` ([mqtt-api.md](docs/mqtt-api.md#what-confirmed-proves)) (#87).
- The dashboard shows three tabs, *Overview*, *Chats* (before: *Messages*) and *Contacts*, with
  their titles and without icons, so that they fit a phone. *Map*, *Gateway*, *Settings* and
  *Help* are pages without a tab: *Overview* links to them, and the *Contacts* heading has
  buttons for *Gateway*, *Settings* and *Help*. The back arrow of every page goes back to the
  page it was opened from. The radio's health moved from *Overview* to *Gateway*.
- The generated dashboard needs Home Assistant 2026.10 or later: it shows cards by template
  conditions, which the frontend evaluates since 2026.10. `meshcore-home-gateway dashboard` says
  so after every dashboard it writes. The gateway and its entities still work with Home
  Assistant 2026.8 and later ([home-assistant.md](docs/home-assistant.md#requirements)).
- *Overview* says in its first line, in a colour, whether everything is fine, and names the
  first problem; a card for each problem says what to do, in place of the problem sensors' tiles
  and of the tiles of the radio link, airtime, queue and battery. The messages waiting over a
  minute count the message being sent too. The version card shows only for another major or
  minor version, and says which of the two to update.
- The dashboard drops control and direction characters from every name and text, and breaks long
  words in messages so that they fit a phone.
- The dashboard says how a contact's device answers asking for position and battery in the
  words of a chat's page: "not asked (switch off)" for a companion nobody turned on, which 2.0
  called "excluded"; it shows times as a history does, such as "10:31" or "yesterday 10:31",
  not "5 min ago". The field to add a contact is *Add by key or contact link*; the line below it
  says to tap Return. *Gateway* has no tile of the airtime left: its *Health* row shows it with
  the budget. Make the dashboard again to get these.
- The dashboard has no tile *Write a message* and no hint to add the script *Mesh message* any
  more, which Home Assistant 2026.10 and later never showed (#110): each chat page has its own
  field. The guide keeps the script for automations.
- The dashboard's card *Telemetry and removal*, a fixed list of the contacts' switches and
  remove buttons, which pressed a button without asking first, is gone; each contact's switch
  and *Remove* now stand in *Ask for position and battery* and *Add or remove*.

### Fixed

- With `[homeassistant] controls = false`, the controls are unavailable in Home Assistant as soon
  as it has the gateway's announcement, and available again at once when the setting is back to
  `true`; before, the change waited for the next message on the gateway's availability topic
  (#82).
- The `history` document stays within 15 KiB as a whole; before, only its messages did, and the
  document could be up to 43 bytes larger (#111).
- The guide said *Queue* counts the messages waiting for the radio. It counts those waiting behind
  the one being sent, so a single message that waits reads 0 (#112).
- The guide's recorder block, meant to keep message texts out of Home Assistant's database, left
  in the texts sent and the commands' arguments: it now also excludes *Delivery* and *Command*.
  It is written as patterns only, which fit any node ID, a second gateway and the IDs Home
  Assistant numbers with `_2`, and the guide says what each line keeps out and what to write for
  a `contact_entity_prefix` of your own ([home-assistant.md](docs/home-assistant.md#privacy))
  (#116).
- A send request or the answer to a command that came while a stop handled the last received
  messages was published `queued` and then lost: the stop had kept the queue already. The stop
  now keeps the queue as its last step, with these requests and those still waiting to be taken.
  A request after it, such as a press of *Send* or a request that comes as the radio closes, ends
  `rejected` with the new reason `stopping`, until the gateway publishes `offline`, which the
  dashboard shows as "the gateway was stopping"
  ([mqtt-api.md](docs/mqtt-api.md#delivery-delivery)) (#92).
- `retire` also clears the Homie device `homie/meshcore-<node_id>/…`, also with `[homie]` off
  now while the broker lets the gateway's user read and write it; before, its contacts' names,
  battery, last heard and position stayed on the broker (#96). It reads the retained messages
  with QoS 0 now, until none has come for a second, and looks again after clearing: one left is
  an error. With QoS 1, Mosquitto passes on at most 1040 retained messages to a subscription, and
  a device with 50 companions has 1062. It leaves alone a Homie device that a gateway is
  connected to: node IDs that differ only in `_` and `-` share one. Switching `[homie]` off
  leaves the device there: the privacy page lists it, and
  [mqtt-api.md](docs/mqtt-api.md#homie-homiehomie_device) says how to clear it.
- A start announces the Homie device once, with its nodes. It stays `init` until 5 s after the
  radio's first contact table (at most 65 s), and a change of its nodes waits 5 s for those that
  follow it. Before, it went out `ready` without nodes and then once more for every contact, up
  to 50 times a start, each making a controller read it again (#97).
- The Homie device has a node `gateway` with the property `radio` (`connected` or
  `disconnected`), so that `$nodes` is never empty. Before, a device without contacts sent an
  empty `$nodes`, which removes the retained one: openHAB, which requires `$nodes`, never brought
  the device up (#97). Its empty `$extensions` reaches only the controllers subscribed at the
  time, as Homie 4.0.0 has no other form of an empty value; openHAB does not read it
  ([mqtt-api.md](docs/mqtt-api.md#homie-homiehomie_device)).
- A text on a Homie node's `send/set` that came after the gateway published `offline` as it
  stopped was still echoed, also after `$state` `disconnected`, and then lost without a delivery
  event. It is no longer taken or echoed. One that comes earlier in the stop takes the way of one
  on `contacts/<key>/send`: it is kept for the next start, or ends `rejected` with reason
  `stopping` ([mqtt-api.md](docs/mqtt-api.md#homie-homiehomie_device)).
- After a restart of the broker the log no longer warns that another client wrote the gateway's
  documents. paho sends again what the broker had not acknowledged when it stopped, such as a
  state from before the radio was connected; the gateway takes those copies as its own, and
  publishes the current document again if the old one arrived last. As it stops, the broker still
  sends the gateway its own last will, which the log names once for `availability`: harmless
  ([deployment.md](docs/deployment.md#5-troubleshooting)). The system test of a broker restart
  read the state paho sent again for the current one, and failed now and then (#101).
- The guide's restore of a backup puts each file back with its owner, group and mode: the
  configuration and the secrets `root:meshcore-home-gateway` 0640, the state the service's own.
  It said only where the files go, and the archive holds them as `root` with mode 0600: in a new
  container the copy of the codes file of `--with-secrets` kept that, and the service stopped
  with a configuration error ([deployment.md](docs/deployment.md#4-operations), #98). It also
  removes the history's write-ahead log, which a stop cut short leaves behind: SQLite applied it
  to the restored history at the next start, which then held the old messages again.
- The security documents state three controls as strong as they are (#105). A command code shows
  that the sender's app made it in that time window, but does not bind the text: whoever reads a
  command before the gateway, such as a host posing as the radio over TCP, can send another text
  with its code, once ([configuration.md](docs/configuration.md#commands)); the guide said it
  authenticates the text. The broker password and the code secrets are files the service's group
  reads; a systemd credential that root alone reads takes a drop-in, which the guide now gives
  for the codes file too ([deployment.md](docs/deployment.md#4-operations)); the threat model
  listed the credential as a control. And `time-sync.target`, which the unit is ordered after,
  waits for a synchronised clock only where `systemd-time-wait-sync` or `chrony-wait` is enabled,
  neither by default nor in a container; the unit, the design, the guide and the entry of 2.0.0a1
  said the service starts after the clock was synchronised.
- User documents that 2.0.0 left outdated (#106): the privacy page named `message` events, a
  topic the gateway never had, where received messages go to `received` and
  `contacts/<key>/received` ([privacy.md](docs/privacy.md)); the README said that every message
  is published, where only the channels that are a target are, by default, and a flood is cut to
  bursts; the update note of 2.0.0 left out that telemetry also asks the contact targets and
  command senders, at once after the update
  ([deployment.md](docs/deployment.md#update-reconfigure-remove)), as did the summary of 2.0.0
  above; the Home Assistant guide called *Telemetry* and *Telemetry state* the companions' alone,
  where `[telemetry] ask_types` gives sensors both, and said that contact entity IDs start with
  `mesh_`, where `contact_entity_prefix` chooses the start
  ([home-assistant.md](docs/home-assistant.md#contacts)); and the design's note on the
  dashboard's template did not name all that `dashboard.py` fills in and keeps.
- The triage log of the review of 2026-11 states where the work is: its state was that of
  2026-11-04, with pull requests up to #64, and its 162 fixed items counted six that defer a
  part. It now lists the 10 deferred items, the 6 deferred parts and the 3 drafts for MeshCore
  not sent, each with the condition that brings it back and the issue that tracks it
  ([triage log](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/audit/2026-11-security-architecture-review/13-triage-log.md#deferred-to-be-tracked),
  #104).
- The update guide: from 1.x to 2.0, the setting that a radio over TCP (`[radio]
  tcp_unauthenticated`) or commands over a broker without credentials or TLS (`[mqtt] insecure`)
  need cannot come from `--reconfigure`, which asks with the installed version. The guide shows
  the line to add by hand right before `--update`, and the troubleshooting table has a row for
  `mqtt.insecure` ([deployment.md](docs/deployment.md#update-reconfigure-remove)) (#78).
- The development guide: a release that is due is stopped by disabling the workflow *Release
  due*, not by a revert of its version, which the release plan refuses; a run of `release.yml`
  that failed before it published is re-run on the same tag
  ([development.md](docs/development.md#release)) (#85).
- With `set_clock`, the radio is no longer restarted for a clock 1 minute to 1 hour ahead when
  no contact changed for longer than `set_clock_max_days`, or the host's clock is before the
  release: the restart starts the clock at the newest contact time, and the next connect then
  refused to move it forward, which left the radio weeks behind. The log says why it waits
  ([deployment.md](docs/deployment.md#5-troubleshooting)) (#86).
- *Radio link taken over* (`radio_link_contested`) is on also when the radio restarted after it
  closed the gateway's TCP link: the firmware closes it only for another client, and that client
  can restart the radio to hide that it read the key. Before, the restart read as a harmless one,
  and the log names it now (`radio: the radio closed the TCP connection, then restarted`). The
  gateway's own restart for the clock no longer counts as a link the radio closed. The guide
  calls the sensor what it is, a best effort: `false` is no proof
  ([mqtt-api.md](docs/mqtt-api.md#state-state)) (#88).
- Names are compared without any of the characters drawn as nothing, not only without the
  format characters: a node named `Bob` with a variation selector, a grapheme joiner, a Hangul
  filler or a braille blank added gets the `name_taken` mark, ` (name taken)` in *Add heard
  node* and, once added, its key's digits in its device name. A combining mark that shows, such
  as an accent, still makes another name. A name of such characters alone, such as one Hangul
  filler, is still a name: a blank one, the same as every other blank name; one of format
  characters alone is none. One table of these characters serves the names and what
  `add_contact` drops from a copied key or link
  ([mqtt-api.md](docs/mqtt-api.md#nodes-heard-nodes)) (#89).
- The guide names a limit of `suspect`: its bound takes every hop at the radio's coding rate,
  so where repeaters or the recipient send at a faster one (4/5 against the radio's 4/8), a
  genuine acknowledgement of a long text can read `suspect`. Set the gateway's radio to the
  fastest coding rate of its mesh
  ([mqtt-api.md](docs/mqtt-api.md#what-confirmed-proves)) (#90).
- The guide says what `at` of a received message in `history` and `received_at` of `received`
  are: when the gateway took the message from the radio, whose frame holds no time of its own.
  The messages that waited in the radio while the gateway was away share the time of the
  connect; of two with one `at`, the one listed first came later. To list them oldest first,
  reverse the list, then sort it by `at` with a stable sort
  ([mqtt-api.md](docs/mqtt-api.md#history-history)) (#113).
- The guide says that contact names, like texts, are published as they came, control
  characters included, also with `clean_received`, which cleans only texts and the name a
  channel message claims; and that the 15 KiB of `history` hold fewer messages whose names and
  texts are full of control characters, about 10, since JSON writes each in 6 bytes
  ([mqtt-api.md](docs/mqtt-api.md#received-messages-received)) (#114).
- A stop cut short while it waited up to a minute for an acknowledgement lost every queued
  message: the queue was written only after the wait. A kill does that, and so does the unit of
  1.x with `TimeoutStopSec=20`, which a manual installation keeps when it updates only the
  zipapp. The queue is now in `state.json` from the stop's start, with the message in flight and
  its attempts, and written again at each change in the stop. The guide for other Linux systems
  has an update step, which installs the release's unit
  ([deployment.md](docs/deployment.md#3-other-linux-systems)) (#92).
- An alert waited behind a message that the gateway had taken out of the queue and that waited
  for the radio or for airtime before its first attempt: until that message had used the airtime
  and its acknowledgement had come, with the default budget more than a minute and a half. Such
  a wait now ends when an alert comes; the message goes back to the queue, first among the
  others, and continues after the alert
  ([configuration.md](docs/configuration.md#messages)) (#93).
- An acknowledgement that came in the moment its wait ended, by its time or by an alert, was
  lost: the message sent one more attempt, and could end `failed` with `no_acknowledgement`
  although it had arrived (#93).
- After a command's write of `state.json` failed (a full disk), `state_file` stayed `unwritable`
  and *Gateway degraded* on, and `status` exited 1, until some other part of the state changed,
  which can take hours on a quiet system. The gateway now writes the file again within a minute,
  also with nothing else changed, and clears both once the write succeeds (#94).
- After an update from 1.x, the retained `history` document of the start showed the newest
  messages of the history database, also those of channels that are no target, which 1.x had
  kept: strangers' texts and claimed names on the Public channel went back to the broker until
  50 new messages pushed them out. The document now leaves out the received messages of channels
  that are not published (`publish_channels`, `ignore_channels`), and shows the newest of the
  rest, also from behind them; the gateway's own messages to a channel target stay, as while it
  runs. The database keeps them until they are `messages_days` old; the update guide says how to
  be rid of them at once ([deployment.md](docs/deployment.md#update-reconfigure-remove)) (#103).
- The guide's roll back did not say what 1.x does with the state directory of 2.0: it asks every
  companion that is not excluded for telemetry, other people's too, and its first exclusion
  writes `telemetry-excluded.json` without the household's inclusions, so that 2.0, back again,
  asks none of them. It now says to keep a copy of the file and switch telemetry off first, and
  that the messages a stop kept stay in `state.json` while 1.x runs
  ([deployment.md](docs/deployment.md#update-reconfigure-remove)) (#95).
- When a broker that speaks MQTT 3.1.1 only refused the connection of `[mqtt] protocol = "5"`
  (`Unsupported protocol version`), the log said to test the login, and `check-config --broker`
  pointed to the broker's users and `mosquitto_passwd`. Both now say that the broker does not
  speak that version and name the setting
  ([deployment.md](docs/deployment.md#5-troubleshooting)) (#107).
- `doctor` said that security updates are installed automatically as soon as
  `unattended-upgrades` was installed, also with `APT::Periodic::Unattended-Upgrade "0"`. It now
  reads that setting and `APT::Periodic::Update-Package-Lists` as apt's daily job does, and warns
  when either is `"0"` or missing (#107).
- The release plan told a change checked before a merged release was tagged that CI on main tags
  it once its jobs pass. CI on main tags only pre-releases; the message now names
  `release-due.yml`, which tags a release a day after its version commit, and the time from which
  it does (#107).
- Removing a command sender that had a code secret stopped the gateway: the secret made the
  configuration an error (exit 78), which systemd does not restart, so alerts, telemetry and Home
  Assistant went down with the sender's commands. The installer's `--reconfigure` got there on
  its own when a sender was unticked or the insecure broker was declined. The gateway now ignores
  the secret of a key that is not a sender, and its start, `check-config` and `doctor` warn about
  it. Such a secret may be a sender's under its key before a correction by hand, and the
  corrected key has none: so while one is ignored, the commands of every sender without a secret
  are refused as `code_missing`, which counts as no wrong code, and the warnings name each such
  sender. That lasts until `commands revoke` removes the secret or `commands enrol` gives the
  sender one, and the service restarts. Once no secret is ignored, every sender without one
  commands without a code again: `commands revoke` then names them, and the warnings say to
  enrol a key corrected by hand first. Senders with a secret command with their codes. The
  installer shows the self-test's report also when it passed, with these warnings. 2.0 refuses
  such a secret again (exit 78): before a downgrade to 2.0, remove it with `commands revoke`
  (#80).
- The dashboard's cards that show only while they have something to say (the problems on
  *Overview*, the line under a chat's field that says a message was not sent, the map's hints)
  now appear on a page that is open. Home Assistant took such a card out of the page once it was
  empty, so it stayed away until the page was loaded again; it now shows by a condition of its
  own content.
- The dashboard's switches and remove buttons of the contacts show only while their entity is
  that of this gateway's contact with the key the dashboard was made for: a second gateway's
  dashboard operated the first gateway's contacts of the same name (#81), a removed contact's
  rows turned into warnings that the entity was not found (#100), and a contact prefix set later
  emptied the contacts table (#81). A yellow line names the entity ID such a contact has, for the
  administrator.

### Security

- The release workflow checks a tag pushed by hand as well. Its commit must be on `main`. A
  release must be where the hourly `release-due.yml` would tag it: on the commit that wrote the
  version of `main`, a day after that commit's date, with CI passed on it on `main`, and while
  `release-due.yml` is enabled, so that disabling it stops the release. A pre-release needs a
  commit of `main` with its version. Before, a `v*` tag pushed by hand on any commit was signed
  and published within minutes. A release tagged by hand within its day is refused with the time
  it is due, and `release-due.yml` starts it then. The check is part of the tagged commit, so a
  tag on a commit off `main` can still bring a workflow without it
  ([SECURITY.md](SECURITY.md#how-the-repository-and-the-releases-are-protected), #84).
- `SECURITY.md` names the exception to the protection of `main` and of the release tags: both
  rulesets let a repository role bypass them at any time, which the maintainer's login has, and
  the agent works through that login. It can push to `main` directly and move or delete a tag
  until its release is published (#102).
- The dashboard's *Overview* names a radio link another program took over as a problem, in
  red, with what to do. Before, it said "Gateway ready." while such a program could control the
  radio and read its private key, and no card showed the sensor *Radio link taken over* (#83).

## [2.0.0] - 2026-11-07

The second stable release. It ships the program of 2.0.0rc3, which CI, the installer's self-test
on the maintainer's installation and his use of Home Assistant 2026.11.0 checked
([release check](docs/testing.md#release-check)).

Since 1.0.0 the gateway asks the household's companions, and with `[telemetry] ask_types` also its
sensors, for their battery, readings and position. Home Assistant shows them, with the
companions' traces on a map, and each contact has a switch *Telemetry* (1.1.0a1 to 1.1.0a3,
2.0.0a1). `meshcore-home-gateway dashboard` writes a Home Assistant dashboard, the texts come from
translation catalogs (English is the only language so far), and the gateway is tested against
MeshCore's real firmware (1.1.0a4). With the changes of the independent security and
architecture review of 2026-11 (2.0.0a1) the gateway keeps less of other people by default,
refuses setups that would let strangers command it or control the radio, and keeps its outgoing
queue over a stop. New are MQTT 5, a Homie device, command codes from an authenticator app, the
commands `status`, `doctor`, `backup`, `retire` and `history export`, and the MQTT API as an
AsyncAPI document. The installer ends with the gateway's own check (2.0.0rc1, 2.0.0rc2), and the
gateway keeps the radio's clock on the host's (2.0.0rc3).

Read the **Breaking:** entries of 2.0.0a1 before updating from 1.x: a radio over TCP and commands
over a broker without credentials or TLS each need a setting, telemetry asks only the companions
the household includes, the MQTT client id gets a random part, only the channels that are a target
are published, and of other people's radios only their keys and types are kept
([deployment.md](docs/deployment.md#update-reconfigure-remove)). The sections from 1.1.0a1 to
2.0.0rc3 of [CHANGELOG.md](CHANGELOG.md) list every change.

## [2.0.0rc3] - 2026-11-06

The release candidate of 2.0.0: the program of 2.0.0rc2, and the gateway keeps the radio's clock
on the host's in both directions. 2.0.0 ships this program
([testing.md](docs/testing.md#release-check)).

### Changed

- With `[radio] set_clock` (the default) the gateway keeps the radio's clock on the host's. It
  moves a clock that falls behind forward at every heartbeat, not only when it connects. A clock
  a minute to an hour ahead, which the firmware sets back at a start alone, it sets back by
  restarting the radio: when no message is queued or being delivered, at most once a day, after
  taking the radio's messages. The radio is gone for a few seconds; over USB it comes back under
  the same device ([design §6.1](docs/design.md#61-radio-session)).

### Fixed

- `doctor` sent a radio clock ahead of the host's to `[radio] set_clock`, which could not move it
  back, and said that messages and commands carried the wrong time; they carry the host's. It now
  tells a clock ahead from one behind and says what the gateway does about each.

## [2.0.0rc2] - 2026-11-06

The release candidate of 2.0.0: the program of 2.0.0rc1 with the installer's self-test fixed,
which had stopped the release check of 2.0.0rc1 with an empty report. 2.0.0 ships this program
([testing.md](docs/testing.md#release-check)).

### Changed

- A release candidate is published once CI passed on it, as every pre-release, so that a faulty
  one is followed by the next at once. A release still waits a day after its version reached
  `main`, and ships the program of a candidate tagged before
  ([development.md](docs/development.md#release)).

### Fixed

- The installer's self-test, run from a terminal on the Proxmox host, found problems and showed
  an empty report: `pct exec` gives the command a terminal when one of the installer's outputs is
  one, and hung `doctor` up as soon as it started (exit status 129). It now runs `doctor` without
  one; a report that stays empty names doctor's exit status.

## [2.0.0rc1] - 2026-11-05

The release candidate of 2.0.0: the program of 2.0.0a1, and the installer now ends with the
gateway's own check. 2.0.0 ships this program. It is the first release checked without the
hardware checklist: CI, the installer's self-test on a real installation and the maintainer's use
of Home Assistant check it ([testing.md](docs/testing.md#release-check),
[ADR 0030](docs/decisions/0030-release-checked-by-ci-self-test-and-use.md)).

### Added

- The installer ends with the gateway's own check: after an installation, a reconfiguration and an
  update it runs `meshcore-home-gateway doctor` in the container until it passes, for about a
  minute while the radio connects. The final message says `Self-test: passed`, or shows the
  problems with doctor's report; the service keeps running either way
  ([deployment.md](docs/deployment.md#install)).

### Changed

- A release is checked by CI, the installer's self-test and the maintainer's use of Home Assistant
  with its release candidate, no longer by the hardware checklist, which now describes the
  behaviour on real radios and names the test of each step
  ([ADR 0030](docs/decisions/0030-release-checked-by-ci-self-test-and-use.md)). The Homie device
  is maintained by those who use it: its documents keep their tests, openHAB is not checked
  before a release.

### Fixed

- The hourly release run tags a release candidate or a release only once CI passed on the commit
  that wrote its version, and starts its release only once. It had tagged 2.0.0a1 a minute after
  the merge, before CI on `main` had finished; 2.0.0a1 holds exactly what CI passed in its pull
  request.

## [2.0.0a1] - 2026-11-05

A pre-release of 2.0.0, with the changes from the independent security and architecture review of
2026-11 ([issue #34](https://github.com/dkuenzel/meshcore-home-gateway/issues/34), [triage
log](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/audit/2026-11-security-architecture-review/13-triage-log.md)). By default the gateway now
keeps less of other people. It refuses setups that would let strangers command it or control the
radio. The outgoing queue survives a stop. New options: MQTT 5, a Homie device, command codes from
an authenticator app, and the MQTT API as an AsyncAPI document.

Read the **Breaking:** entries under *Changed* before updating. A radio over TCP and commands over a
broker without credentials or TLS each need a setting, added right after the update. Telemetry asks
only the companions the household includes: switch *Telemetry* on for each of them
([deployment.md](docs/deployment.md#update-reconfigure-remove)). The hardware checklist was not run
for it.

### Added

- `radio_clock_offset_s` in the `state` document and the diagnostic sensor *Radio clock offset*:
  how far the radio's clock is ahead of the host's, read at connect and with every heartbeat
  ([mqtt-api.md](docs/mqtt-api.md#state-state)). The radio's clock cannot be set back, so an
  offset far above 0 needs attention
  ([deployment.md](docs/deployment.md#5-troubleshooting)).
- `[radio] set_clock_max_days` (default 30, 0 for no limit): the largest step by which
  `set_clock` moves a radio clock that was set
  ([configuration.md](docs/configuration.md#radio)).
- `[mqtt] insecure` (default `false`): accepts a broker connection without a user name, or
  without TLS to a broker that is not on the gateway's host or link, and silences the warnings
  about it ([configuration.md](docs/configuration.md#mqtt)).
- `check-config --broker` logs in once more without credentials and warns when the broker takes
  such a client: then only its ACL keeps anyone who reaches it off the gateway's topics
  ([mqtt-api.md](docs/mqtt-api.md#securing-the-broker)).
- The gateway subscribes to its retained topics (`availability`, `state`, `stats`, `contacts`,
  `contacts/<key>`, `nodes`, `history`, `settings`), to undo what other clients write there
  (*Security*); its user needs read access to them, as the documented ACL gives it.
- `[radio] tcp_unauthenticated` (default `false`, required as `true` with `tcp`): says that you
  know what the radio's TCP interface exposes ([configuration.md](docs/configuration.md#radio)).
- `radio_link_contested` in the `state` document and, with a radio over TCP, the diagnostic
  problem sensor *Radio link taken over*: on for an hour after the radio closed the gateway's TCP
  link while it kept running, as it does when another client connects; that client can control
  the radio and read its private key ([mqtt-api.md](docs/mqtt-api.md#state-state), what to do:
  [deployment.md](docs/deployment.md#5-troubleshooting)).
- `[messages] clean_received` (default `false`): received texts lose their control and direction
  characters before they are published and kept in the history, as outgoing texts do
  ([configuration.md](docs/configuration.md#messages)). Off, texts stay as they came.
- `[messages] publish_channels` (default `targets`): only the messages of channels that are a
  target are published and kept; on the *Public* channel, whose key is in the firmware, most
  messages are strangers'. `all` publishes every channel
  ([configuration.md](docs/configuration.md#messages)).
- `[contacts] heard_nodes` (default `keys`): of the nodes heard but not added, other people's
  radios, only their keys and types are published and kept, no names, times or signal, also in
  the history and in the select *Add heard node*; `off` nothing but the keys of look-alikes,
  `full` everything ([configuration.md](docs/configuration.md#contacts)).
- [`docs/threat-model.md`](docs/threat-model.md): the assets, the actors, seven trust boundaries
  and what stands in the way at each; design §7 is now its summary, and every decision record
  names the boundaries it touches. [ADR 0029](docs/decisions/0029-what-a-contact-is-trusted-with.md)
  states what a contact of the radio is trusted with, design §11.1 the choices that had no record.
- [`docs/architecture.md`](docs/architecture.md), the short way in; the observer, Home Assistant
  and telemetry have design documents of their own, telemetry with state and sequence diagrams
  ([design §6](docs/design.md#6-detailed-design) lists where each section went).
- [`docs/privacy.md`](docs/privacy.md): what the gateway keeps of the household and of other
  people, where, for how long and how to switch it off; a *Privacy* section in the README.
- `[telemetry] ask` (default `household`): only the companions the household included (the switch
  *Telemetry*, `contacts telemetry KEY on`) and the contact targets and command senders are
  asked; a new contact is not asked until included, and the first start holds nothing. `all` asks
  every companion not excluded. The inclusions are kept in `telemetry-excluded.json` beside the
  exclusions ([configuration.md](docs/configuration.md#telemetry)).
- `[homeassistant] controls` (default `true`): with `false`, Home Assistant shows the controls
  that change the radio or the telemetry unavailable (*Add heard node*, *Add contact*, *Show
  hidden contacts*, each contact's *Remove from radio* and *Telemetry*), so no user of it can
  operate them; MQTT and the command line keep working.
- `[homeassistant] hidden_targets`: targets without a notify entity in Home Assistant, such as an
  alarm channel only automations should use.
- `[homeassistant] contact_entity_prefix` (default `mesh`): how the contacts' entity IDs begin,
  for a second gateway.
- The Home Assistant guide: *Shared households* (what every Home Assistant user sees and can do,
  and the settings above), *A second gateway* (one `person` for two trackers), and an automation
  that tells when the gateway or its radio has been away for five minutes
  ([home-assistant.md](docs/home-assistant.md#shared-households)).
- `name_taken` in the `nodes` document (each entry, and the keys at the top) and in the `node`
  event: the node's name, as a person reads it (NFKC, case folded, Cyrillic and Greek letters that
  look Latin as those), is a contact's, the gateway's or another heard node's
  ([mqtt-api.md](docs/mqtt-api.md#nodes-heard-nodes)).
- `[mqtt] password_file`: the broker password in a file of its own instead of `password`, so the
  configuration, `config answers`, backups and screenshots of it carry only its path; a systemd
  credential named like the file (`LoadCredential=`) is read instead, so the file may be root's
  alone. `config render --password-file <path>` writes the answer `mqtt.password` there
  ([configuration.md](docs/configuration.md#mqtt), [deployment.md](docs/deployment.md#4-operations)).
- `[messages] confirm_nonce` (default `false`): direct messages end with ` #` and 8 random hex
  digits, the same on every attempt, so that their acknowledgement, a hash of the text, cannot be
  computed by a stranger who guesses a fixed text; direct texts are then limited to 150 bytes,
  and the events and the history carry the text as sent
  ([configuration.md](docs/configuration.md#messages)).
- `suspect` in `delivery` events: `true` in a `confirmed` one whose round trip was shorter than
  the message's path through repeaters allows, as a forger beside the gateway's radio answers;
  the log warns, the dashboard marks it and `send --wait` exits 1
  ([mqtt-api.md](docs/mqtt-api.md#what-confirmed-proves)).
- `health` in the `state` document and the problem sensor *Gateway degraded*: whether the
  history works, the state file and the exclusions from telemetry are written, how many bugs the
  gateway caught in the last hour, how long its event loop was held up, how many events were
  dropped while the broker was away, and the free disk space; `degraded` while one is not as it
  should be, which `systemctl status` and the dashboard show too
  ([mqtt-api.md](docs/mqtt-api.md#state-state), what to do:
  [deployment.md](docs/deployment.md#5-troubleshooting)).
- A warning at the start and in `check-config` when `[diagnostics] log_level` is `debug`, which
  puts texts, positions and keys into the journal.
- `[messages] alert_targets`: the targets whose messages leave before the others; an alert also
  goes between two attempts of a message in flight, which continues after it. A request chooses
  by its target, so a second target for the same recipient gives a client both
  ([configuration.md](docs/configuration.md#messages)).
- `manage_reason` in the `contacts` index, and as an attribute of *Contacts* in Home Assistant:
  why requests to add or remove contacts are refused now (`management_off`, `no_radio`,
  `untested_firmware`), `null` while they are taken; `contacts list` says it after the lists. After
  a firmware update of the radio, Home Assistant's controls turn unavailable until a version of
  the gateway tested with that firmware is installed: this says why
  ([mqtt-api.md](docs/mqtt-api.md#contacts-contacts-and-contactskey),
  [deployment.md](docs/deployment.md#5-troubleshooting)).
- `disabled` as the state of a setting in the `settings` document, apart from `unsupported`: the
  radio answered that the command is compiled out of its firmware. Like an unsupported one, it is
  not written to that firmware again; `probe` and the installer's plan name it.
- The installer installs `unattended-upgrades` in the container, which installs Debian's
  security and point-release updates every day; `--update` installs it in an older
  installation. It limits the journal to 100 MB, empties the package cache after installing,
  refuses a radio that another container of the host already passes through, and its final
  message names how the broker connection is secured (TLS or not, the user name or none) and, for
  a radio over TCP, that the radio is reached without authentication
  ([deployment.md](docs/deployment.md#what-the-script-does)).
- A release's unit names its version in its second line, which tells after a rollback which
  version it came with.
- Commands for an installation's life ([design.md](docs/design.md#69-command-line),
  [deployment.md](docs/deployment.md#4-operations)): `status` shows what the running gateway
  reports (its radio, clock, airtime, queue, telemetry, health and contacts; `--json` for scripts)
  and exits with 1 while it is offline or degraded; `doctor` checks the configuration, the broker
  (login, TLS, clients without a user name), the running gateway and the host (free space,
  automatic updates); `backup FILE` writes the configuration and the state into an archive while
  the service runs, without the broker password and the code secrets unless `--with-secrets`;
  `retire --yes` removes the gateway from Home Assistant and clears its retained documents before
  its container goes;
  `history export` prints the history's messages, positions or readings as JSON lines or CSV.
- Codes for commands ([configuration.md](docs/configuration.md#commands)): a sender with a code
  secret in `[commands] codes_file` ends each command with the 6-digit code of an authenticator
  app (TOTP, RFC 6238), which the gateway accepts once, for its clock's 30 seconds and those before
  and after. The code authenticates the text, so neither a host posing as a radio over TCP nor a
  node sharing the sender's key prefix can command without the secret.
  `meshcore-home-gateway commands enrol KEY` writes a new secret and prints it as an `otpauth://`
  line for the app. New rejection reasons `code_missing`, `code_invalid` and `code_reused`
  ([mqtt-api.md](docs/mqtt-api.md#commands-command)); senders without a secret keep the rules.

- `[mqtt] protocol = "5"` (default `"3.1.1"`): the gateway connects with MQTT 5. Its messages
  carry the user properties `gateway`, `version` and `published_at`, its `delivery`, `received`
  and `command` events an expiry (`queue_ttl_s`, for commands `max_age_s`), and the delivery
  events of a send request that request's correlation data; response topics are ignored
  ([mqtt-api.md](docs/mqtt-api.md#mqtt-5)). Home Assistant connects with MQTT 5 by default.
- `prefix` and `suffix` of a target ([configuration.md](docs/configuration.md#targetsalias)):
  text put before and after every message to it, such as `"Shed: "`; they count toward the
  radio's limit and stay whole when a text is cut. The installer keeps them on `--reconfigure`.
- `[commands] reply` (default `"none"`): `"accepted"` answers the sender of a published command
  by direct message with `ok: <word>`, `"all"` also a command refused after the sender checks
  with `rejected: <reason>`; a sender the checks did not identify gets no answer
  ([configuration.md](docs/configuration.md#commands)).
- A Home Assistant script that sends a message to a contact target and waits for its final
  delivery event, and an automation that escalates when it was not confirmed
  ([home-assistant.md](docs/home-assistant.md#examples)).
- `[telemetry] ask_types` (default `["chat"]`): `["chat", "sensor"]` also asks the household's
  sensors (MeshCore's sensor firmware) for battery, readings and position, as companions are
  asked, with the same switch, state, exclusions and inclusions. A sensor answers only a radio
  in its access list: `setperm <the gateway radio's key> 1` on the sensor
  ([companions.md](docs/companions.md#sensors)).
- `contrib/mqtt2prometheus`: configurations for the exporter mqtt2prometheus, which serves the
  gateway's `state` and `stats` and the contacts' documents to Prometheus without a listener in
  the gateway ([README](contrib/mqtt2prometheus/README.md)).
- `make firmware-play` for contributors: the hardware checklist's household on the firmware's
  simulated air, a local broker and the gateway, for exploring by hand until Ctrl-C
  ([testing.md](docs/testing.md#tests-against-the-real-firmware)).
- The MQTT API for machines: `docs/mqtt-api.asyncapi.yaml`, an AsyncAPI 3.1 document of every
  topic the gateway publishes and reads, with QoS, retain flag and parameters, and the keys and
  values of each document, generated from the interface snapshot so that it follows the code.
  Each release attaches the document of its version, `meshcore-home-gateway-X.Y.Z.asyncapi.yaml`,
  listed in `SHA256SUMS` ([mqtt-api.md](docs/mqtt-api.md)).
- `[homie] enabled`: the radio's contacts as a device of the Homie convention 4.0.0, which openHAB
  and the other Homie controllers discover without configuration: a node per contact (at most
  `[homie] contacts`, 50) with battery, position, last heard and telemetry state, and for
  companions a field to send a text, fed by the same documents as Home Assistant. Off by default;
  the device has a connection of its own, with `$state` as its last will, and the broker's ACL
  needs `homie/meshcore-<node_id>/#` for the gateway's user
  ([mqtt-api.md](docs/mqtt-api.md#homie-homiehomie_device)).
- The dashboard's *Contacts* view has a card *Telemetry and removal* with each contact's switch
  *Telemetry* and button *Remove from radio*, for household users who open no device page; the
  last delivery step and the last contact event show their reason as a text, a reason without
  one as its code ([home-assistant.md](docs/home-assistant.md#dashboard)).
- Documentation: the four USB release builds of MeshCore 1.18.0 that have no USB interface, among
  them the T-Echo Lite's with display, and what the gateway reports for them; the T-Echo Lite's
  `non_shell` USB build, which works but never draws on the e-paper (platform notes,
  troubleshooting).

### Changed

- **Breaking:** a radio over TCP is a configuration error until `[radio] tcp_unauthenticated =
  true` accepts it: whoever reaches the TCP interface controls the radio, and the release
  firmware hands that client the radio's private key, which decrypts every direct message of the
  radio, also those recorded from the air before. Use USB, or put the radio in a network that
  only the gateway reaches and add the setting. The version before does not know the setting, so
  update right after adding it; `--reconfigure` asks for it.
- **Breaking:** commands (`[commands] senders`) over a broker connection without a user name,
  or without TLS to a broker beyond the gateway's host or link, are a configuration error until
  `[mqtt] insecure = true` accepts it: any client that reaches the broker, or reads the password
  on the network, could publish command events. Add credentials and TLS, or the setting, before
  updating: the version before does not know the setting, so update right after adding it (the
  installer's `--update` keeps the installed version while the configuration does not pass).
- **Breaking:** the default MQTT client id gets a random part per start,
  `meshcore-home-gateway-<node_id>-<8 hex digits>`: a broker drops a client when another
  connects with its id, and the fixed one could be read off the topics. A broker ACL or
  `clientid_prefixes` that names the id can use the prefix `meshcore-home-gateway-`; set
  `[mqtt] client_id` to keep a fixed one.
- **Breaking:** only the messages of the channels that are a target are published and kept in
  the history (`[messages] publish_channels = "targets"`): the neighbours' chatter on the
  *Public* channel no longer reaches the bus, Home Assistant or the history. Set
  `publish_channels = "all"` after the update to keep every channel; the version before does not
  know the setting.
- **Breaking:** of the nodes heard but not added, other people's radios, only their keys and
  types are published and kept (`[contacts] heard_nodes = "keys"`): no names, times or signal in
  `nodes`, the `node` events, the history or the select *Add heard node*. Set
  `heard_nodes = "full"` after the update to keep them.
- **Breaking:** telemetry asks only the companions the household included, and the contact
  targets and command senders (`[telemetry] ask = "household"`): after the update no other
  companion is asked until it is included with its switch *Telemetry* or
  `contacts telemetry KEY on`. Set `ask = "all"` after the update to keep asking every companion
  that is not excluded.
- The select *Add heard node* (and the dashboard's table of the nodes heard) marks a node with a
  taken name ` (name taken)`; a contact whose name the gateway's device or a contact added before
  has gets a device named with its key's first 8 digits, such as *Bob (b0b0b0b0)*.
- The clock of the radio is read also without `set_clock`, to show its offset.
- The service starts after `time-sync.target` where a service provides it (`systemd-timesyncd`,
  `chrony`): the radio's clock is set from the host's.
- The installer asks for TLS in the default setup too, and an empty user name must be
  confirmed; with commands over a connection without either, it asks to accept that
  (`mqtt.insecure`), or the commands are left out ([deployment.md](docs/deployment.md)).
- The installer says what a radio over TCP exposes and asks to accept it
  (`radio.tcp_unauthenticated`), or offers the radios again; `check-config` calls the TCP radio
  unauthenticated in its summary.
- The traceback of a bug that a part of the gateway catches is logged at most once a minute per
  place, with how many came since, instead of with every event that meets it.
- The hourly purge of the history runs in a thread on a connection of its own; the event loop
  serves the radio meanwhile, and what is written in the meantime follows the purge
  ([ADR 0016](docs/decisions/0016-history-in-a-local-sqlite-database.md)).
- A warning when the event loop was held up for a second or more: the host gives the container
  no CPU, or its disk is slow (a backup, swapping).
- `state.json` is read once and held in memory as one store for every part of the gateway, and
  written whole at the status tick (every 30 s) and at the stop, so a table read costs one write
  instead of one per part; what a crash must not lose is written at once: the newest command time
  per sender, the kept documents and advert checks, the telemetry schedule after a flood and the
  radio profile's attempts ([design.md](docs/design.md#52-concurrency)).
- The slugs of the entity IDs of contacts that left the radio's table are kept for 90 days and
  at most 1 000, the newest; the radio profile's memory for the current radio and the two saved
  before it. Both grew with every contact and radio there ever was.
- A stop keeps the outgoing queue in `state.json` and the next start sends it: each message is
  `queued` again with its `id`, or gets the final event it would have had meanwhile. Before, a
  stop or restart, also an update or a reconfiguration by the installer, dropped the queued
  messages without a final event. A message whose acknowledgement is awaited gets it for up to a
  minute (the unit's `TimeoutStopSec` is 90 s instead of 20 s); one that needs another attempt
  continues after the start with the next one and the same timestamp
  ([ADR 0028](docs/decisions/0028-outgoing-queue-kept-across-restarts.md)).
- The airtime budget's level is kept across restarts: a start takes it back, refilled for the time
  stopped, but at least what a long direct message needs, so that the first alert after a restart
  goes out at once. Before, every start began with a full burst, so a crash loop could spend a
  burst per restart ([ADR 0008](docs/decisions/0008-outbound-safety-targets-airtime-budget-deduplication.md)).
- The unit no longer gives up after 20 failed starts in 10 minutes, after which only
  `systemctl reset-failed` started the service again: each automatic restart waits longer, from
  5 s up to 5 minutes, and a start by hand begins at 5 s again. The service may use 192 MB of
  memory (`MemoryMax=`), and its system call filter also refuses the obsolete calls. These need
  systemd 254 or newer (Debian 13 has 257); an older systemd ignores them with a warning
  ([deployment.md](docs/deployment.md#4-operations)).
- The warning at every connect to firmware the gateway is not tested with names what it switches
  off (the radio profile's writes and contact requests) and comes also with
  `radio.profile.manage = "observe"`.
- `make lock` writes the lock files for Linux alone and in the form Dependabot writes, so that its
  pull requests change versions and hashes only; `requirements/release.txt` (the release build)
  and `requirements/audit.txt` (`make audit`) are new lock files, and `make lock UPGRADE=` writes
  the files again with the versions they pin.
- A translation is read by a second speaker of the language before it is merged, and the texts
  that warn of a risk, say how a connection is secured or ask for a secret tell their translators
  so ([translations.md](docs/translations.md#review-of-a-translation)).
- Property tests (Hypothesis, a new development tool) feed made-up frames, packets, links,
  catalogs and configurations to the parsers that read them; a test that hangs prints where it
  stands after 5 minutes. The code names the records and design sections that hold its rules
  instead of the numbers of working documents that are not in the repository, and a test keeps
  each such reference resolving.
- For developers: the application reaches the radio and the bus through one module of ports
  (`meshcore_home_gateway.ports`), and a test keeps it from importing the companion session, the
  transports or the MQTT client. The bridge's outbox, received messages, announcements to Home
  Assistant and state document are modules of their own, and one module (`wiring.py`) puts the
  service together and lists who hears of what
  ([ADR 0007](docs/decisions/0007-hexagonal-architecture-with-an-asyncio-core.md)). Their log
  lines carry the new modules' names, such as `meshcore_home_gateway.outbox` for the deliveries.
  The command line is a package with a module per group of commands
  ([development.md](docs/development.md#layout)).

### Fixed

- A stall of the host longer than a radio command's timeout (5 s), such as a backup of the
  Proxmox host, ended the radio session although the radio's answer had come meanwhile, and the
  gateway reconnected; it now takes the answer.
- A state file moved aside as unreadable, or replaced while the service ran, lost the sections
  written only when they change (the contact devices and their slugs, the components, the kept
  documents) until they changed again, days later; a restart meanwhile announced the devices
  afresh. Every write now carries every section.
- A configuration that `config render` writes, as the installer does, shows a line or paragraph
  separator, a bidirectional control or a zero-width character in a value as an escape
  (`\u2028`), which TOML reads as before but an editor no longer hides.

### Security

- A release candidate or a release is published at the earliest a day after its version reached
  `main`, so that a merged change can still be stopped before it is signed and published for
  good; pre-releases go out at once ([development.md](docs/development.md#release)).
- The installer published with a release carries the SHA-256 of that release's zipapp and unit
  and installs only those files: whoever could replace them in the release could replace its
  `SHA256SUMS` too, but not the installer's attestation, so verifying the installer now verifies
  the program it installs. `--release` with another version checks against that release's
  `SHA256SUMS` alone. The README and the guide put the verified installation first
  ([deployment.md](docs/deployment.md#install)).
- The installer keeps the broker password in `/etc/meshcore-home-gateway/mqtt-password` (0640
  `root:meshcore-home-gateway`) instead of the configuration, and `--reconfigure` moves a
  password that is still in the configuration there: `config answers`, which the
  reconfiguration reads through `pct exec`, then prints only the path.
- The documentation says what `confirmed` proves: that a packet with the message's
  acknowledgement code arrived, which MeshCore sends in the clear and anyone who knows or guesses
  the text computes, so a stranger can confirm an alert nobody received and stop its retries.
  For alerts it recommends `confirm_nonce` and an answer from the recipient
  ([mqtt-api.md](docs/mqtt-api.md#what-confirmed-proves), [protocol.md](docs/protocol.md),
  [design §7.4](docs/design.md#74-residual-risks)).
- The documentation says what the TCP interface exposes, as verified in the firmware: the
  release build exports and imports the radio's private key to and from any client, MeshCore's
  direct messages have no forward secrecy, and a client can send any packet or move the radio
  off the mesh's frequency; with how to isolate such a radio and what to do after a takeover
  ([configuration.md](docs/configuration.md#radio),
  [design §7.2](docs/design.md#72-threats-and-mitigations), [protocol.md](docs/protocol.md)).
- By default the gateway keeps less of other people: it publishes only the messages of the
  channels the household chose as targets, not the neighbours' chatter on the *Public* channel;
  it keeps of other people's radios their keys and types only; and it asks only the companions
  the household includes for their telemetry, so adding a neighbour's node to exchange messages
  no longer starts tracking it when its companion allows everyone. The **Breaking:** entries
  under *Changed* name the settings that keep the old behaviour.
- A contact or a channel that floods messages no longer fills the bus, the history and Home
  Assistant's recorder: beyond a burst of 10 direct messages of one sender, one every 2 seconds
  is published, beyond 20 on one channel, one a second; the others are still judged as commands
  (an accepted command always goes out), and the log counts them at most once a minute
  ([mqtt-api.md](docs/mqtt-api.md#received-messages-received)). The radio's own duty cycle, which
  acknowledging such messages spends, stays out of the gateway's reach
  ([design §7.4](docs/design.md#74-residual-risks)).
- Malformed pushes from the radio are logged at most once a minute, with their count, instead of
  one warning each; 20 in a row end the session, which the reconnect resynchronises.
- The `delivery` event of a refused send request echoes at most 64 characters of the alias, which
  the sender chose with the topic.
- A flood of adverts with invented keys, which any board in range can send (a key costs
  microseconds), stays bounded
  ([design §7.2](docs/design.md#72-threats-and-mitigations)). The heard nodes keep those heard
  again (a newer advert, or a former contact) longest, so the flood no longer pushes out the
  nodes the household knows from the `nodes` document and the *Add heard node* select. While only
  heard nodes change, the `nodes` document goes out at most every 30 seconds instead of with
  every advert (up to 15 KiB each); it still goes out at once when a contact joins or leaves the
  table. On firmware 1.12 and newer a stranger's advert no longer makes the gateway read the
  radio's whole contact table, which kept the radio busy listing it and, over TCP, made it drop
  pushes. The history keeps when a node was last heard only for the contacts and the heard nodes
  the gateway lists, and for 7 days instead of 30, as
  [ADR 0016](docs/decisions/0016-history-in-a-local-sqlite-database.md) says, instead of a row
  for every key ever heard ([configuration.md](docs/configuration.md#history)).
- `set_clock` no longer writes a host clock that is not plausible to the radio, which cannot be
  set back and would keep a wrong time (a typo of the year, a dead clock battery of the host, a
  forged time server): not one before the gateway's release or more than ten years after it, and
  not one more than `set_clock_max_days` ahead of a radio clock that was set. A radio clock from
  before the release was never set and is written as before. A warning says why the clock was
  left behind ([design §6.1](docs/design.md#61-radio-session)).
- At start and in `check-config` the gateway warns when it logs in to the broker without a user
  name, or without TLS to a broker beyond its host or link.
- Birth messages on Home Assistant's status topic no longer postpone the gateway's announcement:
  one already due is kept, and announcements after births and discovery clears come at most
  every 30 seconds. More than 5 births in a minute are logged with the topic
  ([home-assistant.md](docs/home-assistant.md#how-discovery-behaves)).
- What another broker client writes on the gateway's retained topics, a forged position for a
  presence automation for example, or an empty message that makes a contact's entities unknown,
  is undone: the gateway publishes its own payload again, or clears a topic where it has
  published nothing in this run, at once and then at most every 10 seconds per topic, and the log
  names the topic. The log also says when the gateway cannot read its own topics: a broker
  refused a subscription, or its `online` did not come back within 10 seconds (Mosquitto's
  `acl_file` grants every subscription)
  ([mqtt-api.md](docs/mqtt-api.md#securing-the-broker),
  [ADR 0015](docs/decisions/0015-provider-neutral-documents-on-the-bus.md)).
- A release is built in an environment of the build tools alone, built again on a runner of
  another architecture (arm64) and compared byte for byte before it is attested and published
  ([development.md](docs/development.md#release)). CI looks every locked tool up in the Python
  Packaging Advisory Database (`make audit`), and the test environment of Home Assistant no longer
  holds versions with known vulnerabilities (Pillow, certifi, uv). SECURITY.md lists how the
  repository and the releases are protected.

## [1.1.0a4] - 2026-10-31

A pre-release of 1.1.0, with two slices: the texts of the command line, the Proxmox installer
and the names in Home Assistant come from translation catalogs, and `meshcore-home-gateway
dashboard` writes a first Home Assistant dashboard for the gateway, its texts in the same
catalogs. No language but English ships yet: a language comes as a contribution of its catalog
files ([translations.md](docs/translations.md#adding-a-language)), German first. Machine
interfaces stay the same in every language. Also new: tests against MeshCore's real firmware. If
you use the guide's *Last mesh message* card, paste it again (*Fixed*). The hardware checklist
was not run for it.

### Added

- Tests against the real firmware (`make firmware-test`, a CI job;
  [ADR 0026](docs/decisions/0026-gateway-tested-against-the-real-firmware-built-natively.md)):
  MeshCore's companion and repeater firmware of the pinned release (1.18.0), fetched by tag and
  checked against its commit, built for Linux unchanged and run on a simulated LoRa air with the
  EU/UK Narrow preset; the gateway's probe reads a companion through its serial transport.
  Scenarios of the hardware checklist's steps 29, 30, 33, 34, 35 and 39, and parts of steps 41
  and 43 (the check for positions in adverts), run the gateway's service against it, with the
  companion's phone app played on the gateway's own codec
  ([testing.md](docs/testing.md#steps-2945-on-the-simulated-air) lists what they show).
  `make check` still needs neither a compiler nor network.
- `[homeassistant] language` (default `en`, so far the only choice): the language of the entity,
  device and model names the gateway sends to Home Assistant, also of the default device name
  `MeshCore radio` and of the dashboard
  ([configuration.md](docs/configuration.md#homeassistant)). Entity IDs, event types, options,
  attributes and units stay the same in every language; a change renames only the display names
  at the next start, and names you changed stay
  ([home-assistant.md](docs/home-assistant.md#language-of-the-names)).
- The command line follows the language of its environment (`LANGUAGE`, `LC_ALL`, `LC_MESSAGES`,
  `LANG`; [configuration.md](docs/configuration.md#language-of-the-command-line)): help, errors,
  warnings, `check-config` and the `probe` report. Machine output (`--list`, `--json`, `listen`,
  `send --wait`, the results of `contacts add`, `remove` and `telemetry` with `--wait`,
  `contacts list`, `contacts link`, `config answers`, `--version`), `run` and the service's log
  stay English.
- The Proxmox installer writes `[homeassistant] language` for a new installation: `en`, or the
  value of the answers file; a reconfiguration keeps the configured one, and a version before
  1.1.0a4, which lacks the setting, gets it only from the answers file. Once the gateway offers
  languages besides English, the installer asks for its own language first (the default from
  your session), shows its dialogs, buttons and error boxes in it, passes it to the program,
  whose messages its log then quotes in that language, and makes it the default of
  `[homeassistant] language` for a new installation, which the advanced setup also asks. It reads
  the language's pack from where the script comes from (its release, the checkout next to it,
  else `main`) into memory, checks it against a digest the script carries, and continues in
  English when the pack cannot be loaded.
- `meshcore-home-gateway dashboard`: writes a Home Assistant dashboard for this gateway as YAML
  (for the raw configuration editor or a YAML-mode dashboard): the gateway's status and its
  radio's health, the last message and delivery with a form to write one, the contacts, the last
  contact event and the heard nodes, and a map with the contacts' traces. English; its texts are
  in the translation catalog. `--state-dir` names the service's state, from which it takes the
  contacts on the map.
- docs/home-assistant.md *Dashboard*: installing it, the script *Mesh message* for the form, and
  when to make it again.
- [docs/translations.md](docs/translations.md): the rules for translators and how to add a
  language. [ADR 0027](docs/decisions/0027-message-catalogs-compiled-when-loaded.md): the
  message catalogs are compiled when they are loaded, in the zipapp, the wheel and a checkout
  alike; it amends ADR 0019.

### Changed

- `check-config` writes "1 sender" or "2 senders" instead of "sender(s)", and names the language
  of the names in Home Assistant.

### Fixed

- The *Last mesh message* card in docs/home-assistant.md (*First steps*) now also replaces line
  breaks in the sender's name: a contact's name is chosen by its owner, and with a blank line in
  it the card's text after that line could load an image from the internet. Paste the card
  again if you use it.

## [1.1.0a3] - 2026-10-31

A pre-release of 1.1.0, the third of the three telemetry slices: the gateway checks whether the
household's companions send their position in their adverts, and the guide shows their traces on
a map. After the update, press *Advert* once on each companion within range of the gateway's
radio (the button's advert crosses no repeater), or send a flood advert from its app, so that the
gateway can check it. The hardware checklist was not run for it.

### Added

- The check for positions in adverts: `contacts/<key>` gains `advert_carries_position` and
  `advert_checked_at`. For a companion, `advert_carries_position` says whether its newest advert
  carries its position (also 0, 0 from a companion that never had one), which everyone in range
  can read, as the gateway checked it; while the gateway has not checked its newest advert, the
  last check or, if the radio's record holds a position from an earlier advert, `true`; `null`
  for repeaters, room servers and sensors. `advert_checked_at` is the checked advert's time
  (`null` before a check). The gateway reads the advert in the radio's packet log once the radio
  has accepted it, also the advert of a node it adds afterwards, and sends nothing. The last
  check of each companion is kept in `state.json`, without a position. The `contacts` index gains
  `advert_carries_position` (the first 16 companions not excluded from telemetry for which it is
  `true`) and `advert_carries_position_total`.
- The event `position_in_advert` on `contact` when a companion that is not excluded from
  telemetry starts to send its position in its adverts, is added after the gateway heard its
  newest advert carrying it (in the same run of the gateway), or is included in telemetry again
  while its adverts do. Never a position. The event entity *Contact* lists it.
- *Position in adverts* (`binary_sensor.mesh_<name>_advert_position`, problem) on every
  companion's device.
- docs/home-assistant.md: a map card that draws a companion's trace from Home Assistant's
  history, what a trace shows across expiry and restarts, and an automation that tells the
  household when a handheld shares its position.
- [ADR 0025](docs/decisions/0025-positions-in-adverts-checked-from-the-packet-log.md): positions
  in adverts are checked from the radio's packet log; until the newest advert is checked, the
  radio's record decides, erring to warn. It amends ADR 0018.

### Changed

- *Companion position in adverts* on the gateway's device follows the check: on while a
  companion not excluded from telemetry has `advert_carries_position` `true`, also when it sends
  0, 0; its attributes `contacts` and `total` follow. It was on while the radio's record of any
  companion held a position, also long after the companion stopped sharing, and off for one that
  sends 0, 0 because it never had a position. `advert_position` keeps its meaning (the radio's
  record holds a position from one of the contact's adverts); the documentation now says so.
- A position from adverts is shown only while the radio's record holds one and the contact's last
  checked advert, if any, carried one: once a checked advert carries none (or 0, 0), its tracker
  turns `unavailable` unless telemetry gives a position, also after an exclusion and a restart (a
  crash included). A checked advert with a position brings it back. Until the gateway has checked
  one (after the update), and for repeaters, room servers and sensors, which it does not check,
  the record decides: an old position of a companion stays until the *Advert* asked for above. A
  record without a position now drops an advert position of every contact, also one never
  checked, repeaters included. Before, the tracker kept the last position the companion ever
  shared. A position in an advert can be one the companion saved long ago: the advert does not
  say when the fix was taken.

### Fixed

- While the radio's receive delay is 0 (its default), hops, SNR and RSSI of an advert come only
  from the log directly before the radio's report of it, also when the gateway reads the report
  more than 10 s after the log; for a contact, only when that log is newer than the record the
  gateway read; for a node the radio does not hold, only when it has the advert's time. An advert
  without such a log has none (`null`), as one that was not logged: before, any log of its key
  within 10 s gave them, such as a later copy of an older advert or a forged one. With a receive
  delay above 0, or one the radio does not report, a log of its key within 10 s gives them, as
  before.

## [1.1.0a2] - 2026-10-30

A pre-release of 1.1.0, the second of the three telemetry slices: the household's handhelds
report their battery and sensors to Home Assistant, their telemetry expires when they stop
answering, a contact can be excluded, and telemetry is on by default. The hardware checklist was
not run for it.

### Added

- Readings of each companion in `contacts/<key>`: `battery_v`, `mcu_temperature_c`, `readings`
  (keys `ch<channel>_<type>[_<n>][_<unit>]`, such as `ch2_temperature_c`; luminosity has no
  unit, `ch1_luminosity`, because the T1000-E sends 0–100 % in it) and `readings_at`;
  `telemetry_state` (`waiting`, `answering`, `no_position`, `away`, `no_answer`, `no_path`,
  `look_alike`, `excluded`, `off`), `telemetry_current`, `position_current` and
  `telemetry_excluded`. In Home Assistant, on the contact's device: *Battery* (V),
  *MCU temperature*, a sensor per reading (`sensor.mesh_<name>_ch2_temperature`, …),
  *Telemetry state* and the switch *Telemetry*.
- Excluding a contact from telemetry: the switch, `contacts/<key>/telemetry` (`on`/`off`, or JSON
  with `id` and `"forget": true`) and `meshcore-home-gateway contacts telemetry KEY on|off
  [--forget]`. `off` is taken at once, also for a contact that is not on the radio yet: the
  gateway stops asking, forgets the contact's current battery, readings and telemetry position,
  and keeps the choice in `telemetry-excluded.json` in its state directory (while that file
  cannot be read, telemetry pauses and no contact gets back its readings or a telemetry position
  from the history); `forget` also deletes the contact's readings and telemetry positions from
  the history. Results on `contact`: `excluded` and `included` with `request: "telemetry"`, the
  reasons `not_saved` and `not_forgotten` (`not_forgotten` first, when both apply), the refusals
  `not_a_companion` and `too_many` (and `rate_limited` for too many telemetry requests); the
  *Contact* event entity has the two new types. The `contacts` index gains `telemetry_excluded`
  (the first 16 keys) and `telemetry_excluded_total`.
- Events on `telemetry`: `unanswered` when a companion that answered within the day leaves two
  requests in a row unanswered, `answered` when it answers again or for the first time; the event
  entity *Telemetry* on the gateway's device. The sensor *Telemetry status* with the attribute
  `reason` (the new `state.telemetry_reason`: `first_start`, `no_radio`, `exclusions_unreadable`,
  `auto_add`, `radio_airtime`); the two telemetry airtime sensors, disabled until enabled.
- The history keeps the readings of every answer (a new table; `[history] readings_days`,
  30 days) and restores the newest at start, unless telemetry is on and its saved schedule knows a
  later answer the history missed; `position_received_at` also comes back after a restart.
- `listen --topic telemetry`.
- The interface snapshot records the device and state classes of the Home Assistant entities.

### Changed

- **`[telemetry] enabled` is `true` by default:** the gateway asks every companion of its radio
  that is not excluded. The first time telemetry runs on an installation, it waits an hour after
  the radio connects (*Telemetry status* `paused`, reason `first_start`, and a warning in the log
  with the number of companions it will ask): exclude every companion that is not the
  household's in that hour. A companion's firmware refuses telemetry to everyone until its owner
  allows it; one set to *Allow All* that has the gateway as a contact answers. A configuration
  copied from the 1.1.0a1 example says `enabled = false`: remove that line to follow the new
  default. To update from 1.0.0 without any request, see *Update* in docs/deployment.md. With a
  broker ACL, give Home Assistant's user `topic write <base_topic>/<node_id>/contacts/+/telemetry`
  ([docs/mqtt-api.md](docs/mqtt-api.md#securing-the-broker)), or the switch *Telemetry* does
  nothing.
- `state.telemetry` is `paused`, with the reason `no_radio`, while the radio is away (it stayed
  `on`); the state document follows each change of `state.telemetry` at once. It reads `on` again
  as soon as the radio is back, before the companions answer: the example in
  docs/home-assistant.md of a person leaving home waits for 10 minutes of `on`.
- A contact's tracker turns `unavailable` while its telemetry position is not current: after two
  unanswered requests in a row, after an hour (three of its intervals, if longer) without an
  answer, or an hour after the last answer with a position
  ([ADR 0024](docs/decisions/0024-telemetry-values-in-home-assistant-expire.md)). A `person`
  then follows its other trackers or turns `unknown` (docs/home-assistant.md lists which
  presence triggers fire). Positions from adverts are unchanged. This holds after a restart
  without the radio too: `state.json` keeps the last document of each companion whose answers
  are current, with its position and readings, also with the history off.
- A companion the radio's table adds again, within a day of its removal, is asked within a
  minute like a new one, and its first answer raises `answered`; it no longer gets back the
  schedule it had.
- A downgrade to 1.1.0a1 asks excluded contacts while it runs (it leaves their file alone),
  removes the four new gateway entities (Home Assistant then removes and restores the gateway's
  device once) and leaves a removed contact's *Telemetry* switch behind (delete it under
  *Settings → Entities*). Its history keeps working; the readings wait there, unpurged, until a
  later version runs again.

### Fixed

- A contact target or command sender that the radio holds with a position but without an advert
  time (written by another client of the radio, such as a phone app) gets its device at once; it
  waited for its first advert.
- Home Assistant no longer logs template errors when a contact leaves the radio: *Last heard*,
  *Hops*, *SNR* and the tracker's attributes read the empty message that clears the contact's
  document as unknown.

## [1.1.0a1] - 2026-10-30

A pre-release of 1.1.0, the first of the three telemetry slices: the gateway asks the household's
companions for their telemetry and puts their positions on the map. The hardware checklist was not
run for it; 1.1.0 follows its telemetry steps.

### Added

- Telemetry from the radio's companions ([ADR 0018](docs/decisions/0018-telemetry-pulled-from-the-households-companions.md),
  `[telemetry] enabled`, **off by default** for now): the gateway asks each companion (chat
  contact) of the radio for its battery, readings and position with `SEND_TELEMETRY_REQ`, one at
  a time and after the messages, and takes an answer only for the contact asked. Direct only: a
  companion without a path is flooded only when it was heard within 30 minutes when the flood is
  planned, at most 4 floods an hour; the gateway never resets or writes a path for it. Within
  18 s an hour of the gateway's own transmit time and an estimated 90 s an hour of mesh airtime,
  both starting empty at every start; about every 15 minutes at rest and 90 seconds while moving
  for a neighbour, once an hour without a position, backing off for one that does not answer.
  Positions go to `contacts/<key>` and the contact's tracker, with the new `position_accuracy_m`
  (15) and `position_received_at`; `state.telemetry`, `telemetry_airtime_1h_s` and
  `telemetry_mesh_airtime_1h_s`. A guide for setting up the companions:
  [docs/companions.md](docs/companions.md). **No contact can be excluded yet** (it follows with
  the next release, which turns telemetry on by default): switched on, it asks every chat contact.

### Changed

- `contacts/<key>.heard_via` can be `telemetry`: a companion heard only by its telemetry answers
  moves `heard_at` (and *Last heard*) at most once an hour, and `hops`, `snr_db` and `rssi_dbm`
  stay those of its last advert or message. `position_at` is when the position last changed. A
  contact's tracker carries `gps_accuracy` 15 for a position from telemetry, so a companion up to
  15 m outside a zone counts as inside.
- After a path reset (a message's flood fallback) the gateway's copy of the contact table and
  `contacts/<key>.path_known` show it at once, so the next message to that contact is budgeted
  as the flood it will be.

### Fixed

- The history's position cap (100 000) no longer removes a contact's newest position, which only
  `positions_days` removes: a companion at rest kept a single position, and lost it to the
  positions of a moving one.

## [1.0.0] - 2026-10-30

The first stable release. It ships the program of 1.0.0rc1, run on hardware with a LilyGo T-Echo
Lite on companion firmware 1.18.0 over USB, in a Proxmox container, with Home Assistant 2026.10.
From now on the four public interfaces follow Semantic Versioning, kept by the compatibility
policy and its snapshot of the code: an incompatible change raises the major version, a feature
the minor version, a fix the patch version. Releases are tagged by CI from the version a pull
request writes.

### Added

- The compatibility policy ([docs/development.md](docs/development.md#compatibility),
  [ADR 0023](docs/decisions/0023-public-interfaces-kept-by-a-snapshot.md)): what each public
  interface keeps within a major version, what is compatible and what is breaking. Home Assistant
  discovery is the fourth public interface: unique IDs, default entity IDs, platforms, units,
  event types, options and attribute keys (names, icons and categories are not). Abbreviated
  options, texts for people and log messages are not interface; raising a platform floor is
  breaking.
- A guard for it: `tests/public_interface.json` records the structure of the four interfaces,
  computed from the code without a radio or a broker; a test fails when the two differ, and
  `make interface` writes it again and lists what changed. The CI job *release plan* (and
  `make release-plan`) compares it with the last release on every change and refuses a removal or
  narrowing without a `**Breaking:**` entry or a `### Removed` section since, and an addition or
  change when the changelog since has no entry or only fixes; a release must contain it. A false
  alarm is waived for one release in `tests/public_interface_waivers.json`.

### Changed

- Releases are tagged by CI ([ADR 0022](docs/decisions/0022-releases-tagged-by-ci-on-main.md)):
  the pull request that finishes an increment writes the next version and its changelog section,
  the CI job *release plan* (and `make release-plan`) refuses one that is not the next (the kind
  of change comes from the changelog: `**Breaking:**` or Removed is major, Added, Changed or
  Deprecated minor, Fixed or Security patch), and after the merge CI tags the commit once its
  checks passed and starts the release workflow on the tag. A release ships the program of its
  release candidate. A run of the release workflow on a tag releases, also when started by hand.

## [1.0.0rc1] - 2026-10-24

The release candidate for 1.0.0: the gateway that has carried messages end to end since its first
version (the MeshCore app on a companion, the mesh, the gateway's radio, MQTT, Home Assistant and
back), with slices 1 to 5 of the mesh observer since. The code is that of 0.1.0a1; only the
version and the rules below changed. 1.0.0 follows once the core steps of the
[hardware checklist](docs/testing.md#hardware-checklist) pass with this candidate. From 1.0.0 on,
the MQTT API, the configuration format and the command line follow Semantic Versioning: an
incompatible change raises the major version, a feature the minor version, a fix the patch
version.

### Changed

- Versioning ([docs/development.md](docs/development.md#release)): every finished increment of a
  feature is a pre-release of the minor version it leads to (`1.1.0a1`, `1.1.0a2`, …); a release
  candidate is what the hardware checklist runs with, and the release follows when it passes.

## [0.1.0a1] - 2026-10-24

The first pre-release: the bridge (messages both ways, commands from allowlisted contacts,
Home Assistant discovery, the Proxmox installer) and slices 1 to 5 of the mesh observer
([design §13](docs/design.md#13-roadmap-the-mesh-observer)): what the radio reports, documents
and a local history, a Home Assistant device for every contact, the managed radio profile and
contact management. Built, signed and attested like a release; the
[hardware checklist](docs/testing.md#hardware-checklist) was not run for it.

### Changed

- `nodes` is published again after every table read; a contact that leaves the table is listed
  as a heard node again while it counts as heard; an older advert no longer replaces a heard
  node's record, in the history either: it keeps the advert time (history schema 2, migrated at
  start). The `contact` event comes after the contact's documents.
- The managed profile does not add a protected contact while another contact has its first
  6 bytes (`protected_contacts.failed`); `check-config` and the service warn about two protected
  keys with one prefix.
- The installer suggests no MQTT user name any more: the dialog's field starts empty, and an
  answers file without `mqtt.username` logs in without one (so `mqtt.password` alone is refused;
  before, both took the user name `meshcore-home-gateway`).
- The Proxmox installer runs straight from its address, like the Proxmox community scripts:
  `bash -c "$(wget -qO- URL)"`. Nothing is stored on the host; the program is downloaded inside
  the new container: from a release, its zipapp and unit, checked against its `SHA256SUMS` (the
  release publishes the installer with its version written in); before the first release, the
  source of `main` (`--ref` for another branch, tag or commit), built there. Run from a clone, it
  installs the clone, as before. Files go into the container through command input, no longer
  through temporary files on the host; when the program is downloaded, the settings are checked in
  the new container. `--release` installs another release, for example to go back to one.
- Settings that would have no effect are configuration errors: `mqtt.password` without
  `mqtt.username`, `radio.device` with `transport = "tcp"`, `radio.host` or `radio.port` with
  `transport = "serial"`. `radio.device` and the TLS files must be absolute paths (the service
  runs in `/`). Node IDs and aliases may not end with `-` or `_` or have two of them in a row
  (Home Assistant would merge their entity IDs). An update refuses such a configuration and keeps
  the running version; fix the named setting, for example with `--reconfigure`.
- The Home Assistant discovery topic, device identifier and unique IDs keep a `-` of
  `mqtt.node_id`, so node IDs that differ only in `-` and `_` are two devices. Entity IDs are
  unchanged; a gateway whose node ID contains `-` appears as a new device.
- The `rejected` and `duplicate` delivery events of send requests refused at once are limited to
  20 per second (bursts of 100); a log warning counts the rest at most once a minute, so a flood
  of bad requests cannot push accepted events out of a subscriber's queue on the broker.
- `make matrix` fails when a Python of `PYTHONS` is missing; the pre-push hook refuses a push
  with uncommitted changes or of a commit that is not checked out; `make check` builds the
  zipapp once; a changed lock file gives a fresh virtual environment.

### Fixed

- The broker login: the installer's dialogs run in the `C.UTF-8` locale (in a locale the host
  lacks, whiptail dropped every non-ASCII character typed, passwords included); the user name
  field starts empty (whiptail added what was typed to the suggested name); the password dialog
  names its user, and `--reconfigure` no longer keeps the old password for a new user name.
- The installer logs in to the broker before it reads the radio and, when the broker refuses,
  shows its answer and offers to enter the broker settings again; the final message shows the
  result. `check-config --broker` does the same login, `check-config` names the user.
- The gateway names the user in a refused login, and logs attempts that no broker answers
  (`cannot reach HOST:PORT: reason`) and connections closed before an answer; they went
  unlogged. `mqtt.host` and `radio.host` must be a host name or IP address: `mqtt://`, a port or
  brackets are refused with a hint.
- The service user could not read a configuration written under a strict umask; the program's
  directory and the configuration's are created readable whatever the host's umask. The final
  message names the program by its path, which `pct exec` needs when the host's `PATH` lacks
  `/usr/local/bin`.
- Commands: an identical copy of a command's packet, also of a rejected one, stays a duplicate
  while it could pass the age check (an hour, or twice `max_age_s`); after `broker_unavailable`
  the sender's timestamp is stored, so a copy is a `replay` also after a restart.
- On stop the gateway releases the radio first and still publishes the messages the radio has
  handed over, also one whose answer is on its way (for up to 2 s); they were lost.
- A direct message is not sent to a look-alike contact that the radio has just added: the gateway
  reads the contact table again before sending, also after waiting for airtime.
- Channel texts accepted before the radio's first connection are limited for its real name when
  they are sent, and deduplicated on the text that is sent.
- Truncated texts no longer end in half a character: flags, joined emoji, skin tones, keycaps,
  letters with their marks and the Thai, Lao and halfwidth kana signs that follow a letter stay
  whole or go before the `...`.
- A serial port whose terminal setup fails is closed again and reported as a connection error;
  it kept the exclusive lock until a restart.
- `listen` and `send --wait` survive payloads nested too deeply for the JSON parser; `config
  render` reports an output it cannot write, loads the TLS files like `check-config`, checks
  target aliases before writing them, and syncs the file to disk.
- Installer: an interrupted run (Ctrl-C, a closed SSH session, kill, a closed output pipe) starts
  a service stopped by `--reconfigure` again and names a new container to remove; target answers
  are checked before the container is created and count also when the radio offers no channel or
  chat contact; `--reconfigure` keeps every alias of a target; without a user name no password
  is asked; `--update` no longer needs whiptail; the settings check leaves no `__pycache__` in
  the checkout; a failed lookup of the next container ID or the storages stops the run.
- Documentation: the airtime bound is stated per run of the service and for the counted airtime
  (a flood to a far recipient takes more); retries, the time to live, `flood_after`, the
  connection handshake, resynchronisation, rollback, retained requests, node IDs in topics and
  the unauthenticated TCP link are described as the code behaves.
- Over TCP the session no longer sends the 256 zero bytes of the serial resynchronisation: they
  misaligned the WiFi firmware's frame parser, so no TCP session could start. The TCP emulator
  in the tests now parses like the WiFi firmware.
- After a long broker outage the reconnect no longer loses `online`, discovery and state behind a
  full message queue: only events are bounded (1000, the excess is dropped and logged), and
  retained documents are not queued while the broker is unreachable.
- Commands that arrive while the broker is unreachable are refused (`broker_unavailable`) instead
  of reaching the automations at an arbitrary later time.
- An acknowledgement that arrives while the next attempt waits for airtime ends the delivery as
  `confirmed`, without another transmission or path reset.
- A command queued behind a session that has just ended is no longer written to the radio; the
  error names the cause.
- A clean shutdown no longer logs a reconnect warning; an unconfirmed `offline` is logged.
- Text cleaning removes only control characters and direction overrides; joiners, variation
  selectors and other format characters stay, so emoji sequences survive. Vertical tab, form feed
  and Unicode line separators become line breaks; spaces from transliteration are collapsed.
- With `max_age_s = 0` a command dated more than a day ahead is refused (`from_the_future`)
  instead of blocking its sender's later commands as replays.
- `listen` ends when its reader goes away (`| head`) and prints at most `--count` events;
  `send` refuses aliases that are not configured and impossible `--wait` values.
- Configuration, answers and state files that are not valid UTF-8 are configuration errors (the
  state file is moved aside); blank strings are refused as settings.
- A TCP connect timeout names the radio; the hourly airtime budget in the state document no longer
  shows float artefacts; names from the mesh are quoted in the log.
- Command events are published with QoS 0: after a broker loss that the gateway had not noticed
  yet (one to two `keepalive_s`), a command could still reach the automations after the
  reconnect, at any later time; now it is lost and the sender can send it again.
- Removing components in Home Assistant also works after Home Assistant restarted (a
  placeholder binds the old entity first) and after a run that reached neither broker nor Home
  Assistant (removals stay pending for 30 days). The placeholder is enabled, and the gateway
  announces again when Home Assistant clears its device's topic: removing a disabled entity, such
  as the packet sensors after `diagnostics.publish_rx_log` was switched off, made Home Assistant
  clear the topic itself, which took every entity of the gateway away until its next start.
- Events queued while the broker is down are no longer logged as refused.
- Texts: in ASCII mode invisible format characters (soft hyphen, zero-width space) are dropped
  instead of becoming `?`; a text of only such characters is rejected as empty; `send` refuses a
  text that is not UTF-8 instead of printing a traceback.
- Installer: a malformed answers line is reported by its number also when the broker password
  contains `=`; an answers file that is not UTF-8 is reported by line, without a traceback.
- Releases: `make release` admits only version forms that the release workflow classifies right
  (no `1.0.0rc1.post1`, no local versions); the documented attestation check names the release
  workflow and the tag.
- Installer: `--update` refuses a container without an installation instead of installing
  packages, a user and a service into it; `--reconfigure` keeps an anonymous broker anonymous and
  a port left at its default, and refuses answers it cannot apply (`radio.choice`, `ct.*`); a
  malformed answers line is reported by its number, without its content (it may hold the
  password); container IDs below 100 are refused as invalid, not as taken.
- `make pyz` builds the zipapp with the isolated interpreter `/usr/bin/python3 -I`, as installed;
  `make lock` takes the newest releases within the cooldown; the sdist contains `.github/` and
  `.githooks/`, which its tests and `make check` need.
- Home Assistant's birth message is followed on its own topic (`homeassistant.status_topic`,
  default `homeassistant/status`) instead of below the discovery prefix: with a custom prefix the
  entities stayed unavailable after a restart of Home Assistant.
- Documentation matches the code: retained send requests are rejected, not ignored; the final
  delivery states; the `STATUS=` line; exit code 2; what Home Assistant's birth message
  republishes; topic ACLs are required with commands; manual installation steps, roll back, a
  renamed serial device and the limits of `--reconfigure` in the deployment guide.

### Added

- Contact management on request ([ADR 0017](docs/decisions/0017-contacts-on-the-radio-each-with-its-own-device.md),
  `[contacts] manage`, on by default): `add_contact` takes a public key, a
  `meshcore://contact/add` link or a contact card, `contacts/<key>/remove` removes a contact. A
  node the gateway heard is added with the record the radio checked; a link or card only claims
  name and type until the node's first advert (`contacts/<key>.verified`), and a card's
  signature is not checked. Contact targets and command senders are never removed; a key with
  the first 6 bytes of a contact or a protected key is refused; the gateway sets no flag but the
  favourite; nothing is written on untested firmware unless `radio.profile.manage = "always"`.
  A request ends in one `contact` event (none only for refusals beyond the rate limit and requests
  queued at a stop): `added` or `removed` with its `request` and `id`, the
  new `refused` (nothing was written) or `failed`; every `contact` event now carries `prefix`,
  `request`, `id` and `reason`. A queue of 8 requests and a budget of radio work (10, then 1 a
  minute) bound the radio's load; refusals are limited like those of send requests.
- Contact management in Home Assistant (docs/home-assistant.md): on the gateway's device the
  select *Add heard node* (the 20 most recently heard companions, room servers and sensors that
  are no look-alikes, as `<first 12 key digits>…<last 8> <name>`, rooms and sensors marked) and
  the text *Add contact (key or link)*, in a discovery document of their own
  (`…/manage_contacts/config`); *Remove from radio* on every contact's device; the problem sensor
  *Look-alike node heard*; the attribute `contact_link` of the radio link, with a QR card for the
  MeshCore app. The controls are available while the radio is connected and management is on (a
  remove button not for a protected contact); `contacts.manage` and `contacts/<key>.removable` are
  now `false` on firmware the gateway is not tested with, unless `radio.profile.manage =
  "always"`. The select's options change at most every 30 seconds (at once after an add or a
  removal) and 70 times an hour (2 more for each start of the gateway), below Home Assistant's
  warning limit. New request topic `homeassistant/add_node` (the select's label; refused
  `unknown_node` when it names no heard node or contact), subscribed with Home Assistant's
  discovery; `contacts add` and `remove` take a label with the name after it, as the select
  lists it. Examples: a dashboard row that asks
  before it removes, an automation that reports refused and failed requests.
- `meshcore-home-gateway contacts list|add|remove|link`: through the broker, with the full key
  shown to compare; a heard node is named by its first 12 and last 8 key digits, never by a bare
  prefix. `listen --topic contact|node`.
- `state.contact_link` (the gateway's own contact link, for a QR code), `contacts.manage`,
  `contacts/<key>.removable` and `.verified`, `nodes[].look_alike`, `nodes.look_alike` and
  `look_alike_total`, `node.look_alike`.
- Documents for every front end, retained on the broker and published when they change
  ([ADR 0015](docs/decisions/0015-provider-neutral-documents-on-the-bus.md), docs/mqtt-api.md):
  `stats` (the radio's own measurements: noise floor, its real time on air in the last hour,
  packet counters, uptime, error flags, its duty-cycle setting), `contacts` (index of the radio's
  contact table) and `contacts/<key>` (one per contact: when and how it was last heard, its path,
  its last known position), `nodes` (nodes heard but not added, without positions) and `history`
  (the latest messages in and out). Events `contact` (added, removed) and `node` (a node heard for
  the first time).
- A managed radio profile ([ADR 0020](docs/decisions/0020-managed-radio-profile-for-the-observer.md),
  `[radio.profile]`): at every connect the gateway sets its radio up as an observer, writing only
  what differs: contacts added manually only, telemetry denied to everyone, no position in
  adverts, the 10 % duty cycle in 869.40–869.65 MHz, the name if configured, and the protected
  contacts (targets, command senders) on the radio as favourites. A change made on the radio is
  set back with a warning, except the name; untested firmware is only observed. A value that does
  not take is no longer written after three connects in a row, per firmware version. The result is
  the `settings` document with `setting` events, and in Home Assistant *Radio profile* and
  *Radio setting*. `probe` shows what the service will do at its next connect, the protected
  contacts included (`--config` for the profile of a configuration, `--state-dir` for the
  service's stored state, read only); the installer asks for the radio's name in the advanced
  setup and shows that plan. A protected contact put on the radio before it was ever heard gets
  its Home Assistant device with its first advert.
- Every contact of the radio is a recipient: `contacts/<key>/send` sends a direct message to a
  companion in the contact table, through the same queue, airtime budget and duplicate check as a
  target ([ADR 0017](docs/decisions/0017-contacts-on-the-radio-each-with-its-own-device.md));
  rejected as `unknown_contact` or `not_a_companion`. Messages of a contact also arrive on
  `contacts/<key>/received`.
- A Home Assistant device for every contact, linked to the gateway's device, which appears when
  the contact is added to the radio and goes when it is removed (docs/home-assistant.md,
  *Contacts*): a notify entity to message it, its messages as events, when it was last heard, hops
  and signal, and a tracker once its position is known. Entity IDs `mesh_<name>_…`, kept when the
  contact is renamed. A device deleted in Home Assistant hides the contact there (event `hidden`)
  until *Show hidden contacts* is pressed. At most `homeassistant.contact_devices` contacts (default
  50) get a device, the household first.
- Entities on the gateway's device for the new documents: *Contacts*, *Nodes heard*, the events
  *Contact* and *New node*, *Noise floor*, *Radio transmit time last hour*, problem sensors for a
  contact with remote access and for a companion whose adverts carry its position, and the radio's
  uptime and packet counters (disabled until enabled).
- A local history in `/var/lib/meshcore-home-gateway/history.sqlite3` (SQLite, from the standard
  library; [ADR 0016](docs/decisions/0016-history-in-a-local-sqlite-database.md)): messages,
  positions of contacts, when nodes were last heard. Settings `[history]` `enabled`,
  `messages_days`, `positions_days` (30 days by default).
- `probe` reports what the radio tells about privacy and airtime: its position and whether its
  adverts carry it, who may request its telemetry (base, location, environment), the extra
  acknowledgements, its own duty-cycle factor (`airtime_factor`), and the flags of every contact;
  a contact that may run the radio's command line over the air (flag 0x10) is marked.
- Contract tests against the real Home Assistant MQTT integration (`make ha-test`, a CI job): the
  discovery document, the state and event payloads and the automations of the Home Assistant
  guide, with a hash-pinned Home Assistant release that Dependabot proposes updates for.
- Home Assistant: the device shows the radio's model, firmware and key (announced again when they
  become known or change); sensors *Airtime available* and *Queue*; the radio's static facts as
  attributes of *Radio link*; packet RSSI and SNR sensors with `publish_rx_log` (disabled by
  default). Components of an earlier configuration (a removed target) are removed by the gateway.
  The guide names the required version (2026.8), maps every MQTT value to its place in Home
  Assistant and uses the `event.received` trigger, which also fires on an entity's first event.
- The project is named meshcore-home-gateway (developed as meshcore-bus until 2026-10-22; ADR
  0012): command, package, unit, user, paths, MQTT client identifier and Home Assistant IDs.
- Design document, architecture decision records, protocol reference (MeshCore companion
  firmware 1.18.0), MQTT API, Home Assistant, configuration, deployment, testing and development
  documentation.
- Companion protocol subset: framing with resynchronisation, command encoders, decoders for
  responses, pushes and messages in the legacy and the version 3 layout; device information of
  older firmware (80 and 81 bytes) and the auto-add answer of firmware 1.12 and 1.13 (without the
  hop limit) are accepted.
- Radio session over USB serial (termios, DTR asserted, exclusive) or TCP: handshake, clock
  synchronisation, contact-adding settings, contacts and channels, message sync, acknowledgement
  events, heartbeat. A malformed or unexpected answer ends the session, so the bridge reconnects
  and resynchronises.
- Bridge service: configured targets, text rules with optional ASCII transliteration, duplicate
  suppression, bounded queue with time to live, airtime budget from the LoRa time-on-air formula,
  acknowledgement tracking with retries and path reset, delivery events with reasons (`expired`
  only for messages that never left), inbound deduplication, retained state document.
- Command policy with allowlisted full public keys and replay protection. The command word is the
  first word of the text, ended by any whitespace (also a line break or a tab). The sender must be
  the only contact with its 6-byte prefix in the table read after the message arrived, and no
  other key with that prefix may have been a contact of the radio in the last 24 hours (table
  reads, advert, path and overwrite pushes), so a look-alike that came and went makes the sender
  ambiguous, while one that the radio did not add does not count. Rejections by the cached table
  need no read, one read serves a batch, and a read in progress is reused. Commands fetched while
  the bridge connects are refused. The bridge warns at connect about contact types the radio adds
  on its own and about commands over TCP.
- MQTT adapter on paho-mqtt with last will, Home Assistant device discovery with sensor, event and
  notify entities. TLS files that cannot be loaded are configuration errors (exit code 78, no
  restart loop), and TLS file settings without `tls = true` or a key without a certificate are
  refused rather than ignored.
- Command line: `run`, `check-config` (also loads the TLS files), `probe` (also shows how the
  radio adds contacts, leaves waiting messages in the radio, and takes IPv6 addresses as
  `[ADDRESS]:PORT`), `send` (with `--wait` following its own request), `listen`, `config render`,
  `config answers`. Texts from the mesh reach the terminal without control or format characters;
  malformed arguments and unknown groups are reported without a traceback.
- systemd unit with notify, watchdog and sandboxing; reproducible zipapp build.
- Proxmox VE installer: default and advanced setup in dialogs or from an answers file (unknown
  installer answers refused, every configuration setting passed on, the radio never guessed),
  settings checked with the program's own code before the radio is read, unprivileged Debian 13
  container with nesting, radio passed through by its stable path, update that switches only to a
  version accepting the configuration (also with an unchanged version string), reconfigure that
  keeps the current settings and the targets the radio no longer offers.
- Release workflow (ADR 0013): a tag `vX.Y.Z` builds the zipapp, wheel and sdist reproducibly
  with the same `make` targets as a local check, attests them with Sigstore-signed build
  provenance and publishes them with `SHA256SUMS` on a GitHub release, the version's changelog
  section as its notes (links to the files of the tag); `make release` is the local dry run.
  Every finished increment is a pre-release `X.Y.ZaN` (docs/development.md).
- Continuous integration that runs the same `make` targets as a local check (`make check`,
  `make matrix`), with a pre-push hook, hash-pinned tools with a 14-day cooldown and SHA-pinned
  actions.
