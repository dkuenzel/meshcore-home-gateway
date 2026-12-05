"""Adverts of the radio (ADR 0033): make it send its advert once to the radios in direct range,
zero hop, never with a position, on a request or for the gateway itself (ADR 0038).

A request on `advert/send` is checked at once, in this order, and refused with the first reason
that holds: its form (`too_large`, `invalid_utf8`, `invalid_request`), a left-over (`retained`,
`empty`), the radio (`no_radio`, `untested_firmware`, `advert_location`, `no_name`), and then
what passes (`busy`, `too_soon`, `messages_waiting`, `airtime_budget`, and `rate_limited`, the
radio work of the requests that pass). A request that repeats the id of the one in progress, or
of the advert that started the 10 minutes, is a copy (a QoS 1 resend) and is ignored. A JSON
object with the key `enrolling` asks for Enrolling instead (ADR 0038): after its form (a value
other than `on`, `extend` or `off` is `invalid_request`), `retained` and its own rate
(`rate_limited`), Enrolling takes it, and the `enrolling` document is its outcome. The gateway's
own adverts (Enrolling's, and the one after a new name) pass the same checks after the form,
without a token of the requests' radio work, which stays theirs: `own()` returns the reason, or
hands the advert to the worker.

One worker takes the adverts that pass, one at a time: it reads the radio's clock afresh
(`clock_unknown`, `clock_ahead`), then writes SEND_SELF_ADVERT without its flood byte. Once the
command holds the radio, the claim asks the ledger whether the gateway's own advert is still due
(a window can close while the clock is read: then it is withdrawn, and nothing says so), and
checks the radio's firmware, its position policy, its name, the 10 minutes, the messages and the
budget again; then it puts the advert's time into the ledger's section of the state file,
charges the advert's airtime, which writes the file with the budget's level, and starts the 10
minutes. A message that came while the clock was read goes first, and nothing is counted for an
advert that was not written. The gateway's own advert goes only once its time is on disk, so
that a crash loop never grants one more: if the file cannot take it, the claim puts the section
back, gives the airtime back and withdraws it (`state_file`). A request's advert goes anyway,
its time kept in memory until a write succeeds. A radio that answers with an error built no
advert: the section goes back, its airtime is given back and the 10 minutes do not start. The 10
minutes start from the stored time of the last advert at the start, so that they survive a
restart, and stay on the monotonic clock within a run.

Every advert request that is not a copy ends in one `advert` event with the source `request`:
`sent` (the radio queued it), `refused` (nothing was written; at a bounded rate) or `failed`
(written and not confirmed: the radio's error, a connection lost after the write, or a bug); so
does an Enrolling request that is refused. The gateway's own adverts end in `sent` or `failed`
with their source and an id the gateway made; a refusal goes only to the ledger, which keeps why
the advert waits.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Protocol

from meshcore_home_gateway import request_form
from meshcore_home_gateway.core import profile as policy
from meshcore_home_gateway.core.airtime import self_advert_bytes, time_on_air_s
from meshcore_home_gateway.core.budget import RateLimit
from meshcore_home_gateway.core.clock import CLOCK_OFF_S
from meshcore_home_gateway.core.enrolling import (
    ACTIONS,
    REQUESTS_BURST,
    REQUESTS_PER_S,
    Action,
    OwnSource,
)
from meshcore_home_gateway.health import FAILURES
from meshcore_home_gateway.mqtt.payloads import encode
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.observer import Publisher
from meshcore_home_gateway.outbox import Delivery
from meshcore_home_gateway.ports import (
    AdvertRequest,
    CommandFailedError,
    NotSentError,
    RadioError,
    RadioInfo,
    RadioPort,
)
from meshcore_home_gateway.radio_link import RadioLink
from meshcore_home_gateway.request_form import RefusedError
from meshcore_home_gateway.views import AdvertSource, self_advert_event

log = logging.getLogger(__name__)
log.addFilter(FAILURES)  # caught bugs counted, their tracebacks thinned out

INTERVAL_S = 600.0  # at most one advert written to the radio per this
REFUSED_EVENTS_PER_S, REFUSED_EVENTS_BURST = 20.0, 100.0  # as the contact requests'
REFUSED_REPORT_INTERVAL_S = 60.0
# radio work: each request that passes its checks reads the radio's clock, also when the worker
# then refuses it (a clock ahead); as the contact requests'
WORK_PER_S, WORK_BURST = 1 / 60, 10.0
ENROLLING = "enrolling"  # the key of a request for Enrolling (ADR 0038)
NOT_DUE = "not_due"  # the claim withdrew an advert of the gateway's own that is no longer due
_ACTIONS: Final[dict[str, Action]] = {action: action for action in ACTIONS}


class Ledger(Protocol):
    """Enrolling (ADR 0038): where the adverts are kept across a restart, what becomes of the
    gateway's own, and the requests for it on `advert/send`."""

    def request(self, action: Action, request_id: str) -> None:
        """A request for Enrolling that passed its form, `retained` and the rate."""

    @property
    def advert_at(self) -> float | None:
        """The last advert written to the radio, of any source (wall clock, not ahead)."""

    def due(self, source: OwnSource) -> bool:
        """Whether the gateway's own advert of `source` is still due: the claim asks again, as
        a window can close while the radio's clock is read."""

    def claim(self, at: float, name: str, source: AdvertSource) -> None:
        """An advert claimed at the radio's lock at `at`, carrying `name`: put into the state
        file, which the charge of its airtime writes."""

    def unclaim(self) -> None:
        """The last claim taken back: put the section back as it was before it."""

    def written(self, source: AdvertSource) -> None:
        """The radio queued the advert."""

    def refused(self, reason: str) -> None:
        """One of the gateway's own adverts was not written, for `reason`."""

    def failed(self, reason: str) -> None:
        """One of the gateway's own adverts failed once written: its `failed` event says why."""


