---
status: accepted
date: 2026-12-04
decision-makers: maintainers
---

# Untrusted text from the mesh, canonical where it enters and encoded at every sink

## Context and Problem Statement

Other people choose the names and texts that come from the mesh. Anyone in range gives a radio
any name, and the gateway keeps it for every heard node
([ADR 0032](0032-heard-nodes-kept-with-name-signal-and-time-by-default.md)). A contact renames
itself with every newer advert: the firmware copies the advert's name over the stored one
(`src/helpers/BaseChatMesh.cpp:191`; every firmware line here is at companion-v1.18.0). Anyone
with a channel's secret writes any name before a channel text (`core/model.py:118-127`; every
line of the gateway in this section is at 2.2.0, `b02a3d8`). The firmware checks neither the
bytes nor UTF-8 of a text (`examples/companion_radio/MyMesh.cpp:461, 577`: "TODO: UTF-8 ??").

The gateway hands these strings to sinks it does not control: Home Assistant's own pages (device
names, attributes, the logbook, the more-info dialog), Homie, terminals that read the broker, the
companion apps, and a language model behind Assist. Up to 2.2 the design keeps text as it came and
lets consumers escape it. `[messages] clean_received`, off by default, is the opt-in for consumers
that cannot (design §11.1 of 2.2, SEC-017).

An audit of #179 ran a hostile corpus (84 strings, 8 raw byte strings) through the real code of
2.2.0rc2, through Home Assistant 2026.11.0 and through the Markdown pipeline of the frontend it pins
(20261028.4). A second pass verified each finding. It found no injection path: no mesh string
becomes a topic, an ID, a template, YAML, HTML, Markdown, SQL, a file name or a terminal escape
where the gateway writes it. What reaches the household is look and bytes. With the default,
control, escape and direction characters reach Home Assistant's device names, the JSON documents
and Homie's `$name`. A right-to-left override makes a contact read as another contact in Home
Assistant, without the key digits that a taken name gets.

The rules for such text live in five places in 2.2:

* `core/text.py:199-231`: `_clean` and `_DIRECTION` for outgoing texts, reused by
  `clean_received` and `clean_name`;
* `core/contacts.py:120-225`: `_UNSAFE`, `INVISIBLE`, `COPY_INVISIBLE`, the look-alike table of
  `name_key` and the labels' `_shown`;
* `cli/common.py:83-109`: `_safe_text`, `_json_text` and their own `_UNSAFE`;
* the macro `m()` of `dashboard.yaml`, written out in each of the 43 Markdown cards that print a
  value (line 18 and its copies); the test of rule 19 ties it to `COPY_INVISIBLE`;
* `cli/history.py:28, 131-141`: the CSV formula guard.

Each new sink adds a place. 2.3 and 2.4 add several: the heard-node page, the replace fold,
*Enrolling*'s list of new devices, findings that name a contact, and the maintenance port's card
with the app name a client sends. Where does the gateway make untrusted text safe for every sink,
what does it keep, and what is the default?

## Decision Drivers

* No text from the mesh becomes code or markup in any sink, whoever sent it (OWASP's contextual
  output encoding).
* The sinks the gateway does not control receive a bounded repertoire: no control, escape or
  direction characters, and nothing hidden from people beyond a small bound. MQTT 5.0 says that
  UTF-8 strings should not include U+0001–U+001F and U+007F–U+009F (§1.5.4); Homie requires UTF-8
  without a byte order mark.
