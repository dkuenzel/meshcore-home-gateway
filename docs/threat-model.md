# Threat model

What the gateway protects, from whom, and where it trusts what. [Design §7](design.md#7-security) is
the summary: the mitigations in a table, how commands are authorised and the risks that remain.
This document is the model behind them. It was first written after the security review of 2026-11
([issue #34](https://github.com/dkuenzel/meshcore-home-gateway/issues/34)), whose model it adopts
with the state after the fixes.

Keep it current: every decision record names the boundaries it touches
([template](decisions/template.md)), and a change that moves a boundary, adds an entry point or
weakens a control updates the boundary's section here in the same pull request.

## Assets

| | Asset | Why it matters | Where it lives |
| --- | --- | --- | --- |
| A1 | The command path into the home | An accepted `command` event runs whatever automation the household attached: locks, alarms, heating | the `command` topic, Home Assistant's automations |
| A2 | The alert path out of the home | Alerts must arrive when the internet is down; a false `confirmed` is worse than a reported failure | the outbox, `delivery` events, the air |
| A3 | Positions of the household's people | Presence automations act on them; they are personal data and they persist | retained `contacts/<key>`, Home Assistant's recorder, the history, `state.json` |
| A4 | Message texts, and who writes to whom | The household's own messages, and the neighbourhood's on public channels | `received`, `history`, the history database; unsent drafts of Home Assistant's chats on `homeassistant/draft/<kind>/<chat>` (retained) |
| A5 | The radio's identity, its private key | Whoever holds it is the gateway to every contact and reads every direct message to it | the radio's flash |
| A6 | The radio's contact table and settings | They decide what the radio decrypts, whom it answers, whether it shows a position, how much it sends | the radio's flash |
| A7 | Airtime | The operator answers for the radio's transmissions; the channel is shared | the budgets, the radio's airtime factor |
| A8 | The broker and the gateway's login | The broker is the home's bus | `mqtt-password`, the broker |
| A9 | The container and the Proxmox host | A foothold in the home network | the container, the host the installer runs on |
| A10 | What users install | A release reaches a machine that controls a transmitter and a home | releases, the installer, the workflows |
| A11 | The gateway being there | Alerts and presence stop with it | the service, its state, the watchdog |
| A12 | Trust in the documents | Automations act on `contacts/<key>`, `command` and `telemetry` without further checks ([ADR 0015](decisions/0015-provider-neutral-documents-on-the-bus.md)) | the broker's retained topics |

## Actors

| | Actor | What they can do | What stands in the way |
| --- | --- | --- | --- |
| T1 | A stranger in radio range | Send any packet: adverts under any name and any key of their own, channel messages, acknowledgements and paths in the clear; read what is in the clear, the radio's name and full key from an advert it sends on request, while *Enrolling* is open or once after its name changed too, and add the gateway as a contact; jam | The firmware decrypts direct messages only from contacts, so a stranger's direct messages are still dropped and their telemetry requests denied; floods are bounded (B1); acknowledgements prove little ([what `confirmed` proves](mqtt-api.md#what-confirmed-proves)); the radio's own adverts go zero hop and never carry a position, by itself at most 12 in any 24 hours (B1) |
| T2 | A stranger with a 6-byte key prefix collision | Pose as an allowed sender's prefix, after about 2⁴⁸ key generations ([residual risks](#residual-risks)) | The look-alike memory ([design §7.3](design.md#73-command-authorisation-in-detail)); codes ([configuration](configuration.md#commands)) |
| T3 | A contact of the radio outside the household | Direct messages the radio decrypts, telemetry answers, adverts; an advert without a position makes the gateway clear the one in its own record ([ADR 0035](decisions/0035-the-companion-state-model.md)) | Commands need the allowlist; telemetry asks only the household (`ask = "household"`, the default) ([ADR 0029](decisions/0029-what-a-contact-is-trusted-with.md)); rate limits per sender; the clear only erases, at most once per contact in 10 minutes, under the managed profile only |
| T4 | Whoever holds an allowed sender's handheld or key | Send accepted commands | Codes, a second factor on a phone, at most 5 wrong ones per sender an hour; a small word list; automations that confirm |
| T5 | A host on the radio's network (TCP) | Be the radio, or a second client of it: read and write everything, export the private key | USB is the default; TCP needs `tcp_unauthenticated = true`; a contested link is reported; a radio with another key than at its last connect is a finding, and no advert announces it ([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)); codes, at most 5 wrong ones per sender an hour ([design §7.4](design.md#74-residual-risks)) |
| T6 | A broker client other than the gateway | Publish and read what the broker's ACL allows: forge events and documents, send messages, manage contacts, read the household's unsent drafts and send them, open *Enrolling* | The ACL ([securing the broker](mqtt-api.md#securing-the-broker)); warnings and refusals for a broker without login or TLS; forged documents restored |
| T7 | A Home Assistant user who is not an administrator | Every entity of the gateway: send, also the draft another user left in a chat, add and remove contacts, switch telemetry, make the radio advertise its name and key nearby (at most every 10 minutes, and with *Enrolling* every 10 minutes for up to 2 hours, by itself at most 12 times a day), see positions and messages, and the settings in effect, the hidden targets' names and prefixes included (never a secret, host or key); each companion's presence, and its last known position for up to `[telemetry] last_known_days` ([ADR 0035](decisions/0035-the-companion-state-model.md)); the open and kept recommendations of the settings it sees, read only ([ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)) | `[homeassistant] controls = false`, `radio_controls = false`, `hidden_targets` ([Home Assistant](home-assistant.md)) |
| T8 | Home Assistant's administrator or host | All of T7, automations, the recorder | Not an attacker of the gateway; a victim of what reaches Home Assistant |
| T9 | A process in the container as the service user | The state directory, the radio's device, the login in memory | The systemd sandbox. The broker password and the code secrets are files the service's group reads (0640), which such a process reads too; a systemd credential that root alone reads only with a drop-in ([deployment](deployment.md#4-operations)) |
| T10 | Root in the container, the Proxmox host | Everything | Not an attacker of the gateway |
| T11 | The supply chain | Ship code to every installation with the next update | Hash-pinned tools, pinned actions, attested and reproducible releases, immutable releases, a protected tag ([SECURITY.md](../SECURITY.md)) |
| T12 | The operator, by mistake | A wrong clock, ACL or backup, a copied configuration | Checks that refuse or warn: `check-config`, `doctor`, the clock bounds, the confirmations of the installer |

## Trust boundaries

```mermaid
flowchart LR
    M[The air:<br/>household, contacts,<br/>strangers] -- B1 --> R[Radio:<br/>firmware, keys]
    R -- "B2: USB or TCP" --> G[Gateway service]
    G -- B3 --> MQ[(Broker)]
    MQ -- B4 --> HA[Home Assistant,<br/>other consumers]
    HA -- B5 --> U[People]
    G -- B6 --- C[(Container:<br/>state, history,<br/>secrets)]
    P[Project:<br/>releases, installer] -- B7 --> C
```

### B1: the air and the radio's firmware

**What crosses:** every packet in range. **Trusted:** the firmware's checks: adverts are signed and
must be newer than the stored one; direct messages decrypt only with a contact's shared secret;
channel messages with the channel's secret (the *Public* one is in every firmware). **Not
trusted:** names (anyone chooses one), acknowledgements (a 4-byte code in the clear), the packet
log (logged before any check), channel senders (the name is text).

**Controls:** commands come only from direct messages of allowlisted full keys
([ADR 0009](decisions/0009-inbound-commands-from-allowlisted-contacts.md)), with codes as a second
factor; names are compared as people read them and a taken name is marked; floods of adverts,
messages and malformed frames are bounded per sender and channel; a forged acknowledgement is made
unguessable by `confirm_nonce` and caught by `suspect` where the path allows; positions in adverts
are checked from the packet log only under the radio's own rules
([ADR 0025](decisions/0025-positions-in-adverts-checked-from-the-packet-log.md)); the gateway's own
adverts never carry a position, and one it is asked for goes zero hop, at most every 10 minutes,
and not while the radio's clock is ahead
([ADR 0033](decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)). While
*Enrolling* is open the radio advertises by itself the same way, every 10 minutes, and once after
its name changed where the managed profile writes to it; by itself at most 12 times in any
24 hours, each advert's time on disk before it goes, so that a restart, even in a loop, never
grants one more
([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)). A device the
household adds during the window is asked again at each of its signed adverts while it lasts,
also within its own flood gap, but once per advert and within the gateway's 4 floods an hour, so
a device that advertises often, or adverts relayed many times, cost no more airtime than the
schedule allows. The advert
carries the radio's clock, set from the host's: the host's clock must be right (NTP).

**Remains:** jamming; a contact that keeps the radio busy (the radio acknowledges before the
gateway sees the message); acknowledgements the firmware does not authenticate.

### B2: the radio and the gateway

**What crosses:** the companion protocol's frames, unauthenticated and unsigned. **Trusted:** the
radio is the gateway's only source of truth about the mesh. **Not trusted:** the content of
frames (the decoder is strict and total) and, over TCP, that the other end is the radio.

**Controls:** USB by default; TCP only with `tcp_unauthenticated = true`, a warning everywhere it
is set up and the contested link reported (`radio_link_contested`); the clock is written only
within plausible bounds; a code shows that the sender's app made it in its time window,
whatever frames arrive, but does not bind the text ([design §7.4](design.md#74-residual-risks)).

**Remains:** over TCP a host on the radio's network can export the private key and act as the
radio; a second client of the radio can change its table unseen ([design §7.4](design.md#74-residual-risks)).

### B3: the gateway and the broker

**What crosses:** requests in, events and documents out. **Trusted:** the broker's ACL decides who
may write the gateway's topics; the gateway has no notion of a sender on the bus. **Not trusted:**
the content of requests (sizes, targets and keys are checked) and anything another client writes
on the gateway's own topics.

**Controls:** a login and TLS are expected (warnings, the anonymous probe of
`check-config --broker` and `doctor`, commands refused over an open broker without
`insecure = true`); forged retained documents are restored; a random client id per start; only
configured targets and known contacts receive; rate limits, a bounded queue, the airtime budget.
MQTT 5's user properties name the publisher but prove nothing ([mqtt-api](mqtt-api.md#mqtt-5)).

**Remains:** a client the ACL allows to write `command` triggers automations; a forged document
shows until it is restored, and while the gateway is offline as long as the forger likes. With
`[homie] enabled`, a second connection publishes the Homie device and takes texts on
`homie/<device>/<key>/send/set` as on `contacts/<key>/send` ([mqtt-api](mqtt-api.md#homie-homiehomie_device));
what another client writes on the device's topics is not restored, so only the ACL keeps its
values true. The drafts of Home Assistant's chats are retained until they are sent, emptied after
15 minutes or cleared at a clean stop: a client that may read `<base>/<node>/#` reads them, and
one that may write a draft's request topic sends it
([drafts](mqtt-api.md#drafts-of-home-assistants-chats-homeassistantdraftkindchat)). A client that
may write `advert/send` makes the radio advertise its name and key to the radios in direct range,
at most every 10 minutes ([advert nearby](mqtt-api.md#advert-nearby-advertsend-and-advert)), and
can open *Enrolling*, whose window does that by itself, within the 10 minutes and 12 adverts a
day ([Enrolling](mqtt-api.md#enrolling-advertsend-with-enrolling-and-enrolling)). The `enrolling`
document tells every client that may read the gateway's topics when a window was open, and the
keys, names, presence and telemetry state of the devices added during it, as their `contacts/<key>`
documents do; a forged one is restored while the gateway runs. A client that may write
`add_contact` while a window is open also includes the device it adds in telemetry, which one that
may write `contacts/<key>/telemetry` can anyway; a key the household excluded stays excluded.

### B4: the broker and Home Assistant

**What crosses:** discovery documents (templates the gateway wrote) and documents (data the mesh
wrote), such as the names of the devices added during *Enrolling*, which reach its switch's
attributes and the recorder as the contacts' names do. **Trusted:** the templates. **Not trusted:**
names and texts from the mesh, which are data: never markup, never templates ([text from the
mesh](development.md#text-from-the-mesh-and-the-bus)).

**Controls:** cards escape mesh text and show it as text, never as a link; device names of the same
name carry key digits; labels show key digits; with `[messages] clean_received`, the default, names
and texts are canonical where they enter ([configuration.md](configuration.md#messages)): without
control, escape or direction characters, without tags outside the three subdivision flags, and with
a character that draws as nothing only alone between two visible ones (`core.untrusted`,
[ADR 0034](decisions/0034-untrusted-text-from-the-mesh.md)); names from the radio are cut to 31
bytes at decode; names that read alike, digits for letters included, compare equal by the UTS #39
skeleton (`AIice`, `A1ice` and `B0b` are marked like `Alice` and `Bob`, and a Cyrillic or Greek
letter with the marks of a Latin one like that letter), and a name that holds a direction override
counts as taken whatever the setting says. The update review asks a file that keeps `false` about
it, and `false` keeps texts as they came
([ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)).

**Remains:** Home Assistant's own pages and its apps show what the gateway publishes, and the
gateway does not control how ([what reaches Home Assistant](home-assistant.md#names-and-texts-from-the-mesh)):

* its more-info dialog makes a link of an attribute that starts with `http`: a message's `text`
  and `sender_name`, and with `heard_nodes = "full"`, the default, the name any radio in range
  gives itself on *New node*;
* with `clean_received = false`, a right-to-left override in a contact's name can make its device
  name read as another contact's, though such a name counts as taken whatever the setting says, so
  its device name carries key digits; Homie's `$name` carries every such character raw, and the JSON
  documents the C1 controls and direction characters, to whatever reads them;
* invisible characters pass where `clean_received` is off; a person does not see them, a language
  model behind Assist reads them. With it on, tags pass only in the three subdivision flags, and a
  text of 150 bytes can still hide about 31 bytes: one character that draws as nothing beside each
  visible character, which only a decoder made for it reads back (#179);
* an automation that forwards a mesh text to a phone hands it to the companion app, which renders
  HTML in a message and acts on a message that is one of its command words.

### B5: Home Assistant and its users

**What crosses:** every entity to every user. **Trusted:** Home Assistant's users are the
household. **Not trusted:** that every user should act on the radio.

**Controls:** controls that can be switched off (`controls`, and `radio_controls` for *Send
advert nearby*, *Enrolling* and *Enrolling: 30 minutes more*, which every user may use while it
is on; Enrolling grants nothing beyond that button and the switch *Telemetry*), targets that can
be hidden; the guide explains Home Assistant's user model
([shared households](home-assistant.md#shared-households)).

**Remains:** Home Assistant exposes some new entities to its conversation agent by default, among
them the switch *Enrolling*, which a spoken request can then switch, and the temperature and
humidity sensors of companions' telemetry, named after the contacts' devices; an agent backed by a
language model reads those names, which their owners chose. The guide says how to keep them out
([names and texts from the mesh](home-assistant.md#names-and-texts-from-the-mesh)).

### B6: the service, the container and the host

**What crosses:** the device node, the state directory, the configuration and secrets. **Trusted:**
root of the container and the host. **Not trusted:** the service itself, which runs as its own
user in a tight systemd sandbox.

**Controls:** the state directory 0700; the configuration 0640; the broker password and the code
secrets in files of their own (0640, for the service's group), as systemd credentials that root
alone reads only with a drop-in ([deployment](deployment.md#4-operations)); backups without
secrets unless asked;
automatic security updates in the container ([deployment](deployment.md#4-operations)). The state
file's section `enrolling` holds no position: the window's times, those of the radio's adverts,
the radio's own key and name, and the keys of the devices added during the last window, with
when ([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)).
With the update review
([ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)): an
update's staged, verified program reviews the configuration before it switches; an unattended
run without a review answer changes nothing the file sets; a change that grants, widens or deletes
needs an answer that names it, and a changed default that grants or widens is written with its old
value; the service still cannot write its configuration.

### B7: the project and its users

**What crosses:** releases, the installer, the documentation. **Trusted:** the maintainer's
account and GitHub. **Not trusted:** a download that is not the attested one.

**Controls:** releases built twice and attested; immutable releases and a protected tag; the
installer pins the digests of what it fetches; code owners and a reviewer's checklist; the agent's
inputs named ([SECURITY.md](../SECURITY.md), [development.md](development.md)).

**Remains:** one maintainer reviews the agent's pull requests; required reviews and a second
identity are the maintainer's to set up.

## What attackers would want

Each leaf names what stands in the way now.

```text
Run an automation in the home (A1)
├─ a command from a direct message
│  ├─ hold an allowed sender's key (T4) ............... codes, 5 guesses an hour; confirming automations
│  ├─ a look-alike the household added (T2) ........... look-alike memory; codes
│  ├─ replay a recorded command ....................... timestamp ledger; repeat memory; codes serve once
│  └─ be the radio over TCP (T5) ...................... USB; codes, 5 guesses an hour
├─ publish a `command` event (T6) ..................... the ACL; no commands over an open broker
└─ a forged position for a presence automation (T6) ... the ACL; restored documents

Make the household believe an alert arrived (A2)
├─ forge the acknowledgement (T1) ..................... confirm_nonce; suspect; an answer as proof
├─ read the suffix on the broker, then forge (T6) ..... the suffix published only after the end
├─ be the radio over TCP (T5) ......................... USB
└─ publish a `delivery` event (T6) .................... the ACL

Learn where someone is (A3)
├─ read the broker or Home Assistant (T6, T7) ......... the ACL, TLS; controls and recorder settings
├─ read the state or the history (T9) ................. the sandbox, 0700
├─ positions in the companion's adverts (T1) .......... the advert check warns
└─ ask the companion yourself (T1, T3) ................ the companion's own settings

Take over the radio (A5, A6)
├─ its TCP port (T5) .................................. USB; tcp_unauthenticated; contested link
└─ make it add a contact over the air (T1) ............ the managed profile adds contacts by hand

Deny alerts or presence (A2, A3, A11)
├─ jam (T1) ........................................... none
├─ flood adverts or messages (T1, T3) ................. bounds per node, sender and channel
├─ keep the radio busy with direct messages (T3) ...... remove the contact; see below
├─ spend airtime on answers to replays (T1) ........... reply off by default; repeat memory; rate limits; budget
├─ take the client id, clear documents (T6) ........... random id; the ACL; restored documents
├─ request adverts over and over (T6, T7) ............. one in 10 minutes; messages first; budget; radio work limited
├─ keep Enrolling open (T6) ........................... 12 adverts a day; one in 10 minutes; budget
└─ push the radio's clock ahead (T12) ................. clock bounds; the offset in `state`
```

## Residual risks

The full list is [design §7.4](design.md#74-residual-risks). The ones this model weighs most:

* **A contact can keep the radio busy.** The radio acknowledges every direct message before the
  gateway sees it, and its own transmit limit then delays everything else it sends, alerts
  included. The gateway bounds what such messages produce, not what the radio spends (SEC-013);
  remove a contact that floods.
* **A 6-byte prefix collision costs money, not genius.** About 2⁴⁸ ≈ 2.8 × 10¹⁴ Ed25519 key
  generations: some 180 years of one CPU core, months of one GPU, days for a hundred GPUs; a few
  thousand to a few tens of thousands of euros at 2026 cloud prices. A look-alike still has to be
  added by the household, and blocks rather than commands a sender with a code secret.
* **Acknowledgements are the firmware's weakness.** Only an acknowledgement authenticated with the
  secret the radios share would make `confirmed` a proof; that is for the MeshCore project.
* **The broker's ACL is the only guard of the bus.** The gateway warns about an open broker and
  restores its documents; it cannot tell a forged event from its own.
* **A kept security recommendation keeps the weaker setting**
  ([ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)). An
  administrator may answer *Keep mine*; the review records it in `[settings] kept`, and *Settings*
  shows it as kept on purpose, but the setting stays as it was.

## Assumptions

1. The radio's firmware is trusted; its interfaces (TCP, the key export, the clock) are the
   gateway's concern because the gateway recommends and automates them.
2. The operator secures the broker; the gateway checks and warns, and refuses commands over an
   open one unless told.
3. Only the gateway writes its topics; it restores what others write, and nothing it publishes
   proves its origin.
4. Home Assistant's users are the household; its controls can be switched off.
5. The host's clock is right; the radio's clock is written only within bounds.
6. The mesh is mostly benign; what it can produce is bounded per node, sender and channel.
7. The texts automations send need not be secret, but should not be predictable where
   `confirmed` matters (`confirm_nonce`).

Where the data goes and for how long: [privacy.md](privacy.md).
