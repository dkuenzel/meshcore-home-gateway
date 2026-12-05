---
status: accepted
date: 2026-12-03
decision-makers: maintainers
---

# Findings as codes, where the household is

## Context and Problem Statement

`doctor` checks what is easily missed: the configuration's warnings, a radio over TCP, the
broker's TLS and its anonymous clients, the running gateway (its radio, clock, link, firmware and
health) and the host (free space, automatic security updates, a restart that updates wait for).
It prints one translated line per check, and only in a shell of the container: the installer's
self-test runs it, an administrator may. The household sees none of it. Some of the same facts
reach Home Assistant scattered (*Gateway degraded*, the radio's state), others not at all: that
security updates are off, or that a contact's code secret is ignored.

The analysis of #185 (fewer manual steps), accepted with the plan for 2.3 on 2026-11-15
([design §13.1](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/design.md#131-release-23-the-foundations-and-updates-that-ask)), decided
*diagnosis where the household is*: `doctor`'s checks run in the service and publish findings as
codes, each saying where it is fixed: here, the installer, the app or the host. It also named the
reason of the last failed start, the recent warnings, a dashboard note when a press never reached
the gateway, and a *Getting started* card. This record decides the contract of the findings; the
cards come with the dashboard's redesign (#170).

## Decision Drivers

* [ADR 0015](0015-provider-neutral-documents-on-the-bus.md): documents carry machine values, no
  translated text; every front end, `doctor` included, words a finding in its own language.
* One source: a check exists once, and `doctor` and the service report the same.
* Each finding says where it is fixed, so that the household knows whom to ask.
* Nothing secret, nothing of other people: no key material, no password, no host or address.
* Bounded and cheap: the service checks at its start and then hourly, never in a loop that waits.
* A finding about security (updates off, MQTT without TLS) tells every broker client that may
  read the gateway's topics something about the host; the ACL decides who that is.

## Considered Options

* A retained `findings` document of codes, and a sensor in Home Assistant.
* The findings as texts in the `state` document.
* A Repairs issue in Home Assistant per finding.
* As today: `doctor` in a shell.

## Decision Outcome

Chosen option: "a retained `findings` document of codes", because it is the only one that
reaches every front end, keeps ADR 0015's rule on texts, and lets `doctor` and the dashboard say
the same thing in the reader's language. Home Assistant cannot be given Repairs issues over MQTT
(#185's analysis), and texts in `state` would put one language on the bus.

### The checks

A module `findings.py` holds the checks. Each returns findings with a stable code, a level
(`warning` or `problem`), where it is fixed and the values its text names; `doctor` prints them
translated, and the service publishes them.

| Where | Means | Codes (first set) |
| --- | --- | --- |
| `gateway` | the gateway's configuration: `config review`, or `config.toml` and a restart; or the gateway itself | `codes_ignored`, `sender_without_code`, `protected_look_alike`, `alias_pair`, `homie_device_name`, `mqtt_without_user`, `mqtt_without_tls`, `log_level_debug`, `radio_over_tcp`; `update_waits_for_restart` (an update replaced what the service loaded; it restarts by itself at a quiet moment) |
| `installer` | the installer on the Proxmox host: `--update`, `--reconfigure` | `updates_not_installed` (an installation from before the installer added unattended-upgrades gets it with `--update`) |
| `host` | the container's system | `disk_low`, `updates_off`, `updates_unknown`, `reboot_required` |
| `radio` | the radio itself: its firmware, its plug | `radio_untested_firmware`, `radio_clock_ahead`, `radio_clock_behind`, `radio_link_contested`, `radio_replugged`, `radio_download_mode` |
| `meshcore_app` | the companion's app on a phone | none yet: the advert fact (ADR 0025) stays on the contacts' documents |

A code keeps its meaning within a major version; new codes and values are added as ADR 0015 adds
keys. `doctor` keeps its checks that need a second broker login (anonymous clients, TLS) and the
broker's view of the gateway; the service does not log in anonymously to test its own broker.

### The document

`<base>/<node>/findings`, retained, published at the start and when a finding comes or goes:

```json
{"checked_at": "2026-12-03T09:00:00+00:00", "total": 1, "truncated": false,
 "findings": [{"code": "updates_off", "level": "warning", "where": "host",
               "since": "2026-12-01T03:12:00+00:00", "values": {"setting": "APT::Periodic::Unattended-Upgrade"}}]}
```

`since` is when the service first found it in this run. `values` holds only what the code's text
names: a setting, a number of megabytes, a firmware version, a key's first 12 digits. The list is
bounded (32 findings, 15 KiB), the most severe first. Configuration findings are checked at the
start; the host's hourly; the radio's at each connect and with the `state` document.

### Home Assistant and the command line

A diagnostic sensor *Findings*: its state the number of findings, the document as its attributes.
The dashboard words each code in its own catalogue, with where it is fixed; until the redesign
(#170) the *Gateway* page lists them. `doctor` prints the same codes in the command line's
language, so that a household's screenshot and an administrator's terminal say the same.

### Not in this record

* The reason of the last failed start: a start that fails before the broker connects (a
  configuration error, exit 78) cannot publish; it stays in the journal and in `check-config`.
* The recent warnings of the log: texts in one language; they stay in the journal. *Gateway
  degraded* counts the errors already.
* The note on a press that never reached the gateway, and *Getting started*: the redesign.

### Consequences

* Good, because the household sees on its dashboard what only a shell showed, with whom to ask.
* Good, because `doctor` and the dashboard cannot drift apart: one check, one code.
* Bad, because every client that may read the gateway's topics learns that the host's security
  updates are off or that MQTT runs without TLS. The ACL of
  [securing the broker](../mqtt-api.md#securing-the-broker) limits that to the household's
  clients, which may then fix it.
* Bad, because the codes are a public interface: a code once published keeps its meaning.

### Confirmation

Unit tests of each check with its code, level and values; a test that every code has a text for
`doctor` and the dashboard, in every catalogue; the interface snapshot with the document and the
sensor; the Home Assistant contract test of the sensor.

## Pros and Cons of the Options

### Texts in the `state` document

* Good, because no new topic.
* Bad, because one language on the bus (ADR 0015), and `state` grows with every finding.

### A Repairs issue per finding

* Good, because Home Assistant's own place for what needs fixing.
* Bad, because an MQTT device cannot create one (#185's analysis); it would need an integration.

### As today

* Good, because nothing to build.
* Bad, because the household never sees it, which #185 asks to change.

## More Information

[#185](https://github.com/dkuenzel/meshcore-home-gateway/issues/185) has the analysis;
[design §13.1](https://github.com/dkuenzel/meshcore-home-gateway/blob/v2.3.0a3/docs/design.md#131-release-23-the-foundations-and-updates-that-ask) the plan of 2.3.

**Decision of the review:** the maintainer accepted this record on 2026-12-03 with its three
points as recommended:

1. The host's security findings (`updates_off`, `mqtt_without_tls`) go to the broker's readers,
   as `disk_free_mb` does; the ACL limits the readers.
2. A finding names one of five places: `gateway`, `installer`, `host`, `radio`, `meshcore_app`.
3. The reason of the last failed start and the recent warnings of the log stay out.

### Amendments

* Amended on 2026-12-03 (#185), the build: a finding stays the same, with its `since`, while its
  code and the names among its values are: a number it measures (seconds, megabytes) may move.
  `checked_at` is when the host was last checked. Each code declares the names of its values
  (`findings.CODES`), which the tests hold. `mqtt_without_user` and `mqtt_without_tls` are the
  configuration's warnings, which `insecure = true` silences as at the start. `radio_replugged`
  comes from a connect that fails on a device number the host no longer has, and
  `radio_download_mode` from an ESP32's boot line in a session; both are problems and last
  until the radio answers again. The *Gateway* page of the dashboard lists the findings, each
  in words with where it is fixed, a problem in bold; a code it does not know shows as itself.
* Amended on 2026-12-04 (#185), `doctor`, the places and the dashboard: four codes only the running
  service can find, why it cannot reach the radio (`radio_replugged`, `radio_download_mode`), a
  restart an update waits for (`update_waits_for_restart`) and a daily update check that has not
  succeeded for 72 hours of the service running (`update_check_failing`,
  [ADR 0039](0039-the-daily-update-check-and-the-update-entity.md#amendments), amended). `doctor`
  reads them from the service's `findings` document, as it reads `state`, and words them in the
  command line's language; the other checks it runs itself, as before. Until then it printed only
  *the radio is not connected*, or nothing for the waiting restart, while the dashboard named the
  reason. The document does not name what an update replaced, so `doctor` says that it replaced what
  the gateway loaded. A place says whom to ask: `gateway` is its configuration (`config review`, or
  `config.toml` and a restart), `host` the container's system, also a restart of the service or of
  the container, `radio` the radio itself, its firmware and its reset button. So
  `update_waits_for_restart` and `radio_replugged` are fixed in `host`, no longer in `gateway` and
  `radio`: a restart of the service or of the container fixes them, which neither the configuration
  nor the radio does. The dashboard says *Where to fix it:* before the place, where *Fixed in:* read
  as if the finding were fixed already. The radio's clock is off beyond one bound,
  `findings.CLOCK_OFF_S` (60 s), which the dashboard gets as `@clock_off_s@` when it is made (rule
  24 of its template): *Overview* and the parts of *Gateway* used 5 minutes and said *on time*
  beside the finding. One cause, one message: the findings card leaves out what the parts of
  *Health* above it show by the same bounds, the radio's clock, its link taken over and the free
  disk, which `doctor` still lists. With the radio disconnected, the first line of *Overview* words
  each problem found at the radio itself, such as the download mode with its reset button, which the
  household can press. The household also learns of a newer version where it looks: *Versions* on
  *Settings* names it while *Gateway update* is on, since Home Assistant lists an update without
  *Install* only under *Settings → System → Updates*
  ([ADR 0039](0039-the-daily-update-check-and-the-update-entity.md#amendments), amended), and its
  fold sends the administrator there for what the version brings.
* Amended on 2026-12-04 by [ADR 0038](0038-enrolling-a-household-mode-that-ends-by-itself.md): the first code fixed in `meshcore_app`,
  `radio_key_changed` (a warning), suggests *Enrolling* after the radio's key changed, until a
  window opens or 7 days pass.