* Legitimate content stays readable: emoji sequences (UTS #51), every script with its marks,
  right-to-left letters. #179 asks for it.
* A name that reads like another one is marked, also for the look-alikes a household meets
  (`AIice`, `A1ice`, `B0b`).
* One definition, so that the dashboard, Home Assistant's pages, the command line and the
  documents show the same name, and a new sink cannot miss a rule.
* A setting keeps its meaning within a major version
  ([compatibility](../development.md#compatibility)).
* Checks that cannot go stale unnoticed. The manual check of the frontend's pipeline in 2.2 still
  rebuilds frontend 20260930.2 (`tests/manual/markdown_pipeline.mjs:3`); Home Assistant 2026.11.0
  pins 20261028.4 (`homeassistant/components/frontend/manifest.json`).

## Considered Options

* One module: text canonical where it enters the core, by default; every sink encodes as today
* Today's split: every sink encodes; `clean_received` stays an opt-in
* Cleaning at each sink that leaves the gateway, instead of at the entry
* A strict repertoire: ASCII names, or the identifier profile of UTS #39
* Names canonical whatever `clean_received` says, already in 2.3

## Decision Outcome

Chosen option: "one module", because it is the only one that bounds what every sink receives,
keeps emoji and every script, and keeps the meaning of `clean_received = false` until 3.0.

### The module

`core/untrusted.py` is pure and uses the standard library only. It holds every rule for text the
gateway did not write: names and texts from the mesh, and texts and contact links from the bus.
Sinks take such text only through it. The sets of the five places above move into it, and their
users import them from there. `name_key` stays in `core/contacts.py`, beside the labels and the
look-alike tables, and takes every class it uses from the module.

| Part | What it does |
| --- | --- |
| `canonical_text(text)` | A message text as the gateway publishes, keeps and sends it: the repertoire below. Idempotent, never longer. |
| `canonical_name(name)` | `canonical_text` on one line: line breaks as spaces, a run of spaces as one, none at either end. Possibly empty. |
| `shown(text)` | A line for a label or a CSV cell: `canonical_name`, then each control, format or separator character left a space, except those `kept_in_line` names; single spaces. |
| `kept_in_line(text)` | The format characters a line keeps: a joiner inside a sequence and the tags of a valid subdivision flag. |
| `csv_cell(text)` | `shown`, then the formula guard. |
| `reorders(name)` | Whether a name holds an explicit direction embedding, override or isolate: such a name counts as taken. |
| `decoded(data)` | Bytes from the radio as text: U+FFFD for what is not UTF-8, nothing for a sequence cut at the end. |
| Named classes | `DROPPED`, `LINE_BREAKS`, `SPACES`, `LINE_UNSAFE`, `KEPT_JOINERS`, `DIRECTION_MARKS`, `DIRECTION_FORMATTING`, `BOUNDED`, `VARIATION_SELECTORS`, `IDEOGRAPHIC_SELECTORS`, `INVISIBLE`, `COPY_INVISIBLE`, `MARK_CAP`, and `UNICODE_VERSION`, the version they are written from. `name_key`, contact links (`protocol/links.py`), the command line, the dashboard's `m()` (by the test of rule 19) and the tests read them here. |

### The repertoire

`canonical_text`:

* drops the C0 controls except the line feed, DEL and the C1 controls. A tab becomes a space, CR
  and CR LF a line feed, as `_clean` did;
* turns VT, FF, NEL, U+2028 and U+2029 into a line feed (`canonical_name`: a space);
* drops the nine explicit direction formatting characters, U+202A–U+202E and U+2066–U+2069
  (UAX #9; the set of Trojan Source, CVE-2021-42574), the byte order mark U+FEFF, the interlinear
  annotation characters U+FFF9–U+FFFB, and the default-ignorable code points that Unicode 15.1.0
  leaves unassigned, which draw as nothing and mean nothing yet;
* drops the tag characters U+E0000–U+E007F, except in the three subdivision flags of RGI emoji:
  England, Scotland and Wales, each U+1F3F4, its tags and U+E007F (`emoji-sequences.txt` 15.1).
  Any other run of tags is dropped whole with its cancel tag, and U+1F3F4 stays a black flag. Tags
  hide text from people, not from a language model: a free run would carry a hidden sentence (up
  to 38 ASCII characters in 160 bytes, 4 bytes each);
* keeps a character that draws as nothing only alone between two visible characters: the
  default-ignorable format characters (the soft hyphen, the zero-width space, the joiners, the
  direction marks, the word joiner, the invisible operators, the deprecated and the shorthand
  format characters, the musical controls), the grapheme joiner, the Khmer inherent vowels and
  the Hangul fillers (`BOUNDED`). So a joiner inside an emoji sequence or a word stays. One
  direction mark (LRM, RLM, ALM) may also stand alone at an edge of a text or a line, or beside a
  space, where it decides on which side a `!` or a `-` of a right-to-left text shows (#198);
* keeps at most one variation selector after a visible base, never after a space, a line feed,
  the start or another such character; VS17 to VS256 only right after a unified ideograph
  (`Unified_Ideograph` of Unicode 16.0, written out);
* keeps at most 30 combining marks after one base character: the bound of UAX #15's stream-safe
  format (§13);
* makes a run of spaces of any kind (Zs) and braille blanks, which draw as a space, its first
  character, and leaves no space at either end of a line;
* keeps everything else. That includes emoji with their joiners, variation selectors, skin tones,
  keycaps and regional indicators, every script with its marks, and right-to-left letters. Every
  sequence Unicode defines stays.

It does not normalise: a text keeps the code points that came. `name_key` normalises, for the
comparison only. After these bounds a text of 150 bytes can still hide about 31 bytes, one
character that draws as nothing beside each visible one, which only a decoder made for it reads
back; the threat model's B4 says so.

### Lengths and the codec

The codec stays faithful: bytes become text, with U+FFFD for what is not UTF-8. Names are bounded
where they are decoded:

* The radio's own name from `SELF_INFO`, a contact record's name, a heard node's name from its
  advert and the sender a channel text claims are cut to the radio's bound of 31 bytes, between
  whole characters (`cut_utf8`, #199). A name that ends inside a UTF-8 sequence, because a sender
  or an app cut it to its bytes, loses that sequence instead of ending in U+FFFD (`decoded`). A
  message's text cut inside a character keeps its U+FFFD: the rule is for names.
* A claim whose first character alone is longer than 31 bytes (a long joined emoji, a letter with
  many marks, a black flag with a run of tags) claims no name, and the text stays whole. With
  `clean_received` the claimed name takes `canonical_name` after its cut, since the cut may leave
  a character that draws as nothing at its end; with `false` it stays as it came, cut.
* companion-v1.18.0 cuts its own name at a whole character in an advert only
  (`src/helpers/AdvertDataHelpers.cpp:21`). `CMD_SET_ADVERT_NAME` keeps 31 bytes of a name another
  app set, without a UTF-8 check (`examples/companion_radio/MyMesh.cpp:1259-1263`), `SELF_INFO`
  sends all of them (`:1114`), and a channel text gets them all before it (`:1192`;
  `src/helpers/BaseChatMesh.cpp:523-527`). So the room of a channel text counts the bytes the
  radio holds of its name, a sequence cut at the end included, not those of the decoded name.
* `contact_name` (`core/text.py`) is the name an add writes to the radio's table: composed (NFC),
  `canonical_name`, cut to 31 bytes between whole characters, and `canonical_name` again, since
  the cut may leave a character that draws as nothing at its end.

The module never lengthens a text and caps the marks. Each sink keeps its own cut: 31 bytes for
the radio's table, 32 characters for a slug, the text room for a draft.

### Where text enters

With `clean_received`, the module applies where text enters the core:

* the radio's records and adverts, the heard nodes restored from the history and the documents
  the state file kept (the observer);
* the recent messages the observer takes from the history for the retained `history` document,
  at the start and when the published channels are set: up to 50, which Home Assistant reads
  into the attributes of *Message history*. Their texts take `canonical_text`, and the names they
  carry `canonical_name`, when they are published, in both directions. The stored rows stay as
  they are. Without this entry the `history` document would show the messages kept under 2.2
  until 50 newer ones pushed them out: a received text as it came, a sent message's contact named
  as the radio's table had it then, and a text an automation relayed with its tags;
* the inbox: the text, after the command is judged, and a command's arguments, which are the
  same untrusted text (#176); the sender's name; the name a channel message claims, after its
  cut;
* the refusals the state file kept, and a removal's result.

Commands are judged on the text as it came
([ADR 0009](0009-inbound-commands-from-allowlisted-contacts.md)).

What the gateway sends and writes to the radio follows the same rules, whatever the setting says:
a text to send (`prepare_text`), so an automation that relays a stranger's text sends no hidden
tags, and a name from a contact link or card (`contact_name`). The name a link or card claims is
made what an add writes where the link or card is parsed (`protocol/links.py`), once and whatever
the setting says: it is a name from the bus on its way to the radio. So every result of the
request names it so, a refusal and an add ended by a bug as well as the added contact's event. A
claim drawn as nothing alone claims no name: an add writes the key's first 12 digits, and a result
says `null` until `added` names the record.

### What each sink does

| Sink | Its encoding (2.2) | With this record |
| --- | --- | --- |
| MQTT documents and events | JSON (`mqtt/payloads.py:22-23`, `views.py:45-46`); topics carry keys, aliases and indices, never a name | values canonical by default; keys and types unchanged |
| Homie | `$name` as UTF-8 (`mqtt/homie.py:315-317`) | canonical by default |
| Home Assistant device names | the name, with 8 key digits when `name_key` finds it taken (`mqtt/contact_devices.py:435-443, 823-836`) | canonical by default; `name_key` with the skeleton, and a name that `reorders` counts as taken (below) |
| Home Assistant's select *Add heard node* | a label: 12 and 8 key digits, then the name (`core/contacts.py:208-225`) | `shown` keeps emoji sequences whole |
| Home Assistant attributes and events | the published values; no entity's state carries text from the mesh, except a select's option: a label of at most 75 characters (a state holds 255, `homeassistant/const.py:61` in 2026.11.0) | — |
| Home Assistant's more-info dialog | the frontend makes a link of an attribute that starts with `http` | accepted and documented (2.2.1); by default no direction override reorders a link's text any more |
| Entity IDs, unique IDs, event types | slugs of `[a-z0-9_]`, at most 32, fixed at first appearance (`mqtt/contact_devices.py:838-844`); keys; fixed lists | — |
| Dashboard | `m()` removes controls and invisible characters and escapes; a value only on a line that opens an HTML block, or in `ha-qr-code`'s `data` attribute (guard tightened in 2.2.1) | `m()`'s class is the module's `COPY_INVISIBLE` (rule 19); the frontend's pipeline checked in CI (below) |
| Command line | `_safe_text`, `_json_text` with their own `_UNSAFE` (`cli/common.py:83-106`) | `LINE_UNSAFE` of the module (controls, format characters, line and paragraph separators): a space in a line, which keeps the spaces that align its columns, and a `\u` escape in JSON, which keeps the value exact; both keep what `kept_in_line` names, so family emoji and subdivision flags stay whole |
| CSV export | `'` before a cell that starts with `=`, `+`, `-` or `@` (`cli/history.py:131-141`) | `csv_cell`: the first character after leading spaces and after NFKC decides, so a fullwidth `＝` counts |
| Logs | names and texts with `%r`; texts at debug level only | the same for the radio's own name, firmware version and model at each connect, and for the firmware version in the warning about untested firmware |
| History and state file | SQL parameters; JSON | canonical by default; rows kept before stay |
| Installer | names from `probe` in its log; since 2.2.1 never in a whiptail box, which turns `\n` into a line break | the update review ([ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md)) carries no text from the mesh, by test |

### Names that identify

`name_key` (`core/contacts.py`) folds what reads the same. A mark costs a longer device name, never
a refusal: `name_key` only marks (device names, `name_taken`, labels). Its steps, in order:

1. `canonical_name`, whatever `clean_received` says. Only the comparison changes; the name that is
   stored and shown stays as the setting decides. A control character drops out instead of
   counting as a space: `name_key("Al\x01ice")` gave `al ice` in 2.2 and compares as `Alice`
   from 2.3, as the name reads on a screen. `name_key(canonical_name(x)) == name_key(x)` holds by
   construction.
2. Unicode's default-ignorable code points (`INVISIBLE`: variation selectors, Hangul fillers and
   tags among them) left out before the skeleton decomposes the name, so that a grapheme joiner
   cannot keep a mark from its letter.
3. The UTS #39 skeleton as the standard defines it: NFD, the table, NFD. The table holds the 1,454
   entries of `confusables.txt` 15.1.0 whose prototype is made of ASCII letters and digits. 15.1.0
   is the Unicode version of Python 3.13, Debian 13's
   ([ADR 0005](0005-runtime-dependencies-from-the-distribution.md)).
4. NFKD; every format character left out, a space of any kind and the braille blank as a space
   (`SPACES`); 2.2's table of Cyrillic and Greek look-alikes, kept for the two the skeleton does
   not fold to Latin (`κ`, `χ`), so that every name marked in 2.2 stays marked.
5. The skeleton of the case-folded skeleton, with `i` counted as `l`: the skeleton maps a capital
   `I` to `l`, so case folding alone would split `AIice` from `Alice`. Then NFC and single spaces.

So `Alice`, `ALICE`, `AIice` and `A1ice` compare equal, as do `Bob` and `B0b`, and `Home` and
`Horne`; so do `Ilse` and `Lise`, the cost of the fold.

The skeleton comes before compatibility normalisation, not after NFKC: NFKC composes a Cyrillic or
Greek letter with its mark into a code point the table lacks (U+043E, a Cyrillic o, with U+0308
into U+04E7, not `ö`), and turns the long s, which reads as `f`, into `s` and the lunate sigma,
which reads as `C`, into a sigma before the table can map them. After NFKC, a name with a
diacritic, a `C`, a `c` or an `f` could be imitated without a mark.

`tools/confusables.py` writes the table (`core/confusables.py`) from the file, whose SHA-256 it
checks, and prints the digest of the entries it writes. The table's test keeps that digest, so an
entry edited since fails; a second test reads each entry of the shipped table through `name_key`
and finds it equal to its prototype, so a changed step around the table fails too. The Unicode
file itself is not kept in the repository.

A name drawn as nothing alone (a Hangul filler, a braille blank, a variation selector) is no name,
as one of zero-width characters is, instead of one blank name that marks its copies (#89):
canonical text drops what no visible character stands beside, and a device without a name shows
by its key.

An override no longer passes, whatever the setting says:

* With the default, `canonical_name` removes it where the name enters, so a stored name displays
  as it compares.
* With `false`, the stored name keeps it, and a screen may show its letters in another order
  than the key compares: U+202E and `ecilA` read as `Alice` and compare as `ecila`. So a name that
  holds an explicit direction embedding, override or isolate (U+202A–U+202E, U+2066–U+2069)
  counts as taken, whatever its letters (`reorders`): its device name carries the key's 8 digits,
  and a heard node is `name_taken`. It is only a mark; the name stays as it came, so `false` keeps
  its meaning.

### The default

`[messages] clean_received` defaults to `true` from 2.3.0. A changed default is compatible and
listed under *Changed* ([compatibility](../development.md#compatibility)). It is the first default
that changes once the settings registry exists, so the update into 2.3 asks about it
([ADR 0036](0036-the-settings-registry-recommendations-and-the-update-review.md), #186). This
record gives the registry the facts of the change:

| Field | Value |
| --- | --- |
| Key, title | `messages.clean_received`, "Clean names and texts from the mesh" |
| History of the default | `false` (2.0.0, the version that added the key), `true` (2.3.0) |
| Recommended, since, concern | `true`, 2.3.0, security |
| Reason | "Removes control, direction and hidden characters from received names and texts; emoji stay." It also explains the row *Received names and texts cleaned* on the dashboard's *Settings* page, so the review and the page say the same. |
| What the change does | It changes what the gateway publishes and keeps from now on. No stored row is deleted: the messages the history kept before keep their texts and names. At the first start the state file's copies of names are cleaned, as 2.2 does when a household switches it on. It grants no right and publishes nothing more. |

ADR 0036 classes such a change as *neutral* and decides how the update review and an unattended
update treat it. This record decides only the default and what it cleans.

With `false`, texts and names stay as they came, as documented
([mqtt-api.md](../mqtt-api.md#received-messages-received)), and the sinks still encode them.
`name_key` (with the mark of a name that `reorders`), `shown`, the command line's encoders, the CSV
guard, the cut of names at decode and the claim of a link or card read as an add writes it apply
whatever the setting says. Names canonical whatever the setting says is a 3.0 decision, since it
changes the meaning of `false` (#252).

What the household sees after the update into 2.3:

* The update review names the change before anything is written (ADR 0036).
* Device names in Home Assistant lose these characters once. A look-alike's device name gains its
  8 key digits, unless a user renamed the device in Home Assistant. Entity IDs stay.
* The dashboard looks as before: `m()` already dropped these characters. *Add heard node* and the
  command line show family emoji and subdivision flags whole.
* *Message history* and the retained `history` document show the messages kept before the update
  canonical from the first start, received and sent; the history's rows keep them as they came.
* *Settings* shows *Received names and texts cleaned* as on, from the `config` document, explained
  with the sentence the update review gives as its reason.

### The frontend's Markdown pipeline in CI

* The check moves from `tests/manual/` into CI: `make ha-markdown` runs after each pinned Home
  Assistant series' contract tests, with the runner's Node.
  `home-assistant/tests/markdown_pipeline.mjs` rebuilds the Markdown pipeline of each frontend:
  the allow list of `src/resources/markdown-worker.ts`, and marked with `breaks` and `gfm`.
  Frontend 20261028.4 also allows `<picture>` and `<source>`, whose `srcset` it checks part by
  part; the cards write neither.
* `marked` and `xss` come from npm, with `npm ci --ignore-scripts` from a `package-lock.json` per
  series with integrity hashes (`home-assistant/markdown/` and `markdown-2026.11/`), at the
  versions the frontend's `package.json` names: 18.0.14 and 1.0.15 for frontend 20260930.4, 18.1.1
  and 1.0.17 for 20261028.4. They follow the frontend's pins, as paho-mqtt follows Debian's;
  Dependabot does not raise them.
* It reads the cards the dashboard's contract tests render with hostile names and texts: 1,700
  in every language and series. It fails on an element the card's Markdown did not hold as raw
  HTML, and on a URL attribute (`src`, `srcset`, `href`, `poster`, `data` and the like) that the
  template did not write. The tag comparison catches an element whatever its URL.
* A test compares the frontend version each copy of the allow list names with the requirement of
  the installed Home Assistant (`home-assistant-frontend==20261028.4` in 2026.11.0). A new pin
  fails it until the allow list is compared again.
* Node and npm run in CI only. Nothing of them ships. The 2026.11 contract tests themselves had not
  run in CI before (#115); they do now.

### Smaller choices

| Choice | Chosen | Rejected, and why |
| --- | --- | --- |
| Mark cap | 30 per base, the standard's bound | 4 to 8, common in display code: bounds overprinting better, but its effect on legitimate text in every script is not tested; revisit when a household reports overprint or a cut text |
| Confusables | the 1,454 entries whose prototype is ASCII letters and digits, applied as UTS #39 defines the skeleton | the whole table (6,311 entries in 15.1.0): 4,857 entries whose prototype is not ASCII, each a possible false mark, for no case found; every look-alike in the audit poses as a Latin name. The 480 entries NFKC leaves as they are, after NFKC: NFKC turns some look-alikes into other letters before the table can map them |
| Subdivision flags | the three of RGI emoji | every run of tags that spells a CLDR subdivision ID (UTS #51 ED-14a, Annex C): up to 6 hidden letters and digits each, for flags that are not recommended for general interchange and that a screen may show as a black flag |
| Characters that draw as nothing | one alone between two visible characters; a direction mark also at an edge or beside a space (#198) | as they came, but for the joiner rule: a run of them hides text from people. A direction mark only between visible characters: a `!` of a right-to-left text would show on the wrong side |
| Variation selectors | one after a visible base; VS17 to VS256 only after a unified ideograph | VS1 to VS16 only after the bases Unicode lists: the gain is small against the upkeep of version-bound tables (#198) |
| CSV form | `'` before a formula start, as documented ([design §6.9](../design.md#69-command-line)) | a tab inside the quoted cell, OWASP's form against Excel: both change the cell, but an invisible tab hides the guard, and a reader that trims spaces restores the formula; a visible `'` shows it. OWASP notes that Excel may drop the `'` after a save and a reopen; design §6.9 and the deployment guide say so and point programs to `--format jsonl` |
| Command line | its own encoders over `LINE_UNSAFE` | `shown`: it makes runs of spaces single, which breaks a list's columns, and changes the values of the JSON |
| A name a link or card claims | made what an add writes where the link is parsed, whatever the setting says | as it came until the add: a refused add's result carried any length and any character |
| More-info links | accepted as Home Assistant's behaviour, documented in 2.2.1 | a changed `text` (breaking); a character before `http` (changes the data, breaks automations that compare texts) |
| The frontend check | in CI, with npm | by hand: it went stale; in a browser: heavier, and the release's browser check does that part |
| Names a channel message claims (#179 SEC-4) | one "claimed" look for every such name, never a link: a rule for the redesign (#170, #171) in 2.4; no new key | `sender_name_taken`: it would mark every post of the household's own members, whose names match contacts |
| Raw text | none kept | a raw copy in the history: keeps more of strangers; `false` serves a household that wants raw text |

### Findings of the audit of #179

The audit's own numbering, not that of the security review of 2026-11 (SEC-001 and on).
Severities as verified.

| Finding | Severity | Closed by |
| --- | --- | --- |
| SEC-1: control, escape and direction characters reach Home Assistant, the documents and Homie by default; the *New node* event carries any stranger's name | low | the repertoire and the default `true` (2.3) |
| SEC-2: `name_key` misses an override and digit-for-letter look-alikes (`A1ice`, `B0b`, `AIice`) | low | the entry removes overrides by default, and a name that keeps one with `false` counts as taken; the skeleton (2.3) |
| SEC-3: positions not range-checked | low | one validator for adverts, records and telemetry (2.2.1) |
| SEC-4: a name a channel message claims looks like a checked one | low | one "claimed" look, never a link (2.4, with #170 and #171) |
| SEC-5: the more-info dialog links text that starts with `http` | low | documented (2.2.1); accepted |
| SEC-6: companion-app notifications interpret forwarded text | info | the guide's recipe (2.2.1) |
| SEC-7: the check of the frontend's pipeline is stale, partial and manual | low | the rule-1 guard (2.2.1); the check in CI with the version test (2.3) |
| SEC-8: device names keep invisible characters the dashboard drops | info | one class for `m()` and links; names compare without them; canonical text keeps one only between two visible characters (2.3). The rest is accepted: they draw as nothing in both places |
| SEC-9: emoji sequences broken in labels and the command line; a cut name ends in U+FFFD | info | `shown` and `kept_in_line`; names cut at decode between whole characters (2.3) |
| SEC-10: the CSV guard misses a leading tab or CR and fullwidth signs | info | the guard after leading spaces and NFKC (2.3) |
| SEC-11: the documentation claims more than the code does | info | corrected (2.2.1); rewritten to the module (2.3) |
| SEC-12: Assist and its language model read names that contacts chose; tag characters hide text | info | tags only in the three subdivision flags of RGI emoji, and one character that draws as nothing beside each visible one (2.3); the guide's note (2.2.1) |
| SEC-13: combining-mark floods unbounded | info | 30 marks per base (2.3) |

### Consequences

* Good, because every sink outside the gateway's control receives text without control, escape or
  direction characters by default: Home Assistant's pages, Homie, terminals and apps.
* Good, because one module holds the rules, and a new sink takes text only from it. The five places
  become one.
* Good, because emoji and every script stay readable; labels and the command line show emoji
  sequences whole, and the command line's JSON keeps every value exact.
* Good, because `AIice`, `A1ice` and `B0b` are marked like `Alice` and `Bob`, and a Cyrillic or
  Greek letter with the marks of a Latin one like that letter.
* Good, because the frontend check fails in CI when its pipeline or the pinned frontend changes,
  instead of going stale.
* Bad, because texts and names lose characters by default, and the history keeps the canonical
  text. A household that needs raw text sets `false`.
* Bad, because a text can still hide about 31 bytes in 150, one character that draws as nothing
  beside each visible one.
* Bad, because the skeleton also marks names that differ but read alike, such as `Home` and
  `Horne`, and the fold of `i` and `l` such as `Ilse` and `Lise`; a name that differs from another
  only by a control character now compares equal to it. Such a device name gains 8 key digits.
* Bad, because device names change once in Home Assistant where a name held a dropped character or
  a newly folded look-alike.
* Bad, because CI gains a package source, npm, for one check. The lock file's hashes, the skipped
  install scripts and the frontend's own pins bound it.
* Bad, because `false` keeps names raw until 3.0, so the documentation names two behaviours.

### Trust boundaries

None moves, and no entry point is added. B1 the air: names, texts and claimed names stay untrusted;
the module bounds their repertoire and length and decides nothing about who sent them. B2 the
radio's link: over TCP the radio is not authenticated, and its records pass the same entry; its own
name and version reach the log escaped. B3 the broker: the documents carry canonical text by
default; texts and contact links from the bus pass the same rules on their way to the radio. B4
Home Assistant: device names, attributes and events are canonical by default; the more-info dialog
still links text that starts with `http`. B5 its users: the dashboard looks as before; by default
Assist reads no tags but those of three flags, and at most one character that draws as nothing
beside each visible one. B6 the container: the history and the state file keep canonical text by
default. B7 the project: npm packages run in CI only, pinned by hash. The threat model's controls
and remains of B4 say so.

### Confirmation

`tests/hostile_corpus.py` holds one corpus with neutral examples, a legitimate set (emoji
sequences, flags, scripts with marks, right-to-left letters), hostile sets and raw bytes. It feeds
the unit and Hypothesis property tests of the module and the codec, over `st.text()` and, through
the decoder, `st.binary()`. Each rule has a test of its own:

| Rule | Test |
| --- | --- |
| No character of `DROPPED` in canonical text, a name, a line or a CSV cell | `tests/test_untrusted.py::test_no_dropped_character_reaches_a_sink` |
| Tags only in the three flags; what draws as nothing alone; one selector; spaces | `tests/test_untrusted.py::test_canonical_text_keeps_the_bounds` |
| Overrides, runs of tags and floods of marks go (the cap of 30) | `tests/test_untrusted.py::test_hostile_text_loses_what_hides_or_steers` |
| Idempotent, never longer, a name on one line | `tests/test_untrusted.py::test_canonical_text_is_idempotent_and_never_longer` |
| Legitimate text stays as it came | `tests/test_untrusted.py::test_legitimate_text_stays_as_it_came` |
| A name loses a sequence cut at the end | `tests/test_untrusted.py::test_bytes_from_the_radio_decode_without_a_cut_sequence` |
| A text keeps the U+FFFD of a cut sequence | `tests/test_codec.py::test_a_text_cut_inside_a_character_keeps_the_replacement_character` |
| Names from the radio cut to 31 bytes | `tests/test_untrusted.py::test_names_from_the_radio_are_cut_to_its_bound` |
| A claim with no whole character within the bound claims none | `tests/test_untrusted.py::test_a_claim_with_no_whole_character_in_the_bound_is_no_claim` |
| A claimed name canonical after its cut with the setting | `tests/test_inbox.py::test_a_claimed_name_is_at_most_31_bytes_and_canonical_when_asked` |
| The room of a channel text counts the bytes the radio holds | `tests/test_outbox.py::test_channel_limit_counts_the_bytes_the_radio_holds_of_its_name` |
| Received texts canonical with the setting, as they came without | `tests/test_inbox.py::test_received_texts_are_published_cleaned_only_when_asked` |
| A command's arguments as its text | `tests/test_inbox.py::test_a_commands_arguments_are_published_as_its_text_is` |
| The `history` document canonical in both directions; rows unchanged | `tests/test_observer.py::test_the_history_document_shows_the_messages_kept_before_canonical_both_ways` |
| A link's or card's claim as an add writes it | `tests/test_links.py::test_a_claimed_name_is_parsed_as_an_add_writes_it` |
| An add that wrote nothing names that claim, also one the radio refused | `tests/test_contact_manager.py::test_a_request_that_ends_unwritten_names_its_claim_as_an_add_writes_it` |
| A heard node's name written as an add writes it, with `false` too | `tests/test_contact_manager.py::test_a_heard_nodes_name_is_written_as_an_add_writes_it_whatever_the_setting` |
| `name_key` starts with `canonical_name` | `tests/test_untrusted.py::test_a_name_compares_as_canonical_text_shows_it` |
| The skeleton table is the tool's, by its digest | `tests/test_untrusted.py::test_the_skeleton_table_is_the_one_the_tool_makes` |
| Each entry of the table reads as its prototype | `tests/test_untrusted.py::test_each_entry_of_the_skeleton_table_reads_as_its_prototype` |
| Look-alikes compare equal | `tests/test_untrusted.py::test_names_that_read_alike_compare_equal` |
| Distinct names stay apart | `tests/test_untrusted.py::test_names_that_differ_stay_apart` |
| The fold of `i` and `l` | `tests/test_contacts.py::test_names_are_compared_as_a_person_reads_them` |
| A name drawn as nothing is no name | `tests/test_contacts.py::test_a_name_drawn_as_nothing_is_no_name` |
| A device name that reorders or imitates another gets key digits | `tests/test_contact_devices.py::test_a_name_that_reorders_or_imitates_another_gets_the_key_digits` |
| A heard node whose name reorders is `name_taken` | `tests/test_views.py::test_a_name_that_reorders_is_always_taken` |
| A label or line keeps emoji sequences and flags whole | `tests/test_untrusted.py::test_a_line_keeps_emoji_sequences_and_flags_whole` |
| A line holds no character a terminal obeys | `tests/test_untrusted.py::test_a_line_holds_no_character_a_terminal_obeys` |
| The command line's lines and JSON write none, and the JSON stays exact | `tests/test_untrusted.py::test_the_command_line_writes_no_character_a_terminal_obeys` |
| The CSV guard | `tests/test_untrusted.py::test_a_csv_cell_that_reads_as_a_formula_is_text` |
| The radio's own name, version and model in the log | `tests/test_session.py::test_the_radios_own_name_is_logged_escaped` |
| The untested firmware's version in the log | `tests/test_profile.py::test_untested_firmware_is_only_observed` |
| Each copy of `m()` removes the module's class (rule 19) | `tests/test_dashboard.py::test_m_removes_the_controls_and_the_gateways_invisible_characters` |
| The frontend's pipeline on every card | `make ha-markdown` in CI, after each series' contract tests |
| Its allow lists follow the frontend Home Assistant pins | `home-assistant/tests/test_dashboard.py::test_the_markdown_pipeline_follows_the_frontend_home_assistant_pins` |
| The default `true`, its history and its recommendation | `tests/test_settings.py::test_a_key_whose_default_changed_recommends_the_new_default` |
| The change is neutral: taken without a question by an unattended update | `tests/test_review.py::test_a_changed_default_the_file_does_not_set_changes_now` |
| The update review carries no text from the mesh | `tests/test_review.py::test_no_item_carries_text_from_the_mesh` |
| *Settings* explains the setting with the review's reason | `tests/test_dashboard.py::test_settings_explain_the_cleaning_of_received_text_with_the_reason_it_is_recommended` |
| *Settings* gives that reason once while its recommendation is open | `home-assistant/tests/test_gateway.py::test_settings_mark_open_and_kept_recommendations` |

The snapshot of the public interfaces records the changed default.

End to end, a scan of every publication on the emulated radio, fed from the corpus, follows before
2.3.0 (#254): with the defaults every payload parses strictly and holds no character of `DROPPED`,
Homie's `$name` included; topics stay ASCII; no log record holds a raw control character; the
history holds the canonical text. With `false`, texts as they came. A history written with
`false`, then a start with `true`: the `history` document holds no character of `DROPPED`, and the
rows in the history are unchanged. In the Home Assistant contract tests of both series, the
corpus as contacts with devices: the registry's device names hold no character of `DROPPED` and
keep the legitimate emoji; `AIice`, `A1ice` and `B0b` get key digits; with `false`, a name that
holds U+202E gets key digits too. Until then the contract tests render hostile names and texts
of their own in every card. A new sink joins the scan.

Mutation checks, by hand at acceptance. Each of these changes fails a test: the direction formatting
characters left out of `DROPPED`; no mark cap; an entry of the skeleton table edited; no fold of `i`
and `l`; NFKC before the skeleton; the CSV guard without NFKC or without its strip; no mark for a
name that reorders, among device names or heard nodes; the sent messages of the `history` document
as kept; the room of a channel text from the decoded name; a link's claim, a label's or a heard
node's name as it came; the key's digits in a result for no claimed name; the uncut claim when no
whole character fits; the claimed name not canonical after its cut; a command's arguments as they
came; `%s` for the radio's name or version; `LINE_UNSAFE` without format characters, or either
command-line encoder with controls only; the *Settings* row with a text of its own, or with its
reason again as *Why*; a run of tags kept. The run at acceptance is in its pull request.

## Pros and Cons of the Options

### One module, canonical at the entry by default

* Good, because what leaves the gateway has one bounded repertoire, for every consumer.
* Good, because the encoders at the sinks stay: two independent controls.
* Good, because the same name reads the same everywhere.
* Bad, because the default deletes characters from what is published and kept.

### Today's split

* Good, because nothing changes, and texts stay as received for automations.
* Bad, because the sinks the gateway does not control receive raw characters by default (#179
  SEC-1).
* Bad, because five sets drift apart (#179 SEC-8, SEC-9), and each new sink must repeat the rules.

### Cleaning at each sink that leaves the gateway

* Good, because the history and the state file would keep text as it came.
* Bad, because each adapter repeats the rule, and one name differs between sinks.
* Bad, because the documents, one source for every front end
  ([ADR 0015](0015-provider-neutral-documents-on-the-bus.md)), would still carry raw text to the
  consumers the gateway does not know.

### A strict repertoire

* Good, because it leaves the least to interpret, and UTS #39's identifier profile is a standard.
* Bad, because it drops the emoji and scripts that #179 asks to keep. A name here is a person's
  label, not an identifier in a program.
* Bad, because ASCII exists already where it is needed: `ascii_only` for radios that cannot draw
  more.

### Names canonical whatever `clean_received` says, now

* Good, because device names and Homie would be safe also where a household set `false`.
* Bad, because it changes the meaning of `false` in a minor version, which is breaking
  ([compatibility](../development.md#compatibility)).

## More Information

The maintainer decided on 2026-11-15 (#179): positions off the globe are no position, in 2.2.1;
`clean_received` defaults to `true` in 2.3, and households are advised to set it now; names cleaned
whatever the setting says is a 3.0 decision; the check of the frontend's Markdown pipeline runs in
CI, with npm packages. The repertoire, the cap of 30 and one look for claimed names follow the
recommendations the maintainer accepted the same day. So does ADR 0036's rule that *deletes* means
stored data, which lets the flip reach unattended installations too. On 2026-12-01 the maintainer
decided that a direction mark may stand at an edge and that runs of any spaces are one (#198), and
that names are cut at decode to the radio's bound (#199).

This record amends [ADR 0005](0005-runtime-dependencies-from-the-distribution.md), which carries a
dated line: npm packages for one check in CI, none in production.

2.2.1 carries the parts of #179 that change no default: the range check (SEC-3), the guard of
rule 1 (SEC-7), and the documentation of SEC-5, SEC-6, SEC-11 and SEC-12. This record brings the
rest in 2.3.0a1, right after the settings registry, so the update into 2.3 asks about its own
changed default. SEC-4 follows with the redesign in 2.4.

New sinks take their text from the module: the heard-node page (#173), the replace fold (#167),
the labels of former contacts (#166), the findings that name a contact (#185), *Enrolling*'s list
of new devices, and in 2.4 the maintenance port's card with the app name a client sends (#187).
Command words stay ASCII, and their arguments stay untrusted text (#176). If the household
overrides of the settings registry come (an open decision), a radio name set from Home Assistant
passes `contact_name` like a contact link's.

Sources: [threat model](../threat-model.md), B1 to B4;
[development.md](../development.md#text-from-the-mesh-and-the-bus);
[configuration.md](../configuration.md#messages); MeshCore companion-v1.18.0 for the firmware lines;
Home Assistant 2026.11.0 and frontend 20261028.4; MQTT 5.0 §1.5.4; the Homie convention; UAX #9;
UAX #15 §13; UTS #39 and `confusables.txt` 15.1.0; `DerivedCoreProperties.txt` 15.1.0 and
`PropList.txt` 16.0; UTS #51 (ED-14a, Annex C) and `emoji-sequences.txt` 15.1; the
`unicode_subdivision_id` of UTS #35 (CLDR); Trojan Source (CVE-2021-42574); OWASP's pages on XSS
prevention, input validation and CSV injection.

Revisit when:

* a household reports a legitimate name or text that the repertoire changes: marks beyond the cap,
  a character that draws as nothing which the rule drops, or a flag beyond the three; or one that
  overprints or reads cut with the marks the cap keeps;
* the skeleton's marks on distinct names become a nuisance, or a look-alike outside Latin poses as a
  household member;
* Home Assistant's frontend changes its Markdown pipeline, starts rendering an attribute as markup,
  or stops linking text that starts with `http`; the version test names each new pin;
* Debian's Python moves to a newer Unicode, or Unicode adds direction, tag or default-ignorable
  characters, or subdivision flags to RGI emoji;
* 3.0: names canonical whatever `clean_received` says, or the switch goes (#252);
* a sink appears that interprets text and takes it from elsewhere than the module.

Revised before acceptance on 2026-12-01 (#179, #198, #199, #89, #115) and on 2026-12-04 (#179,
#199, #176), and accepted on 2026-12-04.

### Amendments

* Amended on 2026-12-05 (#254): the scan that the *Confirmation* announces is
  `tests/test_untrusted_scan.py`. It feeds the corpus, with names at and over 31 bytes and bytes
  that are not UTF-8, to the whole service as `run` starts it, with `clean_received` on, off, and
  on after a start without it: through the emulated radio (contact records, adverts that rename
  contacts, heard nodes, direct messages, channel texts that claim a name, commands, and commands
  of contacts with hostile names that the allowlist does not name, which are refused and kept),
  through the bus (texts to send, one over the radio's room, Homie's `send/set`, a draft and its
  press, *Add heard node* during *Enrolling*) and through the command line (`send`, `contacts add`
  with a link, a card and a label, `remove`, also of a contact whose removal the radio refuses,
  `telemetry` and `advert`). The command sender, a protected contact, has a hostile name, and its
  telemetry event names it. The scan reads the ways out that `WAYS_OUT` in the file names, each
  with its check, and fails when the two differ: each message on the broker, the gateway's log
  records, what the gateway writes to the radio, the history, the state file, the lines of the
  command line and the dashboard's YAML. What this record lets through is written out in the file,
  not taken from `core.untrusted`: the characters canonical text and a line never hold, the bounds
  of the repertoire, the CSV guard, and how a name is decoded from the radio's bytes. So a wrong
  rule there fails the scan as well as a sink that passes it by. The expected names take
  `cut_utf8`, `canonical_name` and `contact_name` from the module, and a line the joiners
  `kept_in_line` names; the written-out rules check what they give. The write of a protected
  contact's favourite flag writes back the name the radio holds. A draft's echo
  (`homeassistant/draft/<kind>/<id>`) hands Home Assistant's text back to its field as it was
  written, also with `true`, and keeps doing so (the maintainer's decision of 2026-12-05). The
  draft is Home Assistant's own text, typed by a person or written by an automation, not text from
  the mesh, which this record is about. This record takes text from the bus on its way to the
  radio (B3), and there the press makes the draft canonical. An echo made canonical would change
  the field under the person's hands while they type. So the *Confirmation*'s "every payload"
  reads "every payload that carries text from the mesh". The scan checks that a draft's echo holds
  only an empty draft, which the gateway publishes, or a text Home Assistant wrote, as written;
  the gateway also cuts a draft to a lower `max` when the radio's room shrinks, which the scan's
  radio does not do. The part in Home Assistant's contract tests, the corpus as contacts in its
  device registry, is not written yet: #297 carries it. The scan checks the device names that the
  discovery carries. The dashboard's cards, which #254 names too, render what Home Assistant's
  states hold, and those come from the messages the scan reads; each copy of `m()` removes the
  module's class (rule 19). The contract tests render hostile names and texts of their own in
  every card, which `make ha-markdown` runs through the frontend's Markdown pipeline, and the
  corpus's names in the *Enrolling* block (`home-assistant/tests/test_enrolling.py`). No test
  renders the whole corpus in every card yet: #301 carries it.
* Amended on 2026-12-05 (#254): Homie's `$name` never starts with U+FEFF, also with `false`.
  The scan found a contact's name kept as it came that started with one, which a reader takes
  for a byte order mark. Homie 5.0.0 forbids one; 4.0.0, which the gateway announces, asks for
  UTF-8 only, so the *Decision Drivers* should read "Homie requires UTF-8, and 5.0.0 no byte order
  mark". The node's name goes without it; one further on stays a character of the name
  (`tests/test_homie.py::test_a_nodes_name_never_starts_with_a_byte_order_mark`). The echo on
  `<key>/send` of a text taken on `send/set` went back as it came, control characters and all.
  Homie 4.0.0 asks for "the assigned and processed payload", so it is now the text composed and
  canonical, as every send takes it whatever `clean_received` says, before `ascii_only` and the
  cut to the radio's limit; a payload that is not UTF-8, which the outbox refuses, has none
  (`tests/test_homie.py::test_send_set_echoes_the_text_composed_and_canonical`).
