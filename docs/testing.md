# Testing

The strategy is described in [design §10](design.md#10-testing-strategy). This page says how to run
the automated tests and how a release is checked ([Release check](#release-check)).

## Automated tests

```sh
make test        # pytest with branch coverage (service subprocesses included); fails below 90 %
make matrix      # make test with each Python of 3.11 to 3.14 (all installed), like the CI matrix
make unit-check  # systemd-analyze verify of the units, without a warning, and their exposure
make check       # lint, types, shellcheck, workflow audit, tests, build, unit check: what CI runs
```

`make unit-check` needs `systemd-analyze` (any systemd-based Linux). It checks the service's unit
and the two units of the daily update check, and fails on any warning `verify` prints about them,
such as a setting systemd ignores, though `verify` itself exits with 0 then.

The property tests (`tests/test_properties.py`) let Hypothesis make up frames, packets, links,
catalogs and configurations for the parsers that read them, 100 per test and run; a failure
prints the smallest input it found and a `@reproduce_failure` line that repeats it. A test that
hangs prints the stacks of every thread after 5 minutes (`faulthandler_timeout`), so that a CI
job that times out still says where it stood.

## Home Assistant contract tests

```sh
make ha-test     # the gateway's documents in a real Home Assistant (needs Python 3.14.2 or newer)
```

`home-assistant/tests/test_contract.py` feeds the discovery document, the state document and the
event payloads, `test_contact_devices.py` the contacts' devices, `test_manage_contacts.py` the
controls that add and remove contacts, `test_telemetry.py` the companions' telemetry (their
readings, states, switch and expiry, a `person` and its presence triggers, the telemetry examples),
`test_adverts.py` the check for positions in adverts (*Position in adverts*, the gateway's sensor,
the event and its example), `test_traces.py` the traces on the map (the map card's own request
against the real recorder, also the generated dashboard's card after a tracker expired), `test_languages.py` the names in another language (the same entity
IDs, unique IDs and attributes in English and in a pseudo-language, a change of language that
renames only display names, a device name the user chose kept) and `test_dashboard.py` the
generated dashboard (loaded as a YAML-mode
dashboard, its Markdown cards rendered as the frontend asks for them, also with hostile names and
texts in every place, the visibility of its cards for a household user, the status line and the
problem cards, the chats' threads, the map's trackers and hint, the guide's script run by a
household user, in English and in a pseudo-language) into the
MQTT integration of the Home Assistant release that
`pytest-homeassistant-custom-component` pins (`home-assistant/requirements.in`; the environment is
installed from the hash-pinned `home-assistant/requirements.txt` into `.venv-homeassistant`, about
900 MB). A card's visibility is decided as the frontend decides it since Home Assistant 2026.10
(`home-assistant/tests/visibility.py` names the frontend's source lines it follows): `screen`,
`user`, `view_columns`, `location`, `time` and a `state` with an attribute in the test, every
other condition sent to Home Assistant's `subscribe_condition` as a user who is no administrator;
an error there hides the card. A card shows only with every card, stack, conditional row and
section above it (`Viewer.shown`): a section whose cards all hide is hidden, and a Markdown card
that may be empty hides by its condition of its own content while it renders nothing (the
generator writes that condition in place of `show_empty: false`, development.md rule 21). `test_helpers.py` checks these
helpers and `cards()`, which finds a page's cards by its path, a chat page's alias or a contact's
key. The chats' cards read the gateway's message history, its messages on their way and its
configuration: `test_chats.py` sets the sensors' states as the gateway announces them, and its
last three tests feed the documents and the drafts through the gateway's own discovery.
`test_contacts.py` checks the page *Contacts* (each switch and *Remove* shown only for this
gateway's contact with the key the dashboard was made for, also with a second gateway, a reused
name, a removed contact and a contact prefix set later; why the controls cannot act; every control
as a user who is no administrator), and `test_gateway.py` the pages *Gateway* and *Settings* and
the map's hints, the configuration fed through the gateway's own discovery. `test_numbers.py`
checks the numbers of every card that prints one in English, German and the pseudo-language:
the language's decimal mark, a whole number without `.0`, and the points of a message and a name
kept; Home Assistant's own `float`, `round` and `is_number` decide what `num()` prints. A test
that gives a chat its field and *Send* button itself, as discovery documents of its own, starts
without the gateway's (`gateway(drafts=False)`, `deliver(drafts=False)`). The suite checks what
[home-assistant.md](home-assistant.md) promises, including the example
automations taken from that page, and that Home Assistant logs no warning. It is a separate CI job
and not part of `make check`, because Home Assistant needs a newer Python than the gateway and
is a large download. Run it after changing discovery, payloads, the state document, the
dashboard's template or home-assistant.md.

Before a release, run them once more against the newest Home Assistant as an early warning:
`make ha-lock COOLDOWN_DAYS=0 && make ha-test`, then discard the lock (`git checkout
home-assistant/requirements.txt`): a release inside the cooldown does not enter the pinned
environment ([CONTRIBUTING.md](../CONTRIBUTING.md#dependencies-of-the-tool-chain)). A failure
there is a Home Assistant change the next update of the pin has to meet; note it in the pull
request. The Home Assistant releases tested with are listed in
[home-assistant.md](home-assistant.md#requirements).

Since 2026.11 Home Assistant publishes its own test plugin, `pytest-homeassistant`, and the suite
runs on that series too: `make ha-test HA_SERIES=2026.11` installs the series' own lock,
`home-assistant/requirements-2026.11.txt`, into `.venv-homeassistant-2026.11`. The tests take the
plugin's helpers from `home-assistant/tests/ha_plugin.py`, which imports them from whichever plugin
is installed. `make ha-lock HA_SERIES=2026.11` writes the lock from `requirements-2026.11.in` under
the same cooldown; the CI job *Home Assistant contract (2026.11)* runs the suite from it. Where the
series differ, a test expects each one's behaviour: since 2026.11 Home Assistant clears a device's
discovery topic once for each entity it removes (`CLEARS_PER_ENTITY` in `test_contract.py`).

| Suite | Files | Needs |
| --- | --- | --- |
| Core rules | `tests/test_text.py`, `test_budget.py`, `test_commands.py`, `test_contacts.py`, `test_airtime.py`, `test_mesh.py`, `test_lpp.py` (CayenneLPP frames and the names of their readings), `test_telemetry.py` (the telemetry schedule and each companion's state on a set clock), `test_adverts.py` (the check for positions in adverts: logged adverts, the radio's push and the record), `test_enrolling.py` (Enrolling's rules: the window, the daily cap, the stored times and a clock that steps, the radio's key and name, the devices added, the document), `test_clock_bound.py` (one bound for the radio's clock, #268) | nothing |
| Architecture | `tests/test_architecture.py` (the core and the codec import no I/O modules, the application no adapter; ADR 0007) | nothing |
| Protocol | `tests/test_framing.py`, `test_codec.py` (golden frames from the firmware source), `test_packet.py`, `test_links.py` | nothing |
| Radio session and bridge | `tests/test_session.py`, `test_bridge.py` and the tests of its parts (`test_outbox.py`, `test_inbox.py`, `test_announcer.py`, `test_status.py`, `test_config_checks.py`; what they share in `bridge_harness.py`), `test_observer.py`, `test_contact_manager.py`, `test_advertiser.py` (the advert nearby and the gateway's own adverts: each reason, the claim at the radio's lock with the advert's time on disk, the 10 minutes also across a restart, the budget and its reserve, copies, one event per request), `test_enrolling_service.py` (Enrolling on the bus: its requests, the window's adverts at the status tick, why one waits, the devices added and the document), `test_profile.py`, `test_telemetry_poller.py` (emulated radio, with remote companions that answer telemetry) | nothing |
| MQTT | `tests/test_mqtt_client.py` | `mosquitto` for the tests marked `broker` |
| Documents, Home Assistant discovery, payloads | `tests/test_views.py`, `test_config_view.py`, `test_discovery.py`, `test_payloads.py`, `test_contact_devices.py`, `test_manage_entities.py` | nothing |
| Transports | `tests/test_transport.py` (pseudo terminal, local TCP) | Linux |
| Configuration, state, history, packaging | `tests/test_config.py`, `test_state.py`, `test_history.py`, `test_build_pyz.py` (the zipapp holds the catalogs and the dashboard's template, no compiled catalog), `test_release_notes.py` | nothing |
| Translations | `tests/test_texts.py`, `test_catalog.py` (the PO reader and the MO writer, against a golden catalog and GNU `msgfmt`), `test_i18n.py` (the language asked for, the catalogs, the guard against a translation that would break a text), `test_i18n_tool.py` (extraction, merge, checks, the installer's packs, their pins and the packs of a release), `test_translations.py` (the committed templates, catalogs and packs as `make translations` writes them), `test_adding_a_language.py` (a copy of the checkout gains a pseudo-language through the steps of [Adding a language](translations.md#adding-a-language) alone, and the suites that read the languages pass in it) | GNU gettext (`msgfmt`) for the tests that compare with it; git |
| CLI | `tests/test_cli.py`, `test_cli_contacts.py`, `test_cli_advert.py` (`advert` through the broker: its event, a refusal, an offline gateway), `test_cli_enrolling.py` (`enrolling` through the broker: the document with the request's id, the one retained, a refusal, an offline gateway, the names of the corpus escaped), `test_cli_language.py` (every command in a pseudo-language and with catalogs that would break it; machine output the same in every language; `run` English), `test_cli_dashboard.py` | `mosquitto` for the tests marked `broker` |
| Dashboard | `tests/test_dashboard.py` (the generator, and the template's rules on the shipped template: markers, the macro `m`, quoting, translator notes, the mapping macros against the gateway's value lists) | nothing |
| systemd | `tests/test_systemd.py` (notification protocol on a local socket) | Linux |
| Service manager | `tests/test_unit_run.py` (`make unit-run` after `make dist`: the zipapp and the unit installed as an installation has them and run under systemd as the service user, with an emulated radio over TCP and a private broker: readiness, the unit's sandbox, `doctor`, a broker restart, the watchdog fed and firing on `SIGSTOP`) | root, systemd, `mosquitto`, the distribution's `python3` with paho-mqtt 2; it installs into the system, so only on a machine to throw away: CI's job *unit check* |
| System | `tests/test_system.py` (the service as a process with an emulated radio and a broker; a broker restart, without its retained messages), `test_emulated_radio.py` (the browser check's gateway on the emulated radio, [above](#the-dashboard-in-a-browser): the household it fills, a draft sent once, the stuck messages, and the round trip against a stand-in for Home Assistant's REST API), `test_untrusted_scan.py` (the hostile corpus in through the emulated radio's contacts, adverts, heard nodes, messages, channels and commands, refused ones too, through the bus and through the command line, a contact card, a removal the radio refuses and a text over the radio's room among them, with `clean_received` on, off, and on after a start without it; each way out that `WAYS_OUT` names has its check, which reads it for what [ADR 0034](decisions/0034-untrusted-text-from-the-mesh.md) lets reach it, written out in the file: the broker, the log, the radio, the history, the state file, the command line's lines and the dashboard's YAML; a draft's echo holds only an empty draft or a text Home Assistant wrote, as written, which is not text from the mesh; about 40 s, under `make test`'s coverage about 55 s, on Python 3.11 about 70 s, #254) | `mosquitto` |
| Documentation, tooling | `tests/test_docs.py` (relative links and headings in every Markdown file), `test_tooling.py`, `test_public_interface.py` (the snapshot of the public interfaces, [development.md](development.md#compatibility)), `test_release_plan.py`, `test_release_notes.py` (the release notes, and the form of a release's section), `test_fetch_firmware.py` (the pinned fetch of the firmware, from a local repository) | git |
| Home Assistant contract | `home-assistant/tests/test_contract.py`, `test_contact_devices.py`, `test_manage_contacts.py`, `test_telemetry.py`, `test_adverts.py`, `test_traces.py`, `test_drafts.py`, `test_languages.py`, `test_dashboard.py`, `test_overview.py`, `test_chats.py`, `test_contacts.py`, `test_gateway.py` (the dashboard's pages, above), `test_advert_nearby.py` (*Send advert nearby* and *Advert nearby* with each setting, any user can press it), `test_enrolling.py` (*Enrolling* and *Enrolling: 30 minutes more* with each setting and a window at its longest, any user can switch it, the block on *Contacts*), `test_numbers.py` (above), `test_helpers.py` (above) | `make ha-test`: Python 3.14.2 or newer |
| Firmware | `tests/firmware/test_smoke.py` (the companion and the repeater start on the simulated air, all on EU/UK Narrow with CR 4/8; a channel message crosses the air; the gateway's probe reads the companion through its serial transport, twice; the port is exclusive and opens again right after a close), `test_air.py` (the air with stand-in nodes: time on air, collisions, half duplex, one-way links, loss, delay, radio settings), the scenarios of checklist steps 3–6 and 10 (`test_messages.py`: to a channel and to B, a text cut to 160 bytes, B out of reach, what B sends), 11–13, 55 and 56 (`test_commands.py`: commands of a sender and of another contact, one that waited in the radio, codes and replies) and 14 (`test_radio_profile.py`: the profile set back and kept), of steps 29, 30, 33, 34, 35 and 39 (`test_first_start.py`, `test_permissions.py`, `test_paths.py`, `test_answer_sizes.py`, `test_message_order.py`), the parts of steps 41 and 43 on the check for positions in adverts (`test_advert_check.py`), and `test_adverts_and_positions.py`, the firmware's part of step 31 ([below](#scenarios-of-the-hardware-checklist)), `test_clock.py`, a radio clock ahead set back by a restart (the firmware starts at its newest contact time plus a second, the next connect sets it forward), also one a jump of MeshCore's nRF52 clock ahead whose contact time an advert stamped ahead, `test_advert_nearby.py`, the gateway's advert on request: zero hop, no position, no repeater passes it on, none while the radio would share its position, `test_clear_and_push_order.py`, the order of a push and the `OK` of the clear of an old advert position: a packet that waits with the write for the same pass of the radio's loop pushes before the `OK`, unless the receive delay holds back a flood, one that comes after the `OK` pushes after it, `test_enrolling.py`, Enrolling, part of step 71 ([below](#scenarios-of-the-hardware-checklist)), and `test_acknowledgements.py`, forged acknowledgements (SEC-001): a stand-in beside A who knows the text confirms a message B never received, not with `confirm_nonce`, and one that answers sooner than a repeater allows is `suspect` while B's genuine one is not | `make firmware-test`: git, `g++`, `libssl-dev`, `patch`, `mosquitto` |
| Installer | `tests/test_installer.py` (stub `pct`, `pveam`, `pvesm`, `pvesh`, `pveversion`, `dpkg-query`, `whiptail`; a copy of the script that offers English only), `test_installer_language.py` (the messages block cut out and run alone, packs and their pins, the language menu with a pseudo-language, where a pack comes from, the program's messages in the dialogs' language, the size of the published script) | bash |

### The dashboard in the frontend's Markdown pipeline

The contract tests check the form of each Markdown card's output: every value from the mesh
escaped, on a line that is one HTML element, no blank line. What the frontend makes of that form
is checked in CI after the contract tests of each series, with a copy of the frontend's Markdown
pipeline in Node, `home-assistant/tests/markdown_pipeline.mjs`
([ADR 0034](decisions/0034-untrusted-text-from-the-mesh.md)):

```sh
make ha-test ha-markdown                     # Home Assistant 2026.10
make ha-test ha-markdown HA_SERIES=2026.11   # and 2026.11
```

`make ha-test` writes the cards of the hostile-name test to `MARKDOWN_DIR` (`build/markdown`, or
`build/markdown-2026.11`), one file per language with 1700 cards each. `make ha-markdown`
installs `marked` and `xss` with
`npm ci --ignore-scripts` from the series' `home-assistant/markdown/package-lock.json` (or
`markdown-2026.11/`), at the versions the frontend's `package.json` names; they follow the
frontend's pins, and Dependabot does not raise them. The script rebuilds the frontend's pipeline
for a Markdown card: marked with `breaks` and `gfm`, then xss with the allow list of the
frontend's `src/resources/markdown-worker.ts`, token by token. It exits non-zero when a card's
HTML holds an element that its Markdown did not hold as raw HTML, or a URL attribute (`href`,
`src`, `srcset` and the like) that the template did not write. With frontends 20260930.4 and
20261028.4: per language 24240 elements, all from the template, among them 780 links, all the
template's own, 280 `ha-alert` and no image. Node and npm are needed only here; CI takes the
runner's Node.

Each series' `package.json` names its frontend. When a new pin of Home Assistant brings another
one, `test_the_markdown_pipeline_follows_the_frontend_home_assistant_pins` fails until the new
frontend's versions of `marked` and `xss` are in the series' `package.json` (`npm install
--package-lock-only --ignore-scripts` writes the lock) and the allow list in the script's
`WORKERS` has been compared with its `markdown-worker.ts`.

Tests marked `broker` start a private `mosquitto` on a free local port. When `mosquitto` is not
installed they **fail** with a hint; set `MESHCORE_HOME_GATEWAY_SKIP_BROKER_TESTS=1` to skip them on
purpose. The same holds for the tests that compare our catalogs with GNU gettext's `msgfmt`
(`apt install gettext`; `MESHCORE_HOME_GATEWAY_SKIP_GETTEXT_TESTS=1`); CI's test jobs and the
release workflow install it. One transport test and one firmware test are skipped when running
as root, because root bypasses the exclusive lock they check; CI runs them as a normal user.

Every test runs with a strict catalog: looking up a text that the template lacks fails the test,
so a text nobody marked cannot pass ([development.md](development.md#translations)). The helpers
in `tests/i18n_helpers.py` offer the pseudo-language `xx` (every text marked `‹…›`) and
catalogs that would break a careless caller (wide letters, stray fields, `%` signs). The
installer's language tests make a pack of `xx` from the installer's template and serve it from a
copy of the script whose block of language packs lists it (`offering`): through a `wget` stub, or
next to a checkout. They keep the published script within 98,304 bytes (96 KiB, three quarters
of what Linux takes as one argument, `bash -c "$(wget …)"`), and 4 KiB of them free for the fixes
of a release
([ADR 0036](decisions/0036-the-settings-registry-recommendations-and-the-update-review.md)).

## The dashboard in a browser

The contract tests decide what the frontend shows from the dashboard's configuration. Two tools
check what a browser shows, against a running Home Assistant with its frontend. They are not part
of `make check`.

* `tools/browser_check.py` logs in through Home Assistant's own login page as the user given, opens
  each view of a dashboard at a phone, a tablet and a desktop size, in a light and a dark colour
  scheme, and saves a screenshot of each. It lists the console errors of each page and exits with
  1 when a page reported one, or when a view is missing. An error that matches a pattern of
  `--allow-error` stays in the list and fails no page: without internet, the map's tile proxy
  answers 502 on every map page (`--allow-error '502 \(Bad Gateway\)'`;
  `tests/test_browser_check.py` checks the choice).
* `tools/emulated_radio.py run` gives that Home Assistant a real gateway without hardware. It
  serves the emulated radio of `tests/radio_emulator.py` over TCP, as a WiFi companion does, and
  starts `meshcore-home-gateway run` on it and on the broker. Then it fills the gateway: the
  targets `family` (a channel), `alice` and `bob` (companions) and the companion Carol, who is no
  target; three received and two sent messages in the history; and a draft in Bob's chat. The
  radio acknowledges every direct message at once, and the airtime budget is an hour's worth, so a
  hundred messages go out within a few minutes. With `--stuck` the budget is a second an hour, and
  the last messages to `family` stay on their way (`pending`), as behind a radio that used up its
  airtime. Ctrl-C stops the gateway, which empties its drafts, and then the radio.
* `tools/emulated_radio.py round-trip` sends one draft through Home Assistant. As the user given,
  through Home Assistant's REST API, it writes a new text into a chat's *Write to …*, presses its
  *Send what is written to …* and waits for the text in *Message history*. It passes when the text
  is there once, is no longer in *Messages on their way*, and the draft is empty again.

Set up the browser check once, in an environment of its own (Python 3.11 or newer):

```sh
python3 -m venv .venv-browser
.venv-browser/bin/pip install --require-hashes -r tools/browser_check-requirements.txt
.venv-browser/bin/python -m playwright install chromium
```

Then, for each Home Assistant version to check (before a release, each series that
[home-assistant.md](home-assistant.md#requirements) names as tested):

1. Run a broker on the loopback that lets clients in without a user name, for example
   `mosquitto -c broker.conf` with `listener 1884 127.0.0.1` and `allow_anonymous true` in
   `broker.conf`.
2. Run Home Assistant with its frontend and the MQTT integration on that broker. Add a user who
   is no administrator: *Settings → People → Add person*, *Allow login* on,
   *Administrator* off. The checks run as that user, as a household would.
3. Start the gateway on the emulated radio. The work folder must be new or empty; it keeps the
   gateway's configuration, its state and its log, `gateway.log`:

   ```sh
   .venv/bin/python tools/emulated_radio.py run --mqtt-port 1884 --work build/emulated-radio
   ```

   It prints `ready: …` once the household's messages and the draft are in place.
4. Make the dashboard from the runner's configuration and state, and add it as a YAML-mode
   dashboard with the path `mesh-radio1` ([home-assistant.md](home-assistant.md#dashboard)):

   ```sh
   .venv/bin/meshcore-home-gateway dashboard --config build/emulated-radio/config.toml \
     --state-dir build/emulated-radio/state > <config>/dashboards/mesh-radio1.yaml
   ```

5. Send a draft through Home Assistant, with the user's password in `HA_PASSWORD` (or in a file
   named by `--password-file`; never on the command line):

   ```sh
   .venv/bin/python tools/emulated_radio.py round-trip --url http://127.0.0.1:8123 \
     --user household --chat family
   ```

   It prints what it found and ends with `round trip: passed`, or `failed` and exit code 1.
   `--chat alice` sends to a companion, whose message waits for its acknowledgement.
6. Take the screenshots, with the same password:

   ```sh
   .venv-browser/bin/python tools/browser_check.py --url http://127.0.0.1:8123 \
     --user household --dashboard mesh-radio1 --out build/browser \
     --allow-error 'this\._layoutElement\.setConfig is not a function' \
     overview messages contacts map
   ```

   On Home Assistant 2026.10 the first page after step 4 can report `this._layoutElement.setConfig
   is not a function`. The frontend raises it after the dashboard's file was written again
   ([platform notes](platform-notes.md#home-assistant-dashboards)), and the check allows exactly
   that message.

7. Stop the runner with Ctrl-C. For the pages that show messages on their way, start it again with
   `--stuck` and a new work folder.

`--language` of `tools/emulated_radio.py run` sets the gateway's `homeassistant.language`: the
names of its entities, and the texts of a dashboard made from its configuration. The language in
the user's profile sets the rest of Home Assistant's page. Before a release, take the screenshots
in each language the dashboard ships, on each version: for German, steps 3 to 7 again with
`--language de`, a new work folder and the dashboard made again, and German in the user's
profile.

## Tests against the real firmware

```sh
make firmware-test   # fetch and build MeshCore's firmware, then run the gateway against it
```

The tests above talk to an emulated radio, which answers as the firmware's source says. These
tests run the firmware itself: MeshCore's companion and repeater firmware of the release that
`tests/firmware/sources.toml` pins, compiled for Linux, each node a process. A simulated LoRa air
connects them, and the gateway talks to a companion through its own serial transport on a pseudo
terminal ([ADR 0026](decisions/0026-gateway-tested-against-the-real-firmware-built-natively.md)).
They need git, `g++`, OpenSSL's headers and `patch`, and `mosquitto` for the scenarios with the
gateway's service (`apt install g++ libssl-dev patch mosquitto`). `make test` and `make check`
leave them out, so
those need neither a compiler nor network; CI runs them in a job of their own, on every push to
`main` and on a pull request that changes what they reach: not one that changes only the docs,
the dashboard's template and generator, the translations, Home Assistant's tests, `deploy/` or
the unit tests in `tests/` (the job passes without running them, and says so).

- `make firmware-fetch` puts the pinned sources into `build/firmware/src`: the firmware by its
  tags `companion-vX.Y.Z` and `repeater-vX.Y.Z`, and CayenneLPP in the version the firmware's
  `platformio.ini` names. `tools/fetch_firmware.py` refuses a tag that points to another commit
  than the pinned one. A second run needs no network. `MESHCORE_SOURCE` and `CAYENNELPP_SOURCE`
  name local git repositories to fetch from instead of GitHub, for example a clone of MeshCore.
- `make firmware` builds `build/firmware/bin/companion`, `build/firmware/bin/repeater` and
  `build/firmware/bin/companion-clears` ([below](#builds-of-the-firmware)). The firmware is
  compiled unchanged, that variant aside: `tests/firmware/shim` stands in for the Arduino core and
  the libraries, `tests/firmware/board` for the board (the radio on the simulated air, the USB
  serial on a pseudo terminal, the flash in a directory). `make firmware V=1` shows the compiler's
  command lines.
- `make firmware-test` runs `tests/firmware` with pytest; `FIRMWARE_TESTS` narrows it, for
  example `make firmware-test FIRMWARE_TESTS=tests/firmware/test_paths.py`. Once the firmware is
  built, `.venv/bin/python -m pytest tests/firmware/test_paths.py` works too.
  `tests/firmware/air.py` is the air, in the test's process; `tests/firmware/node.py` starts a
  node; the fixtures in `tests/firmware/conftest.py` give a test the air and its nodes.
- `make firmware-play` (EXT-019) keeps the hardware checklist's household running for a look by
  hand: radio A on the gateway, a repeater and Bob's companion B with a GPS, set up as
  [companions.md](companions.md) says, a Mosquitto broker on 127.0.0.1:1883 and the gateway's
  service on A, with B as a target and a command sender. It prints the `mosquitto_sub` and
  `mosquitto_pub` lines to watch and to send; a line typed is a direct message from B to the
  gateway; Ctrl-C stops everything. `PLAY` passes options, such as `PLAY="--port 0 --hops 2"`;
  the files (logs, the service's state) stay in a new temporary directory, or in `--directory`.
  `tests/firmware/play.py` is built from the tests' parts; `test_playground.py` starts and
  stops it once.

Every node runs the EU/UK Narrow preset with CR 4/8 (869.618 MHz, 62.5 kHz, SF 8), the settings
the hardware checklist assumes. Each node writes its packet log, debug output and, on the
repeater, its command line's replies to `node.log` in its directory under the test's temporary
directory; the air writes `air.log` there. A failed test shows the last lines of each. A node
without GPS takes about 5 s to start, because the firmware looks that long for a GPS module.

The simulation does not show radio propagation, the noise floor and the capture of a stronger
packet, the time on air of a real chip, GPS, USB, the code paths of ESP32 and nRF52 boards (it
builds the RP2040 ones), the phone app or Home Assistant. Home Assistant has its contract tests and
the maintainer's use; the rest is not checked before a release ([Release check](#release-check)).
The nodes run in real time, so a scenario of an hour takes an hour.

### Builds of the firmware

The tests build one companion: the firmware's defaults with `MAX_CONTACTS=350` and
`MAX_GROUP_CHANNELS=40` (`COMPANION_DEFS` in `tests/firmware/Makefile`), as most USB builds of
nRF52 and ESP32 boards have them. They do not show what other builds set differently
([Boards](deployment.md#boards)):

* a default transmit power below the highest, as on the Heltec V4 (10 of 22; the test build has
  20 of 20, the firmware's default);
* a small contact table and few channels (100 contacts and 8 channels on some builds);
* a deeper queue for messages while no client reads (256 on some builds; 16 by default);
* the model a board reports, a slow start, and the ESP32's clock, which the simulated board does
  not vary.

Planned, without a release of its own: two more builds, `amplifier` (power 10 of 22) and
`limits` (100 contacts, 8 channels, a queue of 256), and a marker that runs only the tests whose
outcome depends on these flags on them, so the suite does not run twice (#180).

`companion-clears` is the companion with `tests/firmware/patches/clears.patch`, a change proposed
for MeshCore that no release has (U1 of
[ADR 0035](decisions/0035-the-companion-state-model.md#the-advert-check-survives-radios-that-clear-withdrawn-positions-g0)):
an advert without a position clears the position its contact's record holds, where the release
keeps the older one. Only `BaseChatMesh.cpp` is built again. The tests whose outcome depends on
it run on both companions, with the parameter `variant` (`stock` or `clears`) of the fixture
`nodes`: the firmware's facts of adverts, and the advert check when a companion stops sharing
its position and across a restart. So the gateway's check is shown to work on a radio with that
change before one runs it (G0).

### Scenarios of the hardware checklist

The scenarios play steps of the [hardware checklist](#hardware-checklist) with the gateway's
service and the real firmware: 3–6, 10–14, 55 and 56, and parts of 29–43 and of 71;
[the table after the checklist](#where-each-step-is-checked) says which. `tests/firmware/household.py`
starts radio A, Bob's companion B with a GPS (its fix at a public landmark) and, for the steps with
hops, repeaters in a chain; `test_commands.py` adds C, a companion on A's table that is no command
sender, and `test_radio_profile.py` needs A alone.
`tests/firmware/app.py` plays Bob's phone app on B's serial port, on the gateway's own transport,
framing and codec: it sets B up as [companions.md](companions.md) says, sends adverts, direct and
channel messages and path resets when a scenario says so, and fetches the messages B receives. The
app's own policies, such as when it gives up
a direct attempt and floods, are scripted. `tests/firmware/gateway.py` runs the service in the
test's process, as `meshcore-home-gateway run --config` runs it (with the files its configuration
names), on A's pseudo terminal and a private
`mosquitto`, and keeps everything it publishes.

The nodes run in real time. So that a scenario takes a minute, not hours, the fixture
`fast_schedule` shortens the telemetry schedule: the airtime lanes start full, every interval is
15 s, and a retry comes after 10 s. The rules the checklist checks stay as they are: the 10 s
quiet after a message, the 10 s gap after every outcome, the answer waits, the flood limits and the
routes. The first-start test runs with the real lanes and shortens only the hour of its hold.
The air has knobs for a worse mesh: links one way only, `loss` (the share of packets a receiver
misses) and `delay_s` (a packet reaches the receiver that much later, as if the mesh held it).
Collisions are real, so the scenarios link only the nodes a step needs. A node hears nothing
while it transmits (half duplex: the air records such a reception as `deaf`).

`tests/firmware/test_adverts_and_positions.py` runs no gateway. It pins down what the firmware
does with adverts and positions, which the gateway's check for positions in adverts
([ADR 0025](decisions/0025-positions-in-adverts-checked-from-the-packet-log.md)) relies on: at
receive delay 0 an accepted advert's packet log (0x88) is the frame right before the
radio's push (0x80); a node the radio does not add arrives as 0x8A right after its log; an advert
flagged with a position (0x10) sets the contact's position, one without the flag leaves it (and
clears it on `companion-clears`), and
one flagged with 0, 0 zeroes it; the device's Advert button sends zero hop, which a repeater does
not forward, while the app's flood advert is forwarded; with the GPS on and no fix, telemetry
carries the last fix, and after a reboot the position saved with the settings, at altitude 0.

`tests/firmware/test_advert_nearby.py` runs the gateway's advert nearby
([ADR 0033](decisions/0033-a-zero-hop-advert-of-the-gateways-radio-on-request.md)) in its
service: a request on `advert/send` gives a neighbour the radio's current name from a zero-hop
advert without a position, no repeater passes it on, and a radio that would share its position
(the profile only observing) sends none until its app switches that off.

`tests/firmware/test_enrolling.py` runs Enrolling
([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)) in the service,
with Home Assistant's discovery on, so that it reads the options of *Add heard node* as Home
Assistant gets them, and with `fast_schedule`. A window switched on over MQTT sends A's advert
zero hop without a position: a repeater takes it and passes it on to nobody, a companion that
adds contacts by itself (the firmware's default) adds the gateway, and one that adds by hand
pushes it as a new advert (0x8A) and adds nothing. The new companion's Advert button puts it
first among the options, before a node heard before the window whose name comes first. Picked
there, it is added and included (`request` `enrolling`), and A floods a telemetry request at
once, which the companion leaves unanswered while it denies telemetry, as the firmware does by
default; within a tick the `enrolling` document shows when it was asked. Once its owner allows
the gateway base telemetry, its next Advert brings a second flood, before its flood gap of a day
has passed, and its answer. The repeater leaves A's range after the window's advert, because it
would pass the flooded requests on into the companion's answers. A second test starts the
service three times: the first start stores the radio's key and name; after the radio's app
renamed it, a start that only observes the radio sends nothing; the next start with the
profile's name sends one advert zero hop with it at its first tick, which the companion takes.

`tests/firmware/test_advert_check.py` runs that check in the gateway's service, with telemetry
off, so that a position on B's document can only come from B's adverts. The board's control line
`advert` presses B's Advert button; the request on `add_contact`, which `contacts add` sends,
stands in for Home Assistant's *Add heard node*. The restart test stops and starts the service on
one state directory. A stand-in on the air (`StandIn` in `air.py`) plays a stranger's radio that
sends A copies of B's adverts with a path of its own. The race of the clear holds A's loop
between two passes for a moment (the control line `hold`, until `go`: `Node.held()`), so that B's
advert and the clear's write wait for the same pass. A's log shows each run that the hold held:
the loop waited from `hold` to `go`, took no packet in between, and took B's advert first after
it (`Node.received_after_hold()`).

`tests/firmware/test_clear_and_push_order.py` runs the gateway's session on A, without the
service, and pins down the order the clear of an old advert position relies on
([ADR 0035](decisions/0035-the-companion-state-model.md#the-automatic-clear-184), #253). B's
advert, or B's path packet played once more by a stand-in, reaches A either with the clear's
write, while A's loop is held between two passes, or after A answered the write; A sends nothing
meanwhile. For the path, A holds an older path to B first. The test reads every frame on the link
and B's record. With the default receive delay 0 a packet that waits with the write for the same
pass is taken first, its push comes before the write's `OK`, and the write has put back the
advert time or the older path the read held, which the session's `RESET_PATH` then removes; a
packet after the `OK` pushes after it, and what it brought stands. With a receive delay base of
10 the zero-hop advert, a direct packet, and the path packet at 8 dB, a flood whose delay is
below 0, are still taken first; the path packet at -5 dB, whose delay is about 550 ms, is queued,
pushes after the `OK`, and its path stands. A run in which the push comes elsewhere, or whose
hold did not hold as A's log shows, fails.

The whole suite takes about 23 minutes on four cores, the longest test about 2 minutes, so none is
marked slow. A failed scenario's report ends with the last lines of each node's log
and of the air's; `--log-file=gateway.log --log-file-level=DEBUG` keeps the gateway's own log.

### Testing another firmware release

1. Put the release's tags and the commit they point to into `tests/firmware/sources.toml`.
   `git ls-remote https://github.com/meshcore-dev/MeshCore.git 'refs/tags/*-vX.Y.Z*'` lists them;
   for an annotated tag the line ending in `^{}` names the commit. Keep CayenneLPP at the version
   the release's `platformio.ini` names.
2. Run `make firmware-test`. A release that needs more of the Arduino core or of a library fails
   to build or to link: extend the stand-in in `tests/firmware/shim` or `tests/firmware/board`.
3. The smoke test expects the gateway to count the release as tested. Adding its firmware code to
   `TESTED_FIRMWARE` in `src/meshcore_home_gateway/core/profile.py` follows the firmware tests
   with the release and the maintainer's radio updated to it (the [release check](#release-check)
   of a release candidate), and is an addition to the public interface
   ([development.md](development.md#compatibility)).

**How soon** (EXT-020). A radio updated to a release the gateway is not tested with keeps
working, but the gateway writes nothing to it: the radio profile is only observed, and requests
to add or remove contacts are refused, so Home Assistant's controls for them turn unavailable
([deployment.md](deployment.md#5-troubleshooting)). The target is to run these steps within two
weeks of a MeshCore companion release and to publish a pre-release that counts it as tested
once the firmware tests pass with it and the maintainer's radio runs it. A release that changes
what the gateway relies on
(a frame, a command, the contact record) takes longer; the pull request that adds it says why.

## Installer dialogs with the real whiptail

The installer tests use a whiptail stub. After changing dialogs, run them once with the real
program (Debian package `whiptail`) in a pseudo terminal against the same stub Proxmox commands:

```sh
.venv/bin/python -I tests/manual/installer_dialogs.py
```

It types the answers of a default setup, with a password of non-ASCII characters and under a
locale the system lacks (as ssh may pass one on), prints the resulting targets and broker settings,
and exits non-zero when they differ from what was typed. It sends keys on timing, so it is a manual
check, not part of `make check`. It caught three bugs the stub could not show: dialogs drawn into
captured output, names starting with `-` taken for options, and non-ASCII characters dropped in a
locale the host lacks ([platform-notes.md](platform-notes.md#whiptail)).

The installer offers English and German, so its language menu comes first: the script takes
the menu's default there, German under the script's `LANG=de_DE.UTF-8`, and types the same
keys into the German dialogs. Whether whiptail draws a no-break space (U+00A0, U+202F) is not
checked yet: until it is, the catalog checks refuse one in the command line's texts, which the
installer's boxes show too.

## The length of the installer's texts

whiptail shows as many lines of a text as fit its box and cuts the rest without a mark
([platform-notes.md](platform-notes.md#whiptail)). `tests/test_dialog_texts.py`, part of
`make check`, reads every dialog from the installer: each `whiptail` call, each call of
`show_dialog`, `ask`, `ask_advanced` and `ask_required`, and each error that `die` shows in a box,
with its kind and size. It renders each text in English and in every catalog of
`deploy/proxmox/locale/`, so a language added later is checked too, wraps it as whiptail 0.52.24
does and fails when it needs more lines than its box shows. A value filled into a text is the
script's own text where the script gives one, else the longest realistic value that
`tests/dialog_texts.py` names with its reason (`FIELD_VALUES`, `EMBEDDED`, each form of a value a
candidate). A value that is the program's message, such as what `check-config --broker` printed
after a failed login, is built from the program's own catalog in the same language, as the installer
runs it (`DIALOG_VALUES`). The final message is put together as the script does, in the combinations
that can occur. The plan for the radio is the program's text, which `probe --list profile` writes in
the dialogs' language (`PROGRAM_TEXTS`, ADR 0036): it counts its contacts and lists none, and names
the radio's name without its values, so its box has a worst case (`worst_plan`), whether the service
sets the radio or only reports: every setting the managed profile manages with the values probe
reports and in the form whose line takes the most lines, and each count of contacts with three
digits. `tests/test_installer.py` checks that the installer's box shows the program's text in
English and German at that worst case, with a name of the radio that probe prints with the two
characters `\n`, which whiptail turns into a line break; the names of the radio of up to 188 columns
are in `PLAN_HIDDEN_NAMES`. The update's last box holds the notes of `config review --notes`, which
the program fits to the lines below the version and the self-test's result:
`test_the_update_box_holds_the_notes_at_their_worst` lays it out in every language with each
self-test result and the notes at their worst, every broker line new under a long base topic.
`tests/test_dialog_texts.py` also lays out the rows of every menu as whiptail does in a terminal of
80 columns, the rows the script fills into an array with their worst cases (`LIST_ROWS`), and fails
when a tag or an item is shortened or runs over the box's border. A box with `--scrolltext` is
exempt, as its text scrolls; the installer has none. A dialog the test cannot read, or a value
without a worst case, fails it too.

CI has no whiptail, so the wrapping is a model of newt's code. After changing the model, or to
check another version of whiptail, compare the model with the real program:

```sh
.venv/bin/python -I tests/manual/dialog_texts.py
```

It needs whiptail and tmux (`apt install whiptail tmux`). It runs whiptail in tmux's pseudo
terminal over every text and every menu of every language and over the cases the test measured,
reads each screen, and exits non-zero when a line differs from the model, the box shows more or
fewer lines, or whiptail cuts other rows of a menu than the model does.

## Release check

A release is checked in three places, none of them a procedure by hand
([ADR 0030](decisions/0030-release-checked-by-ci-self-test-and-use.md)):

1. **CI**, on every pull request and every push to `main`: the suites above; the firmware tests,
   which play the steps of the [hardware checklist](#hardware-checklist) that a simulation can
   ([where each step is checked](#where-each-step-is-checked)); and in the job *unit check* the
   zipapp and the unit run under systemd (`make unit-run`). A pull request runs the firmware
   tests only where it reaches them
   ([above](#tests-against-the-real-firmware)); every push to `main` runs all of it, and a
   release is tagged only on a commit where it passed.
2. **The installer's self-test**, on every installation, reconfiguration and update: once the
   service runs, the installer runs `meshcore-home-gateway doctor` in the container until it
   passes, for about a minute while the radio connects. It checks the configuration, the broker
   login, the radio connected as the gateway reports it, its clock and firmware, the gateway's
   health and the container ([deployment.md](deployment.md#install)). The final message says
   `Self-test: passed`, or shows the problems; the report stands above it, with the warnings a
   passed self-test has. Nothing is undone.
3. **The maintainer's use of the release candidate**: they update their installation with
   the candidate's installer and use Home Assistant as every day.

   | # | Check | Expected |
   | --- | --- | --- |
   | R1 | The candidate's installer with `--update <id>`, as [deployment.md](deployment.md#update-reconfigure-remove) runs it, from the candidate's release (`releases/download/vX.Y.ZrcN/` for `releases/latest/download/`) | the log says `self-test passed`, followed by doctor's report; the final message says `Self-test: passed` |
   | R2 | The gateway's device in Home Assistant | online, the radio connected |
   | R3 | A companion of the household sends the gateway a message | it shows in Home Assistant |
   | R4 | A companion's switch *Telemetry* | it switches; battery and position follow within the companion's interval |
   | R5 | The map | the household's companions with a position |

   The features they use besides are checked by using them, and what they find goes into issues. The
   release's changelog section names the Home Assistant version it was used with
   ([development.md](development.md#release), step 2), and its row in the table of
   [home-assistant.md](home-assistant.md#requirements) too.

Not checked before a release: real radio propagation and timing, real GPS fixes, a USB cable
pulled out of a real host, a host switched off, the telemetry intervals in real time (hours),
radios over TCP, MeshCore's sensor firmware, the phone app scanning a QR code, and the Homie
convention in openHAB, which is maintained by whoever uses it. The unit tests cover what the gateway
does in those cases; reports from use cover the rest.

## Hardware checklist

The steps below say what the gateway does on real radios. They are not run before a release
([Release check](#release-check)): [the table after them](#where-each-step-is-checked) says where
each step is checked instead. A contributor who changes a feature and has the hardware runs its
steps and gives the radio models, firmware versions and results in the pull request. Any two
MeshCore radios with companion firmware will do. Steps 15 and 46 (the `pct` parts), 19 and 20
apply to the Proxmox installer only.

Setup: radio **A** on the gateway (USB), radio **B** as a handheld or phone companion in range,
both on the same channel settings; B knows A as a contact and the reverse. Steps 21–28 add and
remove B: for them take B out of `[targets]` and `commands.senders` and restart the service,
because the gateway never removes a contact target or command sender (and the managed profile
adds it back).

| # | Step | Expected |
| --- | --- | --- |
| 1 | `meshcore-home-gateway probe --serial /dev/serial/by-id/…` with the service stopped | firmware, radio settings, how the radio adds contacts, contacts and channels listed, and what the profile would change |
| 2 | Start the service | `availability` = `online`; `state.radio` = `connected`; battery plausible |
| 3 | Publish to `send/<channel alias>` | B shows the message; `delivery`: `queued`, `sent` |
| 4 | Publish to `send/<contact alias>` | B shows it; `delivery`: `confirmed` with a round trip time, `suspect` `false` |
| 5 | Switch B off, send to its alias | attempts 1..`max_attempts`, path reset after attempt `flood_after`, then `failed` |
| 6 | Send a text longer than 160 bytes | truncated with `...` (or `rejected` if `truncate = false`) |
| 7 | With `ascii_only = true`, send umlauts | B shows the transliteration |
| 8 | Send the same text twice within the window | second is `duplicate` |
| 9 | Set `budget_s_per_hour = 1` and `burst_s = 5` (at a slow preset, where one message takes longer than 5 s, the `burst_s` that [Radio presets](configuration.md#radio-presets) names), send messages of about 100 characters at once until `airtime_available_s` in the state is below the `airtime_ms` of one (more than ten at fast presets) | those sent while airtime lasts, the rest `expired` (`airtime_budget`) without waiting |
| 10 | B sends a direct message and a channel message | two `received` events with sender, SNR, path length |
| 11 | B (allowlisted) sends `status` | `command` event `status`; `received` shows `accepted` |
| 12 | A not allowlisted contact sends `status` | no `command` event; `received` shows `sender_not_allowed` |
| 13 | `systemctl stop meshcore-home-gateway`; B sends `status`; start the service | `received` shows `sender_unverified`, the log says why; B sends again and gets a `command` event |
| 14 | Switch on automatic adding, telemetry for all and the position in adverts in the app, start the service, read `journalctl -u meshcore-home-gateway` and the `settings` document | the log names each setting set back; `settings.status` is `written`; `probe` afterwards shows manual adding, telemetry denied, no position in adverts, and 10 % in 869.40–869.65 MHz; a restart writes nothing (`status` `ok`). With `radio.profile.manage = "observe"`: nothing written, a warning that the radio adds contacts on its own (ADR 0009, ADR 0020) |
| 15 | Unplug A's USB cable for 30 s, plug it in; in a Proxmox container also `pct reboot <id>`. Then unplug it again, send a text to a target, `systemctl restart meshcore-home-gateway`, plug A in | `radio` = `disconnected`, then `connected`; queued messages go out (deployment.md: the container keeps the old device until it restarts); the text of the restart is `queued` again with its `id` after the start and goes out when A is back |
| 16 | Stop and start the broker | the gateway reconnects; `availability` back to `online` |
| 17 | `kill -STOP` the service process | systemd watchdog restarts it within the watchdog interval |
| 18 | Home Assistant | device with all entities; notify entity sends; event entities fire |
| 19 | Proxmox installer from its address (`bash -c "$(wget -qO- URL)"`), default setup, then `--reconfigure` and `--update` | container runs the service; nothing new on the host but the template; reconfigure keeps unasked settings; update keeps the configuration |
| 20 | Switch the host off and on with the radio unplugged | the container does not start (expected); after plugging in, `pct start <id>` |
| 21 | B advertises (not yet a contact of A); `meshcore-home-gateway contacts add <B's key from contacts list, or KEY12…KEY8>` | `added`; `probe` lists B with its name and type, no path; `contacts/<key>.verified` is `true`; a direct message to B is `confirmed` after B's next advert |
| 22 | With a radio C that A has never heard (no advert, no message): `contacts add` with C's contact link (from the app's "Share contact"); `contacts remove` C; `contacts add` with C's exported contact card | each parses to C's key, type and claimed name; the radio lists C; `verified` `false` until C's first advert replaces name and type. (A link or card of a node A heard in the last 7 days, such as B after a removal, is added with the heard record: `verified` `true` at once, the claimed name ignored.) |
| 23 | `contacts remove <B's key>`, then pull A's power within 5 s of the answer; start again | the change can be lost (the radio writes its contacts file 5 s later); the next table read shows the truth |
| 24 | Fill the table (or use a radio with a small table) with overwrite off; add one more | `refused` `table_full` before anything is written; with the profile only observing and overwrite on, the same |
| 25 | Scan the QR code of the gateway's `contact_link` with the MeshCore app | the app adds the gateway as a companion; nothing is written to A |
| 26 | After the add of step 21, replay one of B's older adverts (a second radio with a captured packet, test radio only) | the radio drops it; after a removal, B's next advert arrives as a new node |
| 27 | In Home Assistant, with B not a contact of A (`contacts remove` it first, check with `contacts list`): B advertises; pick B in *Add heard node* on the gateway's device; then *Remove from radio* on B's device; then paste B's contact link into *Add contact (key or link)* | B is offered within 30 s with the first 12 and last 8 digits of its key; `added`, B's device appears; `removed`, the device goes and B is offered again; `added` once more. With `[contacts] manage = false` all three are `unavailable` |
| 28 | Add the QR card and the dashboard row of home-assistant.md with B's entity ID; press the row's button; add B again, set `[contacts] manage = false` and restart | the card shows a QR code (step 25 scans it); the row asks before it removes, and after the removal it says that the entity is missing; with management off the row's button is disabled |

Steps 29–45 need B to be a companion **with GPS**, set up as [companions.md](companions.md)
describes and in A's table, A adding contacts by hand only; a repeater for the steps with hops; for
step 30 B2, a companion with an environment sensor (a BME280 or similar); optionally C, a tracker
board that keeps a stored position, best a T1000-E (its light and temperature sensors). For step 42
a companion that never had a position (no GPS fix ever, none set in the app), if at hand; for step
43 a state directory whose `state.json` holds no advert check of B (its entry in `advert_checks`
removed while the service was stopped); for step 44 a radio over TCP; for step 45 a browser on Home
Assistant. Telemetry on (the default) with `[telemetry] ask = "all"`, so that B is asked without
being included (the default `"household"` asks only the companions switched on);
`log_level = "debug"` where the log is read. The session logs no command it sends: that the gateway
never sends `EXPORT_CONTACT` (17) is shown by the emulator's record of the commands in the automated
tests.

| # | Step | Expected |
| --- | --- | --- |
| 29 | Start the service with B beside A, once on a state directory where telemetry never ran and once again; then carry B behind one repeater and send the gateway a message from B (the radio learns the path through the repeater, as in step 33) | where telemetry never ran: `state.telemetry` `paused` with `telemetry_reason` `first_start` from `connected` for an hour, one warning with the number of companions, then the first request; on the later start the first request about 76 s after `connected` (EU/UK Narrow), direct; `contacts/<B>`: the position, `position_source` `telemetry`, `position_accuracy_m` 15, `telemetry_state` `answering`, `battery_v` close to B's battery in the app; *Telemetry* `answered` once; *Battery*, *MCU temperature* (nRF52, ESP32) and *Telemetry state* on B's device, no warning in Home Assistant's log; then about every 15 min at rest; behind the repeater about every 31 min at rest (47 min over two repeaters; started behind one, the first request after about 82 s); `state.telemetry_airtime_1h_s` plausible against `stats.tx_airtime_1h_s` |
| 30 | On B: telemetry requests "No"; "From Specific Contacts" with the gateway allowed nothing, base only, base and location, everything; remove the gateway from B's contacts. Then B2 with everything allowed, C, and B2 with the environment permission taken away | silence; silence; battery only; with position; with environment; silence. Requests on B's path only, never a flood or a path reset. "No" and nothing allowed: `no_answer` and **no** `unanswered` (B never answered); base only: `no_position`, battery and MCU temperature only; base and location: `answering`. B2: its channel 2 readings with their units; C: `ch1_temperature`, `ch1_luminosity` (0–100, no unit), *MCU temperature*; B2 without environment: its readings `unknown` from the next answer |
| 31 | B: GPS off; on without a fix; C with GPS off; then B at rest indoors near a window for 24 h, with a `person` of B and the gateway's debug log | GPS off, without position: the tracker keeps the last one for an hour, `position_received_at` stops, then `no_position` and the tracker `unavailable` (the sensors stay); on without a fix: B keeps answering with its last valid position (after a reboot, the saved one): the tracker stays, `position_current` stays `true`; note whether the position repeats bit for bit; C keeps sending its stored position; in 24 h at rest at most one history row (its first fix), no trace point and no tracker state per answer, the `person` stays `home`; write the debug lines of each hold, drop and confirm, with their distances, into [platform-notes.md](platform-notes.md#meshcore-companion-firmware): they decide whether 50 m (`rest_radius_m`) holds |
| 32 | Walk B 200 m away and back, within range | the first fix beyond 50 m (`rest_radius_m`) asked again after about 90 s, no trace point for it until that answer confirms it; then a request about every 90 s and a history row and a trace point per fix of the trip, starting where the move was seen; after two answers within 50 m of each other the interval doubles back up (3, 6, 12, 15 min); standing still, no point |
| 33 | Carry B out of direct range but within the mesh (a repeater hears both); after two unanswered requests, send the gateway a message from B | no path reset by the gateway; B's app floods the message after its direct attempts fail, A stores the path B sends (0x81); the next request goes direct over the repeater and is answered |
| 34 | Debug log of answers, direct and after a flood; force a timeout (B two hops away) | "answer of N bytes, 19 of them readings": N = 28 direct (9 zero bytes), 26 after a flood to a neighbour (7), one less per repeater; no "bytes not decoded"; a late answer after the next request appears as an ignored 0x8C (`push 0x8c ignored`) |
| 35 | Send messages to B while telemetry runs, also during a large table read and right after a flooded request | no request between a message's send and its confirmation, nor within 10 s after; how long a message sent right after a flooded request waits (log times of the send and of the radio's transmission) |
| 36 | Stop and start the service five times within 10 minutes; then exclude B with its switch *Telemetry* and restart twice; then `meshcore-home-gateway contacts telemetry <B> on` | no request within 75 s of any start; B's next request at its saved due time; `state.json` `telemetry` holds no position; across the restarts no tracker or sensor of B turns `unavailable` beyond the restart's seconds. Excluded: `contact` `excluded` at once, B's values gone, no request to B over the restarts, `telemetry-excluded.json` holds B's key; `on`: `included`, B asked again within a minute, `answered` |
| 37 | Radio over TCP (if available): repeat 29 during a large table read; switch automatic adding on, then only repeater adding. Unplug A's USB cable for more than an hour, plug it back | a silence during the read is retried without back-off; with automatic adding of any type `state.telemetry` is `paused`, `telemetry_reason` `auto_add`. Unplugged: `paused`, `no_radio` at the next state publication; an hour after its last answer B `away`, its tracker `unavailable`, no `unanswered`; plugged back: `on`, B `answering` within its interval |
| 38 | (a) Give a `person` in Home Assistant B's tracker only. Carry B out of all range silently (no message, no advert) for an hour, bring it back. (b) B at rest beside A for an hour, then driven out of all range; after an hour bring it back home; repeat (b) with the service stopped and started while B is away | (a) no path reset, no flood; direct requests at most 30 min apart while it is away; about 16 min after it left (at rest; about 2 min while moving) `away`, *Telemetry* `unanswered`, tracker and telemetry sensors `unavailable`, the person `unknown`; *Heard* `quiet` with `away` (two unanswered requests in a row), or once B was silent for `max(1 h, 3 × its interval)`, whichever comes first; `position_state` `current`, then `last_known`: *Last known position* shows B's place and the time of its last fix, the map its blue-grey marker; B's position updates within 30 min of its return: `answering`, `answered`, all available, *Heard* `heard`. (b) *Last known position* shows the last fix B reported before it left range, with that fix's time; a fix beyond 50 m that came right before the silence (a debug line "fix held for its probe") shows there and never on the tracker; back home, the tracker shows home with the first answer, without passing through the far place, also after the restart |
| 39 | B two hops away, with its path to the gateway reset on B (it floods its answer), `publish_rx_log` on | a flooded RESPONSE in the packet log after a direct request; `telemetry_mesh_airtime_1h_s` rises by the direct request plus about 12.6 s; A sends its path back 3 s later; the next answer comes direct |
| 40 | As 38, and send B a message 10 min after it left | the message: two direct attempts, a path reset, a flood, `failed`; `contacts/<B>.path_known` `false` at once; no request to B until it advertises after its return; `away` within `max(1 h, 3 × its interval)` after its last answer, without `unanswered`; a day after its last answer `no_path` until it advertises; then one flood, the path, direct requests again |
| 41 | On B, with a GPS fix: "Share Position in Advert" on; press *Advert* beside A. Behind the repeater (out of A's direct range): press *Advert*, then send a flood advert from the app. Then off, and *Advert* beside A again. Repeat with B excluded from telemetry (its switch *Telemetry* off); end the repeat with sharing on and an *Advert*, then include B again. Last: *Remove from radio* on B's device; with sharing on, press *Advert* beside A; add B with *Add heard node* | on: within about 2 s `contacts/<B>.advert_carries_position` `true` and `advert_checked_at`; *Position in adverts* on B's device and the gateway's sensor on; one `contact` `position_in_advert`, no coordinate in it; the info line names the check. Behind the repeater: the button's advert does not arrive (zero hop: `last_advert_at` unchanged); the app's flood advert is checked (`advert_checked_at` moves), no second event. off: `false`, both sensors off, no event; `advert_position` still `true` and the info line "no position (the radio's record keeps an older one)"; within about 15 s `advert_position` `false`, one `contact` `position_cleared` without a coordinate, and `settings` lists B in `contacts_old_advert_position` until then (with `manage = "observe"` it stays listed and nothing is cleared). Excluded: B's own sensor as above, the gateway's sensor off, no event; B's tracker shows the advert position while it shares and turns `unavailable` at the advert without it. Included again: one `position_in_advert`, the gateway's sensor on. Added again: `advert_carries_position` `true` at once with `advert_checked_at` the time of the advert the gateway heard, one event; no position from adverts until B's next advert (B is asked within a minute, and its telemetry answer gives a position) |
| 42 | (a) After step 41 (B saved its fix), reboot B indoors with GPS on and no fix, sharing on, *Advert* beside A. (b) If at hand, the same with a companion that never had a position; then outdoors with a fix, *Advert* | (a) B sends its saved position: `true`, `advert_position` `true`, B's tracker shows the saved place with `position_at` the time of the table read, not the advert's (the position changed while the check already carried); note in [platform-notes.md](platform-notes.md#meshcore-companion-firmware) whether the position repeats bit for bit across adverts. (b) `true` with `advert_position` `false` (0, 0), the event once; an earlier advert position gone from its tracker; with the fix: `advert_position` `true`, no second event |
| 43 | Restart the service between the two adverts of 41. With sharing off on B (checked `false`): stop the service, switch sharing on B, press *Advert* beside A, start it; then *Advert* again. Separately, start the gateway on that state directory, its radio holding an old advert position of B (sharing off since) | the restart raises and clears nothing; `state.json` `advert_checks` holds B with no position. After the stop: both sensors on (B's record took its position; the advert is unchecked), `advert_checked_at` older than `last_advert_at`, no event, no old position back on the tracker, one debug line "not checked"; the next *Advert* checks it: `advert_checked_at` moves, one `position_in_advert`. First start: B's sensor on (the record), the gateway's sensor keeps its state from before the start until the radio connects, then on; `advert_checked_at` `null`, no event; B's *Advert* turns both off |
| 44 | Radio over TCP (if available): B adverts ten times during a large table read; then an hour behind a busy repeater with B sending a flood advert from the app every 5 minutes; count B's adverts | the lines "not checked" (with their reason; at debug level, at info level when one turns *Position in adverts* on) and the info lines of checks counted, and compared with B's adverts and with the changes of `advert_checked_at`; an advert whose push was dropped never turns `advert_carries_position` to `false` while B shares; the next advert checks it. Write the counts into [platform-notes.md](platform-notes.md#meshcore-companion-firmware): they decide whether a later release needs the radio's stored copy of the advert, and whether 40 s and 64 logged adverts are enough in a busy mesh |
| 45 | Browser: the guide's map card ([Traces on the map](home-assistant.md#traces-on-the-map)) with B's tracker. Walk B 200 m away and back; let it expire (step 38) and come back; restart the gateway; then exclude `device_tracker.mesh_*` from the recorder, restart Home Assistant, open the card | a dot per fix of a confirmed move, a line between, older ones fainter; none while B rests; the expiry as a straight segment; the restart as a second dot on one spot; a trail of exactly two points drawn with sensible opacity; with the exclusion no trail after the reload, a `person` of B still has one |

Steps 46–54 check the generated dashboard ([home-assistant.md](home-assistant.md#dashboard)) in a
browser, on a phone (about 390 px wide) and on a desktop, with A and B as for steps 29–45 (B with
GPS, a contact of A); for steps 51 and 52 C, another companion with GPS that A is not holding.

| # | Step | Expected |
| --- | --- | --- |
| 46 | In the container: `meshcore-home-gateway dashboard > /tmp/mesh.yaml` as root, then again with `--state-dir /nonexistent` into another file; on the Proxmox host: `pct exec <id> -- /usr/local/bin/meshcore-home-gateway dashboard > mesh.yaml` | YAML that starts with a comment naming the node and the release's version; on standard error "The map lists 1 contact with a position." (B), the chat pages for channels and for people and "This dashboard needs Home Assistant 2026.10 or later.", then "The map lists 0 contacts with a position."; the second file's *Map* has the note instead of the map; the host's file equals the first |
| 47 | Desktop: add the dashboard through the raw configuration editor, as the guide says; then the same file as a YAML-mode dashboard | three tabs, *Overview*, *Chats* and *Contacts*, and the pages without a tab, *Map*, *Gateway*, *Settings* and *Help*, each opened from *Overview* and with a back arrow; no red error card; the guide's menu words match the tested release (correct them otherwise) |
| 48 | Phone and desktop, each view, in the dark and the light theme | the sections stack in order on the phone; the tables fit or scroll inside their card, the page does not scroll sideways; the tiles show the gateway's names |
| 49 | Unplug A's USB cable; stop the gateway; start both again | within a minute the first line of *Overview* red *Radio disconnected.*, then red *Gateway offline.*, then green *All fine.* |
| 50 | Open B's chat page from *Chats*, type in its field *Write here*, tap Return, then *Send*; the same on a channel target's page; from B send `![](https://example.org/p.png) [x](https://example.org) <b>b</b>` | B receives; each field is empty once its message is queued; the field's label on one line inside the field, on the phone too; indented on each page the message, in italics while on its way, then with ✓✓ (delivered) for B and ✓ (sent) for the channel; B's text literal on its page and in *Latest messages*; the browser's network log has no request to example.org |
| 51 | C advertises; on *Contacts* pick C in *Add at once: pick a node heard nearby*; then paste a wrong key into *Add by key or contact link* and tap Return; rename B to `<i>x</i>[y](https://e.x)` in the app and advertise | C in *Nodes heard nearby*, then in *People and devices* within a minute, the result below the controls and the row *Contact* of *Latest of each kind* on *Gateway* "added to the radio"; for the wrong key "request refused" with its reason in words; B's new name literal in the table and on its chat page (a name with a line break cannot be typed in the app; the contract tests cover it) |
| 52 | Map: B walks 200 m away and back; C with GPS on; then make the dashboard again and paste it | B's trace; the hint names C until the new dashboard lists it |
| 53 | Update the gateway, or start a test installation of another version, without making the dashboard again | on *Overview* the amber version card with both versions, asking for the dashboard again (for another patch version too); gone once the dashboard is made again |
| 54 | A household user who is no administrator, on the phone; then open `/config/devices` as that user; then press `e`, search *Remove from radio* and open a contact's button (do not press it) | sees every view, sends from a chat page's field with *Send*, switches a person's *Ask for position and battery*, gets the question of a contact's *Remove* in *Add or remove* (do not confirm it), cannot edit the dashboard; the device page is refused; the entity search opens the button with *Press*, as the guide says (anyone can remove a contact that way) |

Steps 55 and 56 need an authenticator app (any TOTP app) on B's owner's phone, step 57 a node with MeshCore's sensor firmware, step 58 openHAB with its MQTT binding on the same broker.

| # | Step | Expected |
| --- | --- | --- |
| 55 | Set `[commands] codes_file`, run `meshcore-home-gateway commands enrol <B's key>`, scan `qrencode -t ansiutf8 '<line>'` with the app, restart the service. B sends `status <code>`, the same text anew within 30 s, then `status` | a `command` event `status` with empty `args`; then `received` shows `code_reused`, then `code_missing` |
| 56 | Set `[commands] reply = "all"` and `prefix = "Home: "` on a channel target; restart. B sends `status <code>`, then `status`; publish `Gate open` to the channel target | B's app shows `ok: status`, then `rejected: code_missing`, each confirmed in `delivery` with B's key as `target`; the channel shows `Home: Gate open` |
| 57 | A sensor (MeshCore's sensor firmware): `setperm <the gateway radio's key> 1` on it, add it as a contact, set `[telemetry] ask_types = ["chat", "sensor"]`, restart, switch its *Telemetry* on | its device gets *Telemetry*, *Telemetry state* and *Battery*; the state turns `no_position` (or `answering` with a GPS) after its first request |
| 58 | Set `[homie] enabled = true` with the ACL lines of [mqtt-api.md](mqtt-api.md#homie-homiehomie_device), restart; in openHAB add the discovered device; send `Hi` with B's node's *Send*; then `systemctl kill -s KILL meshcore-home-gateway` | openHAB lists the device `meshcore-radio1` with the node *Gateway* and a node per contact, B's battery, position, last heard and telemetry state; B receives `Hi` and `delivery` confirms it; after the kill the device turns `lost` within 1.5 × `keepalive_s` (90 s), `ready` again after the restart |

Steps 59 to 70 check a board, as radio A, for what only a board on a desk shows: run them for each
kind of board the documentation calls checked ([Boards](deployment.md#boards)): a board with the
ESP32-S3's own USB such as the Heltec V4 or a LilyGo T3-S3, one with a USB-UART bridge, and an
nRF52 board to compare. Write the board, its build, the firmware version and the results into the
pull request, and the boot time and the facts that differ from the table into
[platform-notes.md](platform-notes.md#meshcore-companion-firmware).

| # | Step | Expected |
| --- | --- | --- |
| 59 | Flash the build `<board>_companion_radio_usb` of the tested version; plug the board into the host; `ls -l /dev/serial/by-id`; then put it into its download mode (hold its boot button while it starts) and list again | one name that stays the same across replugs: on the ESP32-S3's own USB `ttyACM*` with Espressif and the chip's MAC address, behind a USB-UART bridge `ttyUSB*` after the bridge, on nRF52 `ttyACM*`; note whether the download mode shows the same name |
| 60 | With the service stopped, `meshcore-home-gateway probe --serial <device>` five times in a row; watch the screen, and the radio's uptime (`meshcore-home-gateway status` after a start, or `stats`) | no restart at an open or a close: the uptime keeps counting; the model, firmware code 14, frequency, bandwidth, SF and CR as set in the app, the power as the build table says; its maximum, which `probe` does not show, in `max_tx_power` of `meshcli -s <device> infos` ([deployment.md](deployment.md#changing-the-radios-settings)) (Heltec V4: 10 of 22) |
| 61 | Start the service, then power the board up; time from power to `radio connected` in the log | connected within the first steps of the back-off (1, 2, 4 … s); note the boot time |
| 62 | With the service stopped, set the radio's clock a few minutes ahead (`time <epoch>` of MeshCore's command line client, [deployment.md](deployment.md#changing-the-radios-settings)), then start the service: it restarts the radio to set the clock back ([troubleshooting](deployment.md#5-troubleshooting)) | the radio is back under the same device name within a few seconds plus one step of the back-off; note whether the USB device disappeared and came back; the clock is moved forward afterwards |
| 63 | Stop the service for 10 minutes while B sends messages; start it | the radio kept relaying (its counters rose); the messages that waited arrive, as many as its offline queue holds (16 on most builds); no broken frame reaches a document or the log beyond the discarded bytes at the start |
| 64 | Send long messages at the highest power the board allows, from the host's USB port | no restart (the uptime keeps counting); after a brown-out the radio comes back with its firmware, not in its download mode |
| 65 | With the gateway connected, press the board's reset button | the firmware starts again, not the download mode, and the gateway connects again; behind a USB-UART bridge note the outcome |
| 66 | Unplug the board and plug it in again; in a container also with another USB serial device plugged in between | `disconnected`, then `connected`; when the kernel numbered it anew, the log's `radio: cannot connect` says `is no longer on the host: it was plugged in again as` with the new name and number, and after `pct reboot <id>` `connected` ([deployment.md](deployment.md#5-troubleshooting)) |
| 67 | On a board with a screen and a button: press the button | the screen shows the latest message for about 15 s; an advert the button sends is zero hop |
| 68 | Read `battery_v` of a board without a battery, on USB power | note the value; it means nothing on USB power |
| 69 | 24 hours with telemetry and messages | no stall and no reconnect but the clock's restarts |
| 70 | Optional, with a power meter or an SDR: send at settings 0, 10 and 22 | the conducted power per setting; on a Heltec V4, write the measured gain into platform-notes.md |

Step 71 checks Enrolling
([ADR 0038](decisions/0038-enrolling-a-household-mode-that-ends-by-itself.md)) on the dashboard,
with a companion and its phone app that do not know the gateway yet: a new one, or B after its
app removed the gateway and A removed B (*Remove from radio*).

| # | Step | Expected |
| --- | --- | --- |
| 71 | On *Contacts*, switch *Enrolling* on and follow the block's steps on the device: add this home from the nodes it heard (compare the first digits of the key), allow it telemetry, press *Advert*; then pick it, first in *Add heard node*. Let a second device that adds contacts by itself listen. Leave the window open for 12 minutes, then switch it off. Last, set another `[radio.profile] name` and restart the service | A's advert within seconds of the switch, zero hop, without a position (an `advert` event `sent` with `source` `enrolling`), the next one about 10 minutes later; the app lists the gateway under its name, the second device has it as a contact; the block shows the device among the nodes heard and, once added, as asked, then its answer; *Telemetry* on on its device; a device that had not answered yet is asked again at its next *Advert*; *Enrolling* off at once: the block says *Off*, lists no nodes heard and shows the device under *Added the last time it was on*; after the restart one advert with the new name, which the app shows for the gateway |

### Where each step is checked

| Steps | Checked by |
| --- | --- |
| 1 | the installer, which reads the radio with `probe` on every installation; `tests/firmware/test_smoke.py` |
| 2 | the installer's self-test (`doctor`) after every installation and update; `tests/test_unit_run.py` under systemd; `tests/test_system.py` |
| 3–6, 10 | `tests/firmware/test_messages.py`; the unit tests of the outgoing queue and the inbox (`test_outbox.py`, `test_inbox.py`) |
| 7–9 | the unit tests (`test_text.py`, `test_outbox.py`, `test_budget.py`, `test_airtime.py`) |
| 11–13 | `tests/firmware/test_commands.py`; `test_commands.py`, `test_inbox.py` |
| 14 | `tests/firmware/test_radio_profile.py`; `test_profile.py` |
| 15 | the unit tests of the transport, the session and the outgoing queue (`test_transport.py`, `test_session.py`, `test_outbox.py`); a USB cable pulled out of a real host: not checked |
| 16 | `tests/test_system.py`; `tests/test_unit_run.py` |
| 17 | `tests/test_unit_run.py`: the watchdog of the CI runner's systemd |
| 18, 27, 28, 45–54 | the Home Assistant contract tests; the maintainer's use of the release candidate ([R2–R5](#release-check)) |
| 19 | the installer tests; the maintainer's update with the release candidate (R1) |
| 20 | not checked: Proxmox's behaviour, described in [deployment.md](deployment.md#what-the-script-does) |
| 21, 22, 26 | `tests/firmware/test_advert_check.py` (B added on request after its advert); the unit tests of links and cards (`test_links.py`) and of the contact manager; a replayed advert: not checked |
| 23, 24 | the unit tests of the contact manager (`test_contact_manager.py`) |
| 25 | the unit tests of the contact link (`test_links.py`); the phone app's scan: not checked |
| 29–44 | the firmware tests, in part ([below](#steps-2945-on-the-simulated-air)), and the unit tests of telemetry and adverts; the movement rule through the real scheduler and observer, with outliers, silence, adverts, exclusions, removals, time as no candidate and restarts (also a crash, one without the saved schedule, or one that cannot tell how long it was stopped) in any order (`test_movement.py`); the hours in real time, a real GPS and a radio over TCP: not checked |
| 55, 56 | `tests/firmware/test_commands.py` |
| 57 | the unit tests of telemetry from sensors (`test_telemetry_poller.py`); MeshCore's sensor firmware: not checked |
| 58 | the unit tests of the Homie documents (`test_homie.py`); openHAB: not checked, Homie is maintained by whoever uses it |
| 59–70 | not checked before a release: they need the board itself. The tests against the real firmware run its source built for Linux ([below](#builds-of-the-firmware)); the transport's tests check that it asserts DTR and clears RTS (`test_transport.py`) |
| 71 | `tests/firmware/test_enrolling.py`: the window's advert, the companions that add and list the gateway, the order of *Add heard node*, the inclusion and both requests, the advert after a new name; the unit tests of Enrolling (`test_enrolling.py`, `test_enrolling_service.py`, `test_advertiser.py`, `test_telemetry_poller.py`) for the 10 minutes, the daily cap, the window's end and a restart; the Home Assistant contract tests for the switch, the button and the block; the phone app and a window of real minutes: not checked |

### Steps 29–45 on the simulated air

The [firmware tests](#scenarios-of-the-hardware-checklist) play parts of steps 29–43 against the
real firmware, with the gateway's service: the telemetry steps on a shortened schedule, the steps
on adverts with telemetry off. The last column says what they cannot show.

| # | Shown by the firmware tests | Not shown by them |
| --- | --- | --- |
| 29 | **partly**, `test_first_start.py`: the first-start hold (`paused`, `first_start` from connected, one warning with the number of companions, no request; the hour shortened to 15 s); on the later start the first request 75.6 s after connected, direct; B's document with the position from telemetry, `position_accuracy_m` 15, `answering`, `battery_v` as B's app reads it; *Telemetry* `answered` once; an answer of 28 bytes | the hour itself; the intervals (15, 31 and 47 minutes, 82 s behind a repeater); Home Assistant's entities and log; a real board's battery and MCU temperature; `telemetry_airtime_1h_s` against `stats.tx_airtime_1h_s` (the simulation measures its own estimate) |
| 30 | **partly**, B's part, `test_permissions.py`: "No", nothing allowed, base only, base and location, everything, the gateway removed give silence, silence, battery and MCU temperature only, the position, the same (B has no environment sensor), silence; every request direct; `no_answer` without `unanswered`, then `no_position`, then `answering` | B2 and C: their sensors; the app's labels and counts |
| 31 | **partly**, the firmware's part, `test_adverts_and_positions.py`: with the GPS on and no fix a companion still sends a position, its last fix, after a reboot the saved one at altitude 0. The expected "without position" for "on without a fix" does not hold for this firmware | the whole step: check "on without a fix" with a real GPS; the 24 h at rest and the distances of its holds |
| 33 | **partly** (most), `test_paths.py`: the requests on the stale direct path go unanswered, direct, without a path reset; B's flooded message brings A the path over the repeater (0x81); the next request goes direct over the repeater and is answered | the app's own retries (scripted: one direct attempt, then the path reset and the flood) |
| 34 | **fully**, `test_answer_sizes.py`: 28 bytes with 9 zero bytes direct, over no, one and two repeaters; after a flood 26 with 7 to a neighbour, 25 with 6 over one repeater, 24 with 5 over two; no "bytes not decoded"; an answer held back past the wait is taken as late until the next request, and after it the radio pushes it as 0x8C, which the gateway ignores | a check with each firmware release; here the late answer comes from the air's delay knob on a neighbour, not from distance |
| 35 | **partly** (most), the ordering rules, `test_message_order.py`: no request between a message's queueing and its confirmation, nor within 10 s after, for a message right after a flooded request and for messages while B is asked; the wait of the message after the flood is recorded, not judged | a large table read; the waits on a real radio over USB |
| 39 | **partly** (most), `test_paths.py`: over two repeaters, the flooded RESPONSE after a direct request in the packet log (`rx`), `telemetry_mesh_airtime_1h_s` up by the direct request plus 12.6 s, A's path back 3.0 s later, the next answer direct | whether 12.6 s matches real air; the SNR and RSSI in `rx` are those the test gives the links |
| 41 | **partly**, `test_advert_check.py`. Beside A, sharing on with a GPS fix: within 3 s of the button's advert reaching A (2.0 s measured), `advert_carries_position` `true` with `advert_checked_at` the advert's time, B in the index's `advert_carries_position` (the gateway's sensor), the advert's position on B's document, one `position_in_advert` without a coordinate, the info line; sharing off: `false`, B out of the index, the advert position gone, `advert_position` still `true`, the info line "no position (the radio's record keeps an older one)", no event; within seconds the gateway clears the record's position: one `position_cleared`, `advert_position` `false`. An advert the radio takes with the clear's write (A's loop held between two passes for that moment) is never checked: `advert_carries_position` turns `true`, without an event, until B's next advert is checked `false`. Behind the repeater: the button's zero-hop advert reaches only the repeater, `last_advert_at` stays; the app's flood advert is checked, one hop, with one event, and the next one moves `advert_checked_at` without a second. Added after it was heard: A, which never held B, gets B's advert as a node it does not add; B added with `add_contact` starts `true` with `advert_checked_at` that advert's time, one `position_in_advert` after `added`, no position until B's next advert, which raises no second event. The advert's hops, SNR and RSSI are those of the direct reception the radio took, not of the repeater's copy logged after it (`rx` shows both). Without its own log: a stand-in sends A a late copy of B's older advert, then B's next advert over 63 hops, too long for the radio's packet log; the radio takes it, and the gateway gives it no hops, SNR or RSSI (not those of the late copy, the frame before the push) and no check (`advert_checked_at` stays, one debug line "not checked (not logged)", no second event). Forged copies and a receive delay above 0 are shown only by the unit tests (`tests/test_observer.py`, `tests/test_adverts.py`) | Home Assistant: *Position in adverts*, the gateway's sensor, the tracker; the repeat with B excluded from telemetry and included again; *Remove from radio* and *Add heard node* (here B was never on A); B asked after the add, and its telemetry position; the time on a real radio over USB |
| 42 | **not yet**: `test_adverts_and_positions.py` shows the saved position in telemetry after a reboot, not in adverts | all |
| 43 | **partly**, `test_advert_check.py`: a restart after the check `true` keeps it (`advert_checked_at`, the advert position) and raises no event; after each run `state.json` `advert_checks` holds B's advert time and flag, no position. Checked `false`, stopped, B shares and advertises beside A, started: `advert_checked_at` older than `last_advert_at`, `advert_carries_position` `true` and B in the index, no position on B's document, no event, one debug line "not checked"; the next Advert checks it, `advert_checked_at` moves, one `position_in_advert`; B's document is never cleared | Home Assistant's sensors and the tracker; the first start without a stored check |
| 32, 36, 37, 38, 40, 44, 45 | **not yet**: they take hours, Home Assistant, a browser, a TCP interface or a USB cable | all |

Steps 46–54 need Home Assistant in a browser; the dashboard's contract tests
(`home-assistant/tests/test_dashboard.py`) show what Home Assistant does with the file, not what
the frontend draws.
