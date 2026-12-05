---
status: accepted
date: 2026-12-03
decision-makers: maintainers
---

# The daily update check and the update entity

## Context and Problem Statement

A household learns about a new version only if its administrator reads the releases page. Home
Assistant shows updates for its own apps and for devices that announce an update entity, under
*Settings → Updates*; the gateway announces none. The analysis of #185 ranked an update entity
first among the steps that remove manual work: Home Assistant shows the new version and what the
update brings, from one `release.json` per release.

The maintainer decided on 2026-11-15 (decision 6 of the 2.3 plan,
[design §13.1](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/design.md#131-release-23-the-foundations-and-updates-that-ask)): *a daily
check in a sandboxed timer unit of its own, on for new installations with a privacy note, offered
to existing ones by the review as a change that widens*
([ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md)). ADR 0036
names three things that this record decides: the check's unit, `release.json` built from the
settings registry, and the update entity whose summary says what the update will ask. This record
decides how.

## Decision Drivers

* **The service that faces the mesh gets no new right** (#185). Today it reaches the radio and
  the broker only. Fetching from the internet is a new reach, so it belongs to another unit.
* **Nothing runs as root**, and nothing the check fetches is executed or installed. Installing
  from Home Assistant comes with 2.5 (decision 8), with its own trust anchor.
* **The check sees nothing of the household.** It does not read the configuration, which holds
  the broker's password, and it sends nothing about the installation.
* **Codes, not prose** ([design §6.12](../design.md#612-translations)): the entity's text is
  made by the installed version from codes in `release.json`, in the household's language. A
  release's own words never reach Home Assistant.
* **It can be off**: one setting, which the review asks about (ADR 0036), and a timer that does
  nothing while it is off.

## Considered Options

* A timer unit of its own that fetches `release.json`; the service publishes the entity.
* The service fetches itself, on its own schedule.
* Home Assistant's GitHub integration, or a REST sensor the administrator adds.
* No check: the changelog and the releases page, as today.

## Decision Outcome

Chosen: **a timer unit of its own**, because it keeps the mesh-facing service at its rights,
needs no root, and gives Home Assistant an entity without any setup by the household.

### The setting

`[updates] check` (`true` or `false`). The registry gets the key with the default `true` since
2.3.0, `before` `false` (2.2 has no check), effect *widens*: the check shows the container's
public address to GitHub (ADR 0036, *Widens*). So a new installation has it on and shows a
privacy note in the installer's last screen; an interactive update asks with *Keep the old
behaviour* preselected; an unattended update writes `check = false` (ADR 0036, rule 3). The
`config` document carries `updates.check`.

### The unit

`meshcore-home-gateway-update-check.service` and its `.timer`, installed beside the service unit
by the installer's own update ([ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md),
*The install steps move into the program*):

* **When**: `OnCalendar=daily`, `RandomizedDelaySec=12h`, `Persistent=true`; a check after a
  container that was off catches up once, and the spread keeps every installation off the same
  minute.
* **Whether**: `ConditionPathExists=/var/lib/meshcore-home-gateway/update/check`. The service
  writes that file at its start while `[updates] check` is `true`, and removes it while it is
  `false`. The unit takes no parameter from the service: the file's presence is all it reads.
* **As whom**: the service's user, without the `dialout` group, with the service's sandbox and
  more: `InaccessiblePaths=/etc/meshcore-home-gateway` (the configuration and its password),
  `ReadWritePaths=` only `update/` of the state directory, `PrivateDevices=yes`,
  `RestrictAddressFamilies=AF_INET AF_INET6`, `MemoryMax=64M`, `RuntimeMaxSec=120`.
* **What**: `meshcore-home-gateway update check --state-dir DIR`, the installed zipapp.

### What the check fetches

1. The list of releases, from `https://api.github.com/repos/dkuenzel/meshcore-home-gateway/releases`
   (unauthenticated, once a day: far below GitHub's 60 requests an hour for an address). It takes
   the newest release that is not a draft. A pre-release counts only while a pre-release is
   installed: those who test pre-releases are told about the next one, others never are.
2. That release's `release.json` asset.

Both over HTTPS with the system's certificates, a timeout of 30 s each, at most 256 KiB and
64 KiB, and a `User-Agent` of the program and its version. Nothing else is sent. The result is
written atomically to `update/release.json` and `update/checked.json` (`checked_at`, `error`: a
code such as `network`, `http_404`, `too_large`, `invalid`). A failed check keeps the last good
`release.json`.

`release.json` is shown, never executed. The attestation and `SHA256SUMS` protect what gets
installed, and the installer checks them at the update; the check cannot, without `gh`, and need
not, since it installs nothing. A forged file could at worst show a wrong version and a wrong
count of questions.

### `release.json`

Built by `make release` from the registry, the broker ACL table and the release plan, and listed
in `SHA256SUMS` like every asset. Codes and numbers only:

```json
{"version": "2.3.0", "prerelease": false, "published": "2026-12-20",
 "settings": [{"key": "telemetry.last_known_days", "since": "2.3.0", "kind": "default",
               "effect": "widens"}],
 "acl_since": ["2.2.0"], "dashboard": true,
 "home_assistant": "2026.10", "firmware_tested": ["1.13.0"]}
```

The installed version validates it against its own schema: a version is `X.Y.Z` with an optional
pre-release, a key is a dotted name, `kind` and `effect` are known codes, a list holds at most 64
entries. Anything else is `invalid`, and the entity keeps the last good file.

### The update entity

The service reads `update/` at its start and each hour, and publishes on
`<base_topic>/<node_id>/update` (retained):

```json
{"installed_version": "2.3.0a2", "latest_version": "2.3.0", "title": "meshcore-home-gateway",
 "release_url": "https://github.com/dkuenzel/meshcore-home-gateway/releases/tag/v2.3.0",
 "release_summary": "The update asks about 1 setting. Make the dashboard again after it.",
 "checked_at": "2026-12-21T04:12:09+00:00"}
```

* Discovery announces an `update` component on the gateway's device, without `command_topic`:
  Home Assistant shows the update and offers no *Install* until 2.5. The topic lies under the
  gateway's root, which Home Assistant's broker user reads already: no new ACL line.
* `release_summary` (at most 255 characters, as Home Assistant documents) is the installed
  version's text, in `[homeassistant] language`: how many questions the update's review will
  ask (the settings of `release.json` after the installed version whose effect or kind asks,
  by ADR 0036's rules), and the notes after it (broker lines, the dashboard). When the radio's
  firmware is not among the release's `firmware_tested`, the summary says so, as #185 proposed.
  The `release_url` is
  made from the validated version, not taken from the file.
* While `[updates] check` is `false`, or before a first check, `latest_version` equals
  `installed_version`: no update is shown.

### Public interfaces

| Interface | Change | Compatible |
| --- | --- | --- |
| Configuration | new optional `[updates] check` (`true`; *widens*, asked by the review) | yes |
| MQTT | new retained topic `update`; new key `updates.check` of `config` | yes |
| Home Assistant | a new update entity on the gateway's device | yes |
| Command line | new `update check --state-dir DIR` | yes |
| Release | a new asset, `release.json` | yes |
| Host | two new unit files; a file `update/check` in the state directory | yes |

### Consequences

* Good, because the household sees a new version where Home Assistant shows updates, with how
  many questions it will ask, without anybody reading the changelog.
* Good, because the mesh-facing service keeps its rights, and the check reads no secret.
* Good, because nothing fetched is executed, so a compromised release page cannot install
  anything through this path.
* Bad, because GitHub sees the container's public address once a day. The privacy note says so,
  and the review asks before existing installations take it.
* Bad, because two more units are installed and must be kept in step with the service's sandbox;
  a test compares them.

### Confirmation

* `release.json`: built from the registry by `make release`; a golden file; the schema refuses
  each kind of bad value.
* `update check`: against a local HTTPS stub: the newest release, a pre-release only while one
  is installed, the size and time limits, each error code, the last good file kept, atomic
  writes; nothing read outside the state directory.
* The service: the `check` file follows the setting; the entity's document, its summary in every
  shipped language within 255 characters, `latest_version` equal to the installed one while off.
* The units: `systemd-analyze verify`, and a test that the check's sandbox includes the
  service's and adds what this record lists.
* The review: `[updates] check` is a *widens* item from 2.2, asked from a pre-release again.

## Pros and Cons of the Options

### The service fetches itself

* Good, because one unit fewer.
* Bad, because the mesh-facing service gets internet reach, against #185's rule.

### Home Assistant's GitHub integration or a REST sensor

* Good, because nothing new in the gateway.
* Bad, because each household sets it up, it cannot say what the update will ask, and it needs
  a GitHub token or the address's rate limit in Home Assistant.

### No check

* Good, because no request leaves the container.
* Bad, because updates go unnoticed, and their questions come as a surprise.

## More Information

* [ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md): the registry,
  the review and its consent rules, which this record's setting follows.
* [Home Assistant, MQTT Update](https://www.home-assistant.io/integrations/update.mqtt/): the
  state topic's JSON keys and `release_summary`'s 255 characters.
* Decision 8 of the 2.3 plan: installing from Home Assistant in 2.5, which may reuse this unit's
  result and adds `command_topic`.

### Decision of the review

The maintainer accepted this record on 2026-12-03, with its one open point as recommended: the
entity's summary names it when the radio's firmware is not among the release's
`firmware_tested`, as #185 proposed (*The update entity*, above).

### Amendments

* Amended on 2026-12-03 (#185): the check's unit keeps the groups the user database gives its
  user, `dialout` among them: systemd starts a unit with `User=` in them, and no setting takes
  one away. What *without the `dialout` group* was for holds through `PrivateDevices=yes`, which
  hides every serial device from the check. The program carries the two units, and
  `install switch` installs them, reloads systemd and starts the timer. The privacy note has a
  box of its own right before the installer's last screen, whose worst case fills its 24 rows; it
  is shown while the started service has written that the check is on.
* Amended on 2026-12-03 (#185), the entity: the summary says how many settings the update *may*
  ask about. `release.json` carries codes, not the household's values, and a recommendation the
  configuration already follows, or one kept, is not asked: the count is the most the review
  asks. Without an update `release_summary` is `null`. Home Assistant's update entity refuses a
  state with a key it does not know, or a summary that is `null`: its value template passes
  only its own keys, an empty summary for `null`, and `checked_at` is an attribute. The schema
  of `release.json` and what it means for the installed version are a module of their own
  (`core.release`), which the service and the check share; the service never imports the
  module that fetches.
* Amended on 2026-12-04 (#185), what the check fetches: the list of releases without `per_page`
  holds 30 releases, each with its notes and every asset with its uploader. On 2026-12-04 this
  repository's 26 releases were 618,968 bytes, about 24 KB a release and 57 KB the largest, so
  every check failed with `too_large` under the bound of 256 KiB, and Home Assistant showed a
  recent check and no update. An installed release now fetches
  `https://github.com/dkuenzel/meshcore-home-gateway/releases/latest/download/release.json`, the
  file of the newest full release, which GitHub never makes a pre-release or a draft: one request
  of about 1.5 KB without the API, whose 60 requests an hour without a login are shared by every
  installation behind the same IPv4 address (DS-Lite, carrier-grade NAT), and the same latest
  that the documented update command installs. While the latest release has no `release.json`,
  the check records `http_404`. An installed pre-release asks the API for the newest ten,
  `…/releases?per_page=10`, since its next version may be a pre-release, and fetches the newest
  one's file, checked to be that release's. The bounds are 1 MiB for the ten, four times the
  236 KB the newest ten took, and 64 KiB for `release.json`
  ([platform notes](../platform-notes.md#github)). A test gives the check answers of the size
  GitHub sends. The unit's `MemoryMax=64M` holds what GitHub sends: measured as the peak of a
  control group with Python 3.13, the check took 22 MiB with the newest ten, and 48 MiB with a
  list of 1 MiB of empty objects. It does not hold every JSON of 1 MiB: lists nested in lists
  took 71 MiB. Only GitHub's API over TLS can send such an answer; systemd would then stop the
  check, its unit would fail, and `checked.json` would keep the last check's time. A bound that
  holds every JSON, 512 KiB, would leave room for only twice the newest ten.
* Amended on 2026-12-04 (#185), what the check sends: the `User-Agent` is
  `meshcore-home-gateway`, without the version, which was the one fact of the installation that
  left the container and which *sends nothing about the installation* rules out. GitHub requires
  a `User-Agent`, not a version. The API is asked with `Accept: application/vnd.github+json` and
  `X-GitHub-Api-Version: 2022-11-28`, the version of its interface the check reads; a file with
  `Accept: application/json`. GitHub sees the container's address, the time and, from what the
  check asks for, whether a pre-release is installed: an installed release fetches the latest
  release's file, an installed pre-release asks the API for the list.
* Amended on 2026-12-04 (#185), what the check records: *Anything else is `invalid`* holds also
  for JSON nested deeper than Python reads and for a `kind` or `effect` that is no text, and
  assets that are no list give `no_asset`: the check records the code in `checked.json` instead
  of ending with a traceback.
* Amended on 2026-12-04 (#185), the schema of `release.json`: within a major version a release
  only adds keys and codes to it. The installed version passes over a key it does not know, and
  keeps a `kind` or `effect` it does not know, a code of lower-case letters, as one that asks,
  also again from an installed pre-release of its version. Only a key missing, or a value of
  another form, is `invalid`. *`kind` and `effect` are known codes* would have made the first
  release with ADR 0036's planned kind `deprecated` `invalid` for every version before it, so
  that the installations that need an update most would never see one.
* Amended on 2026-12-04 (#185), *Whether*: the file that lets the check run is runtime state,
  so it lies under `/run`: `RuntimeDirectory=meshcore-home-gateway` on the gateway's unit, which
  systemd makes empty at each start and removes at each stop, and
  `ConditionPathExists=/run/meshcore-home-gateway/update-check`. The service writes the file
  while `[updates] check` is `true`, and `update/` of the state directory, which the check's
  `ReadWritePaths=` needs; it never removes anything. So a stopped gateway checks nothing. After
  a roll back to 2.2, which never writes the file, the timer stops starting the check at the
  latest once the container restarts: the roll back installs 2.2's unit before it restarts the
  gateway, so systemd stops it without `RuntimeDirectory=` and leaves the file in place.
  Meanwhile 2.2's program, which has no `update check`, fails the check each day without
  sending anything. In the state directory, a file that only 2.3 removed would have kept the
  timer starting 2.2's program for good.
* Amended on 2026-12-04 (#185), when the check fails: a check that failed every day with
  `too_large` showed no update, as when there is none, and nobody learned of it. While
  `[updates] check` is `true`, the service raises the finding `update_check_failing` (ADR 0040;
  a warning, where `host`, the value `error`) when no check succeeded within 72 hours of the
  service running, counted from its start or the last success, whichever is later. One rule
  covers every cause: a network or GitHub that refuses, a file the check cannot take, a timer
  that never fires; 72 hours, three daily checks, let a single outage pass, and a stopped
  gateway counts none of its downtime. The finding names the last check's error, or `not_run`
  when the last check did not fail. `checked.json` adds `succeeded_at`, which a failed check
  keeps, and the `update` document's `checked_at` is that time: when what it shows was learned.
  The service looks hourly, with the host's findings; `doctor` reads the finding from the
  service's document, as it reads the others only the service can find.
* Amended on 2026-12-04 (#185), the entity: Home Assistant shows an update entity without
  *Install* only under *Settings → System → Updates*; the Settings page and the sidebar's badge
  count installable updates only, and such an entity's own category is *diagnostic*
  ([platform notes](../platform-notes.md#home-assistant-mqtt)). *Settings → Updates* in the
  context above is that page. *Gateway update* is announced as `diagnostic`, no longer
  `config`, and only while `[updates] check` is `true`: with the check off no check confirms
  what it would show, so the gateway announces no entity, which removes the one of an earlier
  run, and clears the retained `update` document once. *While `[updates] check` is `false`,
  `latest_version` equals `installed_version`* no longer holds: there is no document.
* Amended on 2026-12-04 (#185), the summary and `home_assistant`: the key was validated and
  required, and no version used it. When the release's dashboard needs a newer Home Assistant
  than the installed version's (`HOME_ASSISTANT`, now in `core/release.py`, so that the
  service does not import the dashboard's builder), the dashboard's sentence says so: *Make
  the dashboard again after it; it needs Home Assistant 2026.12 or later.* Without it the
  household would make a dashboard its Home Assistant cannot render. The summary keeps its
  sentences in their order as long as they fit in 255 characters: one that does not fit is left
  out whole, with those after it, where it was cut with *…*; the release's page says all.
* Amended on 2026-12-04 (#185), the radio's firmware: `release.json` carries
  `firmware_codes`, the companion firmware codes the release takes contact requests from
  (`core/profile.py` `TESTED_FIRMWARE`), in place of `firmware_tested`, the tags of the firmware
  the tests build. The gateway's own gate compares the radio's code, so a radio of a tested code
  with another patch version was called untested, and a release that drops a code would not
  have been. The summary compares the radio's code the same way and says what it means: *It is
  not tested with the radio's firmware: it takes no contact requests.* It says so only where the
  firmware decides that: with `[contacts] manage` on, and `[radio.profile] manage` not `always`,
  which takes requests on any firmware. It names no version, which the radio reports and the
  dashboard shows.
* Amended on 2026-12-04 (#185), a security fix: `release.json` carries `security_since`, the
  versions up to the release whose changelog section links a GitHub security advisory of this
  repository (`…/security/advisories/GHSA-…`), which
  [SECURITY.md](../../SECURITY.md#our-own-findings) has the release that ships a fix do;
  `make release` builds it from `CHANGELOG.md` as it builds `acl_since` from the ACL table. Only
  the link counts, not an advisory's ID alone: a section may cite another project's advisory, such
  as one of the firmware's, which fixed nothing of the gateway's. When a version it lists lies
  after the installed one, the summary opens with *It fixes a security problem.* The check is
  recommended for security (ADR 0036), and a household otherwise saw a vulnerability fix like any
  other update. The key had to come with 2.3.0: a version passes over a key it does not know, so
  one added later would never reach the 2.3 installations.
* Amended on 2026-12-04 (#185), the command: `update check` run by hand as root wrote
  `update/` as root, whose files the service's user cannot read, outside the sandbox the check
  runs in. As root it now refuses and names `systemctl start
  meshcore-home-gateway-update-check`, which runs the unit; a check that succeeded names the
  newest release and the installed version.
* Amended on 2026-12-04 (#185), the unit: `TimeoutStartSec=120` bounds the check's time.
  systemd ignores `RuntimeMaxSec=` for `Type=oneshot`, whose run is its start, and
  `systemd-analyze verify` only warned of it, which `make unit-check` now refuses
  ([platform notes](../platform-notes.md#debian-systemd-and-linux)).
* Amended on 2026-12-04 (#185), the entity: the summary counts the new settings, *The update
  may ask about 2 new settings*, and without one says *The update asks about no new setting*.
  The amendment of 2026-12-03 called the count the most the review asks; it is not: the review
  also asks again about an earlier recommendation that the configuration differs from and that
  has no kept mark (answered *Decide later*, left by an update without a person, or set by hand),
  which `release.json` cannot know.
* Amended on 2026-12-04 (#185), the service: it never imports the module that fetches. The
  command line, which the service starts through, imported it with every command's module; it
  now imports it only when `update check` runs, which a test in a fresh interpreter holds.
* Amended on 2026-12-04 (#185), *Confirmation*: every test passed while the check failed on
  every installation of 2.3.0a1 to a3, since a stub showed the answers as the tests imagined
  them, not as GitHub sends them. The tests now take answers of the size GitHub sends, and the
  check is confirmed by use as [ADR 0030](0030-release-checked-by-ci-self-test-and-use.md)
  confirms a release: the maintainer's installation on the pre-release that brings these
  amendments shows the next pre-release in *Gateway update*, with its summary, before 2.3.0 is
  tagged; its `checked.json` has `succeeded_at` and no `error`, and `update_check_failing`
  does not show. Until then 2.3.0 is not tagged. That confirms the path of an installed
  pre-release. An installed release takes the other one, the latest release's file, which
  GitHub answers with two redirects, the second to the host of its files; a test follows them
  through the stub, with the same headers to each host. That path is first used with 2.3.0, and
  if it fails there, `update_check_failing` says so on each such installation within 72 hours.
  Every installation confirms its own check from then on: the finding says when none succeeded
  for 72 hours. A side effect the record did not
  name: GitHub's public download count of `release.json` counts the checks of the installations
  on a release, in sum and without who made them ([privacy](../privacy.md)).
* Amended on 2026-12-04, the privacy note: it is shown at a new installation only, as *The
  setting* says. The amendment of 2026-12-03 showed it whenever the started service had written
  that the check is on, so a reconfigure, which never asks about the check, showed it again. It
  ends with *then restart the service*: the service writes the file that lets the check run at
  its start and never removes it, so `check = false` takes effect at the next start.
