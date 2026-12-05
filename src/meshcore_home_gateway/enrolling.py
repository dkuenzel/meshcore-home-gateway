"""Enrolling (ADR 0038): a household mode that ends by itself. The rules are core.enrolling's;
this is the part that keeps them and acts on them.

* **The requests.** The advertiser hands a request on `advert/send` with the key `enrolling`
  here once its form, `retained` and the rate of such requests passed. A request taken changes
  the window, is written to the state file at once and ends in the `enrolling` document with its
  id, also when it changed nothing. One with the id of the last request taken, within COPY_S, is
  a copy (a QoS 1 resend) and changes nothing. A request whose write fails takes effect in
  memory, and the next write of the state file takes it; meanwhile no advert of the window goes,
  as only an advert whose time is on disk may.
* **The window's adverts.** The first goes when the window opens, through the advertiser
  (`own()`); then one at the bridge's status tick, once the advertiser's 10 minutes since the
  last advert of any source are over and the daily cap allows one. No new timer: a window ends
  at the first tick after its end, and no advert goes after it, as each attempt checks the time.
  An attempt refused before the radio is tried again at the next tick; after one the worker
  refused once it read the radio's clock (`clock_unknown`, `clock_ahead`), or one that failed
  once written, the next waits INTERVAL_S, so that a clock that stays ahead costs one read of it
  every 10 minutes. Why the advert waits is the document's `advert_waiting`.
* **The radio's key and name** at each connect, after the managed profile's writes, against
  those of the last connect; the tick's write of the state file stores what changed, as a connect
  that a crash cuts short compares them again at the next one. Another name, where the profile
  writes to the radio, makes one advert of the gateway's own due (`new_name`), which a tick sends
  through the same path as the window's, counted in the daily cap, until one goes: any advert
  that carries the name settles it. Another key makes none: it closes an open window and starts
  the finding `radio_key_changed`, which `on_key_changed` tells the findings board until a
  window opens, at most 7 days.
* **The state file's section** `enrolling` (state.EnrollingRecord), settled with the host's clock
  at the start and at each tick, before the tick's write of the state file, which stores what
  the settle changed.
* **The advertiser's ledger.** The claim of an advert at the radio's lock puts its time into the
  section, and for one of the gateway's own one more into the daily cap; the charge of its
  airtime writes the file at once, with the budget's level. A claim taken back (the radio built
  no advert, or the file could not take the time of the gateway's own) puts the section back. The
  advertiser starts its 10 minutes from the stored time of the last advert (`advert_at`), so that
  a restart does not allow one at once.
* **The document** `enrolling`, retained: published when it changes (a request, the window's
  end, an advert written, a press too, `advert_waiting`, the count of the last 24 hours), again
  for each request taken, and at every broker connect.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Protocol

from meshcore_home_gateway.advertiser import INTERVAL_S
from meshcore_home_gateway.core import enrolling
from meshcore_home_gateway.core.enrolling import Action, OwnSource, Stored
from meshcore_home_gateway.mqtt.payloads import encode
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.observer import Publisher, observe
from meshcore_home_gateway.state import EnrollingRecord
from meshcore_home_gateway.views import AdvertSource, enrolling_document, iso

log = logging.getLogger(__name__)

# the worker's refusals once it read the radio's clock: the next attempt waits INTERVAL_S
CLOCK_REFUSALS = frozenset({"clock_unknown", "clock_ahead"})


class Adverts(Protocol):
    """The advertiser (ADR 0033), as Enrolling asks it for the gateway's own adverts."""

    def own(self, source: OwnSource) -> str | None:
        """The reason one may not go now, or None once the worker has it."""

    def next_at(self) -> float | None:
        """When the 10 minutes since the last advert end (wall clock); None once they are
        over."""