@dataclass(frozen=True, slots=True)
class _Job:
    """An advert handed to the worker: its id, the session its checks found, and its source."""

    id: str
    session: RadioPort
    source: AdvertSource


@dataclass(slots=True)
class _Claim:
    """What the claim at the radio's lock decided for one advert."""

    reason: str | None = None  # why it withdrew the advert
    name: str | None = None  # the name the advert carries, once claimed
    airtime_s: float | None = None
    # the last advert written before this one, and its request's id
    before: tuple[tuple[float, float] | None, str | None] = (None, None)


class Advertiser:
    def __init__(
        self,
        bus: Publisher,
        topics: Topics,
        *,
        radio: RadioLink,
        outbox: Delivery,
        ledger: Ledger,
        monotonic: Callable[[], float],
        wall_clock: Callable[[], float],
    ) -> None:
        """`ledger`: where the adverts are stored; the 10 minutes start from its last one."""
        self._bus, self._topics = bus, topics
        self._radio, self._outbox, self._ledger = radio, outbox, ledger
        self._mono, self._wall = monotonic, wall_clock
        self._jobs: asyncio.Queue[_Job] = asyncio.Queue(maxsize=1)
        self._active: str | None = None  # the id of the advert between its checks and outcome
        # the last advert written: monotonic, wall; the stored one at the start, its age from
        # the wall clock
        self._last: tuple[float, float] | None = None
        if (stored := ledger.advert_at) is not None:
            self._last = (monotonic() - (wall_clock() - stored), stored)
        self._last_id: str | None = None  # the id of the request that wrote it
        self._refusals = RateLimit(REFUSED_EVENTS_PER_S, REFUSED_EVENTS_BURST, now=monotonic())
        self._work = RateLimit(WORK_PER_S, WORK_BURST, now=monotonic())
        # Enrolling's requests, each written to the state file at once (ADR 0038)
        self._enrolling = RateLimit(REQUESTS_PER_S, REQUESTS_BURST, now=monotonic())
        self._unpublished = 0
        self._next_report = monotonic()

    # --- accept ---------------------------------------------------------------------------------

    def accept(self, request: AdvertRequest) -> None:
        """At once: hand a request for Enrolling to it; ignore a copy of an advert request,
        refuse one, or hand it to the worker."""
        request_id = secrets.token_hex(4)
        try:
            given, envelope = _form(request.payload)
            request_id = given or request_id
            if envelope is not None and ENROLLING in envelope:
                self._enrol(request, envelope[ENROLLING], request_id)
                return
            if given is not None and self._copy(given):
                log.info("advert request %s ignored: a copy of one taken", given)
                return
            session = self._checked(request)
        except RefusedError as exc:
            self._refuse(request_id, exc.reason)
            return
        except Exception:  # a bug: the request still ends, the next one is checked
            log.exception("advert request %s: checks failed", request_id)
            event = self_advert_event(
                "failed",
                request_id,
                source="request",
                reason="internal_error",
                next_at=self.next_at(),
            )
            self._publish(event)
            return
        self._hand_over(_Job(request_id, session, "request"))

    def _enrol(self, request: AdvertRequest, value: object, request_id: str) -> None:
        """A request for Enrolling (ADR 0038): its value, a left-over and the rate of such
        requests checked; then Enrolling's, whose document ends it."""
        action = _ACTIONS.get(value) if isinstance(value, str) else None
        if action is None:
            raise RefusedError("invalid_request")
        if request.retained:
            raise RefusedError("retained")
        if not self._enrolling.allow(self._mono()):
            raise RefusedError("rate_limited")
        self._ledger.request(action, request_id)

    def own(self, source: OwnSource) -> str | None:
        """One of the gateway's own adverts (ADR 0038): the checks of a request after its form,
        without a token of the requests' radio work; the reason it may not go now, or None once
        the worker has it."""
        try:
            session = self._ready()
        except RefusedError as exc:
            return exc.reason
        self._hand_over(_Job(secrets.token_hex(4), session, source))
        return None

    def _hand_over(self, job: _Job) -> None:
        """To the worker: one advert at a time, so its queue of one is never full (`busy`)."""
        self._active = job.id
        self._jobs.put_nowait(job)

    def _copy(self, request_id: str) -> bool:
        """Whether this is the id of the request in progress, or of the one whose advert went
        out, or may have, in the last INTERVAL_S. A request that ended with nothing sent leaves
        no id: the same request again is one of its own."""
        if request_id == self._active:
            return True
        return request_id == self._last_id and self.next_at() is not None

    def _checked(self, request: AdvertRequest) -> RadioPort:
        """The checks after the form, in their documented order; the session they found."""
        if request.retained:
            raise RefusedError("retained")
        if not request.payload:
            raise RefusedError("empty")
        session = self._ready()
        if not self._work.allow(self._mono()):  # last: only a request the radio would serve
            raise RefusedError("rate_limited")
        return session

    def _ready(self) -> RadioPort:
        """The checks of every advert before the radio is asked: the radio, its firmware,
        position policy and name, one advert at a time, the 10 minutes, the messages and the
        budget; the session they found."""
        session = self._radio.live()
        info = session.info if session is not None else None
        if session is None or info is None:
            raise RefusedError("no_radio")
        busy = "busy" if self._active is not None else None
        reason = self._radio_refusal(info) or busy or self._refusal(info)
        if reason is not None:
            raise RefusedError(reason)
        return session

    def _radio_refusal(self, info: RadioInfo) -> str | None:
        """Why this radio sends no advert: firmware the gateway is not tested with, a position
        in it (its policy as the radio reports it, also while the profile only observes), or no
        name, which every node drops."""
        if info.device.firmware_code not in policy.TESTED_FIRMWARE:
            return "untested_firmware"
        if info.self_info.advert_location != 0:
            return "advert_location"
        if not info.name:
            return "no_name"
        return None

    def _refusal(self, info: RadioInfo) -> str | None:
        """Why no advert may go now: the 10 minutes, a message on its way, the budget."""
        if self._last is not None and self._mono() - self._last[0] < INTERVAL_S:
            return "too_soon"
        if self._outbox.activity.busy:
            return "messages_waiting"
        if not self._outbox.airtime_free(_airtime_s(info), info.lora):
            return "airtime_budget"
        return None

    # --- the worker -----------------------------------------------------------------------------

    async def run(self) -> None:
        """One advert at a time."""
        while True:
            job = await self._jobs.get()
            claim = _Claim()
            try:
                await self._handle(job, claim)
            except asyncio.CancelledError:
                raise
            except Exception:  # a bug: the advert still ends, the worker goes on
                log.exception("advert %s %s failed", job.source, job.id)
                self._failed(job, "internal_error", claim)
            finally:
                self._active = None

    async def _handle(self, job: _Job, claim: _Claim) -> None:
        try:
            await self._write(job, claim)
        except RefusedError as exc:
            if job.source == "request":
                self._refuse(job.id, exc.reason)
            elif exc.reason == NOT_DUE:  # the window closed meanwhile: nothing waits
                log.info("advert %s %s withdrawn: no longer due", job.source, job.id)
            else:  # the ledger keeps why it waits: an event for each try would fill a history
                log.info("advert %s %s not written: %s", job.source, job.id, exc.reason)
                self._ledger.refused(exc.reason)
            return
        except CommandFailedError as exc:  # the radio built no advert (MyMesh.cpp:1304-1316)
            self._unclaim(claim)
            reason = exc.reason
        except RadioError:  # lost after the write: it may have gone out
            reason = "outcome_unknown"
        else:
            self._sent(job, claim)
            return
        log.warning("advert %s %s failed: %s", job.source, job.id, reason)
        self._failed(job, reason, claim)

    def _sent(self, job: _Job, claim: _Claim) -> None:
        log.info(
            "advert %s %s: sent with the name %r, %.2f s of airtime",
            job.source,
            job.id,
            claim.name,
            claim.airtime_s,
        )
        self._ledger.written(job.source)
        event = self_advert_event(
            "sent",
            job.id,
            source=job.source,
            name=claim.name,
            airtime_s=claim.airtime_s,
            next_at=self.next_at(),
        )
        self._publish(event)

    async def _write(self, job: _Job, claim: _Claim) -> None:
        """The clock read afresh, then the advert with its claim; RefusedError when nothing was
        written."""
        session = self._radio.live()
        if session is not job.session or session.info is None:
            raise RefusedError("no_radio")
        try:
            offset = await session.read_clock_offset()  # never the heartbeat's: it can jump
        except CommandFailedError:  # an answer, but no time: never send with a clock unchecked
            raise RefusedError("clock_unknown") from None
        except RadioError:
            raise RefusedError("no_radio") from None
        if offset > CLOCK_OFF_S:  # it would block the next advert (core.clock)
            raise RefusedError("clock_ahead")
        try:
            written = await session.send_self_advert(
                unless=lambda: self._claim(session, job, claim)
            )
        except NotSentError:  # closed before the claim: nothing counted
            raise RefusedError("no_radio") from None
        if not written:
            raise RefusedError(claim.reason or "internal_error")

    def _claim(self, session: RadioPort, job: _Job, claim: _Claim) -> bool:
        """At the radio's lock, before the write: True withdraws the advert (nothing counted,
        `claim.reason` says why). Else its time goes into the ledger, its airtime is charged,
        which writes both at once, and the 10 minutes start, with a request's id as the one
        whose copies are ignored. The gateway's own advert goes only while it is still due and
        once the file took its time (ADR 0038): if not, the section goes back before the
        airtime, whose write stores it once the file can be written again."""
        if job.source != "request" and not self._ledger.due(job.source):
            claim.reason = NOT_DUE
            return True
        info = session.info
        if info is None:
            claim.reason = "no_radio"
            return True
        claim.reason = self._radio_refusal(info) or self._refusal(info)
        if claim.reason is not None:
            return True
        airtime, now = _airtime_s(info), self._wall()
        self._ledger.claim(now, info.name, job.source)
        if not self._outbox.spend_airtime(airtime) and job.source != "request":
            self._ledger.unclaim()
            self._outbox.refund_airtime(airtime)
            claim.reason = "state_file"
            return True
        claim.before = (self._last, self._last_id)
        self._last = (self._mono(), now)
        self._last_id = job.id if job.source == "request" else None
        claim.name, claim.airtime_s = info.name, airtime
        return False

    def _unclaim(self, claim: _Claim) -> None:
        """The radio built no advert: its time out of the ledger, then its airtime back, whose
        write stores both; the 10 minutes and the id as before the claim."""
        if claim.airtime_s is None:  # not claimed: nothing to undo
            return
        self._ledger.unclaim()
        self._outbox.refund_airtime(claim.airtime_s)
        self._last, self._last_id = claim.before
        claim.airtime_s = None

    def next_at(self) -> float | None:
        """When the next advert may go (wall clock), if one was written in the last 10 minutes."""
        last = self._last
        if last is None or self._mono() - last[0] >= INTERVAL_S:
            return None
        return last[1] + INTERVAL_S

    # --- events ---------------------------------------------------------------------------------

    def _failed(self, job: _Job, reason: str, claim: _Claim) -> None:
        if job.source != "request":
            self._ledger.failed(reason)
        event = self_advert_event(
            "failed",
            job.id,
            source=job.source,
            reason=reason,
            name=claim.name,
            airtime_s=claim.airtime_s,
            next_at=self.next_at(),
        )
        self._publish(event)

    def _refuse(self, request_id: str, reason: str) -> None:
        """Nothing was written; at a bounded rate: a flood of requests must not flood the bus."""
        log.info("advert request %s refused: %s", request_id, reason)
        if not self._refusals.allow(self._mono()):
            self._unpublished += 1
            self.report_unpublished()
            return
        event = self_advert_event(
            "refused", request_id, source="request", reason=reason, next_at=self.next_at()
        )
        self._publish(event)

    def _publish(self, event: dict[str, object]) -> None:
        self._bus.publish(self._topics.advert_event, encode(event))

    def report_unpublished(self) -> None:
        now = self._mono()
        if self._unpublished and now >= self._next_report:
            log.warning(
                "advert events of refused requests not published (limit %g per second, bursts "
                "of %g): %d",
                REFUSED_EVENTS_PER_S,
                REFUSED_EVENTS_BURST,
                self._unpublished,
            )
            self._unpublished = 0
            self._next_report = now + REFUSED_REPORT_INTERVAL_S


def _form(payload: bytes) -> tuple[str | None, dict[str, Any] | None]:
    """The request's id, if its JSON form gives one, and that JSON object; RefusedError for a
    wrong form. Any other text is a request without an id."""
    text = request_form.request_text(payload)
    if not text.lstrip().startswith("{"):
        return None, None
    envelope = request_form.json_object(text)
    return request_form.request_id(envelope), envelope


def _airtime_s(info: RadioInfo) -> float:
    """The advert's time on air at the radio's settings: its name as it is now, never a position
    (an advert that would carry one is never sent). A name that did not decode only
    overestimates."""
    return time_on_air_s(self_advert_bytes(len(info.name.encode("utf-8"))), info.lora)