class Enrolling:
    def __init__(
        self,
        record: EnrollingRecord,
        bus: Publisher,
        topics: Topics,
        *,
        monotonic: Callable[[], float],
        wall_clock: Callable[[], float],
    ) -> None:
        """The section as stored, settled: a time ahead of the host's clock is set to now, an
        end more than 2 hours ahead closes the window, and the next write of the state file
        stores what changed. `adverts`, the advertiser, comes once it is built: it takes this
        as its ledger."""
        self._record, self._bus, self._topic = record, bus, topics.enrolling
        self._mono, self._wall = monotonic, wall_clock
        loaded = record.load()
        self._stored = enrolling.settle(loaded, wall_clock())
        if self._stored != loaded:
            record.put(self._stored)
        self.adverts: Adverts | None = None
        self._before: Stored | None = None  # the section before the last claim
        self._last_request: tuple[str, float] | None = None  # its id, when (monotonic)
        # after an attempt the worker refused once it read the radio's clock, or one that
        # failed once written: when the next may go (monotonic, wall)
        self._retry: tuple[float, float] | None = None
        self._waiting: str | None = None  # the document's `advert_waiting`
        self._published: bytes | None = None
        # told the radio's new key, its first 12 digits, while the finding `radio_key_changed`
        # lasts, and None once it ended: the findings board
        self.on_key_changed: list[Callable[[str | None], None]] = []
        self._changed_key: str | None = None  # as last told

    @property
    def advert_at(self) -> float | None:
        """The last advert written to the radio, of any source (wall clock); never ahead of the
        host's clock at the start."""
        return self._stored.advert_at

    # --- the requests ---------------------------------------------------------------------------

    def request(self, action: Action, request_id: str) -> None:
        """A request on `advert/send` with the key `enrolling` (the advertiser checked its form,
        `retained` and the rate): the window changed and written at once, unless it is a copy;
        the first advert when the window opens; the document with its id, in any case."""
        mono, now = self._mono(), self._wall()
        if enrolling.is_copy(request_id, self._last_request, mono):
            log.info("enrolling request %s ignored: a copy of the last one taken", request_id)
        else:
            opened = not enrolling.is_open(self._stored, now)
            self._stored = enrolling.request(self._stored, action, request_id, now)
            self._last_request = (request_id, mono)
            self._record.save(self._stored)  # if not, the next write of the state file takes it
            if enrolling.is_open(self._stored, now):
                until = iso(self._stored.until)
                log.info("enrolling %s (request %s): open until %s", action, request_id, until)
                if opened:  # its first advert goes now
                    self._advert(now, mono)
            else:
                log.info("enrolling %s (request %s): closed", action, request_id)
                self._advert(now, mono, attempt=False)
            self._key_finding(now)  # a window that opens ends it
        self._publish(now, force=True)

    # --- the radio's key and name ---------------------------------------------------------------

    def connected(self, key: str, name: str, profile_writes: bool) -> None:
        """A connect, after the managed profile's writes: the radio's key and name against those
        of the last connect, for the tick's write of the state file. Another name where the
        profile writes to the radio (`profile_writes`) makes one advert of the gateway's own
        due, which the next tick sends; another key makes none, closes an open window and starts
        the finding `radio_key_changed`."""
        now, before = self._wall(), self._stored
        after = enrolling.connected(before, key, name, profile_writes=profile_writes, now=now)
        if after != before:
            _log_connect(before, after, profile_writes=profile_writes)
            self._put(after)
        self._key_finding(now)
        self._publish(now)

    # --- the status tick ------------------------------------------------------------------------

    def tick(self) -> None:
        """The bridge's status tick, before its write of the state file: the section settled
        with the host's clock, the window's end, the next advert of the gateway's own, and the
        document if it changed."""
        mono, now = self._mono(), self._wall()
        settled = enrolling.settle(self._stored, now)
        if settled != self._stored:
            self._put(settled)
        self._advert(now, mono)
        self._key_finding(now)  # it ends 7 days after the change
        self._publish(now)

    def republish(self) -> None:
        """The broker connected: the document again, as every retained one."""
        self._publish(self._wall(), force=True)

    def _advert(self, now: float, mono: float, *, attempt: bool = True) -> None:
        """One of the gateway's own adverts, if one is due and nothing holds it back (with
        `attempt`); else why it waits. The 10 minutes are no reason: the document's
        `next_advert_at` says when they end. The cap is, while it frees one only after them."""
        source, adverts = enrolling.due(self._stored, now), self.adverts
        if source is None or adverts is None:
            self._waiting = None
            return
        if self._retry is not None and mono < self._retry[0]:
            return  # the reason of the attempt that waits stays
        free, after = enrolling.cap_free_at(self._stored, now), adverts.next_at()
        if free is not None and (after is None or after < free):
            self._waiting = "daily_cap"
        elif after is not None:
            self._waiting = None
        elif attempt:
            self._waiting = adverts.own(source)

    # --- the advertiser's ledger ----------------------------------------------------------------

    def claim(self, at: float, name: str, source: AdvertSource) -> None:
        """An advert claimed at the radio's lock at `at`, carrying `name`: put into the section,
        which the charge of its airtime writes."""
        self._before = self._stored
        self._put(enrolling.claim(self._stored, at, name, own=source != "request"))

    def unclaim(self) -> None:
        """The last claim taken back: the section as before it, with what changed meanwhile;
        the refund of its airtime writes it."""
        if self._before is not None:
            self._put(enrolling.unclaim(self._stored, self._before))
            self._before = None

    def written(self, source: AdvertSource) -> None:
        """The radio queued an advert, of any source: the document gets its time, and the next
        advert of the gateway's own waits for the 10 minutes it started."""
        self._retry = None
        self._advert(self._wall(), self._mono(), attempt=False)
        self._publish(self._wall())

    def refused(self, reason: str) -> None:
        """One of the gateway's own adverts was not written, for `reason`: the next tick tries
        again, or the one INTERVAL_S later once the radio's clock was read."""
        self._waiting = reason
        if reason in CLOCK_REFUSALS:
            self._wait()
        self._publish(self._wall())

    def failed(self, reason: str) -> None:
        """One of the gateway's own adverts failed once written (its `failed` event says why):
        the next waits INTERVAL_S, so that a radio that keeps failing does not fill the event's
        history."""
        self._waiting = None
        self._wait()
        self._publish(self._wall())

    def _wait(self) -> None:
        self._retry = (self._mono() + INTERVAL_S, self._wall() + INTERVAL_S)

    def _put(self, stored: Stored) -> None:
        self._stored = stored
        self._record.put(stored)

    def _key_finding(self, now: float) -> None:
        """The finding `radio_key_changed` to its listeners when it starts or ends."""
        changed = enrolling.changed_key(self._stored, now)
        if changed != self._changed_key:
            self._changed_key = changed
            for listener in self.on_key_changed:
                observe(listener, changed)

    # --- the document ---------------------------------------------------------------------------

    def _publish(self, now: float, *, force: bool = False) -> None:
        """The document, retained, if it changed or `force`."""
        payload = encode(self._document(now))
        if payload == self._published and not force:
            return
        self._published = payload
        self._bus.publish(self._topic, payload, retain=True)

    def _document(self, now: float) -> dict[str, Any]:
        after = self.adverts.next_at() if self.adverts is not None else None
        if self._retry is not None and self._mono() < self._retry[0]:
            after = self._retry[1] if after is None else max(after, self._retry[1])
        return enrolling_document(
            self._stored,
            now,
            next_advert_at=enrolling.next_advert_at(self._stored, now, after),
            advert_waiting=self._waiting,
        )


def _log_connect(before: Stored, after: Stored, *, profile_writes: bool) -> None:
    """What a connect changed of the radio's key and name. Names with %r: anyone who may set the
    radio's name chooses its characters (ADR 0034)."""
    key, name = after.radio_key or "", after.radio_name
    if before.radio_key is None:
        log.info("enrolling: the radio's key %s… and its name %r stored", key[:12], name)
    elif key != before.radio_key:
        log.warning(
            "the radio has a new key %s… (it was %s…): no advert of the gateway's own; if it was "
            "reset or replaced on purpose, open Enrolling, so that the household's companions add "
            "this home again",
            key[:12],
            before.radio_key[:12],
        )
    elif after.name_advert is not None:
        log.info("the radio's name is now %r: one advert of the gateway's own is due", name)
    elif not profile_writes:
        log.info(
            "the radio's name is %r: no advert of the gateway's own, as the managed profile does "
            "not write to the radio",
            name,
        )
    else:  # every node drops an advert without a name
        log.info("the radio has no name: no advert of the gateway's own")
