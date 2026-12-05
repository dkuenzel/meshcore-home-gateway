"""Contact management (ADR 0017): requests to add a contact to the radio's table or remove one,
and to exclude a companion from telemetry or include it again (ADR 0018).

A request is checked at once (size, encoding, envelope, retained, target, switch, own key,
protected, queue) and refused with a reason, or queued. One worker takes the queued requests one
at a time: it needs the radio, a token of the radio-work budget and a fresh table, applies the
rules of ADR 0017 on that table (no look-alike of a contact or a protected key, no overwrite, no
full table), writes once, never again, and reads the table back.

A telemetry request needs no radio: it is checked (size, encoding, envelope, retained, rate,
key, type, the limit of stored keys) and taken at once, without the worker, the radio-work budget
or `[contacts] manage`. Exclusion only narrows what the gateway does, so `off` is taken for any
key, also one that is not on the radio yet.

Every request ends in one `contact` event: `refused` (nothing was written), `failed` (the radio
refused the write, the read-back disagrees, or the connection ended after the write went out),
or the table read that shows the change (`added`, `removed`), which carries the request's id; a
telemetry request in `excluded`, `included`, `refused` or `failed`.

An add whose result arrives while a window of Enrolling is open (ADR 0038) is the household's
act: Enrolling lists the device, and one of a type the gateway asks whose key the household did
not exclude is included, as a telemetry request `on` would, within the same limit of stored
keys. A second event follows the add's own: `included`, `refused` with `too_many`, or `failed`
with `state_unwritable`, with the request `enrolling` and the add's id. A contact the radio's
table gained by itself passes no request and is neither.

The worker also clears the position a companion's record keeps from an older advert, once the
gateway checked that its newest advert carries none (ADR 0035): the observer marks such contacts
after each table read, beside the queue, never in it, and the worker takes one only while no
request waits, the profile writes to the radio, and the clear leaves half of the radio-work
budget's burst to the requests. One attempt per contact and advert in a session, 10 s after it
was marked, a second one 10 s after a push withdrew it, and one clear per contact in 10 minutes.
"""

from __future__ import annotations

import asyncio
import logging
import math
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from meshcore_home_gateway.config import Config
from meshcore_home_gateway.core import profile as policy
from meshcore_home_gateway.core.budget import RateLimit
from meshcore_home_gateway.core.contacts import (
    add_refusal,
    is_key,
    key_from_label,
    remove_refusal,
)
from meshcore_home_gateway.core.mesh import Node
from meshcore_home_gateway.core.text import contact_name
from meshcore_home_gateway.core.untrusted import canonical_name
from meshcore_home_gateway.health import FAILURES
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.ports import (
    Barrier,
    CommandFailedError,
    ContactRequest,
    NotSentError,
    RadioError,
    RadioEvent,
    RadioInfo,
    RadioPort,
)
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.protocol.links import LinkContact, LinkError, parse_contact_text
from meshcore_home_gateway.request_form import (
    RefusedError,
    json_object,
    request_id,
    request_text,
)
from meshcore_home_gateway.views import contact_event

log = logging.getLogger(__name__)
log.addFilter(FAILURES)  # caught bugs counted, their tracebacks thinned out

MAX_WAITING = 8  # queued requests; then `busy`
# radio work: a request that reaches the radio reads the table and perhaps writes once; the
# radio rewrites its contacts file for each change
WORK_PER_S, WORK_BURST = 1 / 60, 10.0
REFUSED_EVENTS_PER_S, REFUSED_EVENTS_BURST = 20.0, 100.0
REFUSED_REPORT_INTERVAL_S = 60.0
# telemetry requests: each may write the exclusions file, on the event loop
TELEMETRY_PER_S, TELEMETRY_BURST = 1.0, 30.0
_RESULT = {"add": "added", "remove": "removed"}  # a request's kind -> its event in the table
_EXCLUDED = {"off": True, "on": False}  # a telemetry request's text -> whether it excludes
# the clear of old advert positions (ADR 0035)
CLEAR_RETRY_S = 10.0  # a clear a push withdrew is tried once more after this
CLEAR_EVERY_S = 600.0  # one clear per contact in this time
CLEAR_TICK_S = 5.0  # how often the worker looks at its marks while it waits
CLEAR_LEAVES = WORK_BURST / 2  # the radio-work tokens a clear leaves to the requests


def firmware_decides(config: Config) -> bool:
    """Whether the radio's firmware decides if contact requests are taken: they are taken at
    all, and only on firmware the gateway is tested with, unless the profile says `always`
    (`ContactManager.takes_requests`)."""
    return config.contacts.manage and config.radio.profile.manage != "always"


@dataclass(slots=True)
class _Seen:
    """What the checks of a request have found so far, for its refusal."""

    request_id: str
    key: str | None = None
    claim: LinkContact | None = None
    forget: bool = False  # a remove that forgets the contact (ADR 0037)


@dataclass(frozen=True, slots=True)
class Job:
    kind: str  # "add" or "remove"
    key: str
    request_id: str
    source: str  # add: "key", "link", "card", "heard" (a label); remove: "topic"
    name: str | None = None  # add: claimed (link, card)
    node_type: int | None = 1  # add: claimed; remove: None until the table names it
    heard: Node | None = None  # add: the record of the node's signed advert, if it was heard
    forget: bool = False  # remove: forget the contact too (ADR 0037)


class ContactManager:
    def __init__(
        self,
        config: Config,
        observer: Observer,
        events: asyncio.Queue[RadioEvent],
        session: Callable[[], RadioPort | None],
        *,
        protected: frozenset[str],
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """`events`: the bridge's queue, whose order the results keep; `session`: the live one."""
        self._config = config
        self._observer = observer
        self._events = events
        self._session = session
        self._protected = protected
        self._mono = monotonic
        self._jobs: asyncio.Queue[Job] = asyncio.Queue(maxsize=MAX_WAITING)
        self._work = RateLimit(WORK_PER_S, WORK_BURST, now=monotonic())
        self._refusals = RateLimit(REFUSED_EVENTS_PER_S, REFUSED_EVENTS_BURST, now=monotonic())
        self._telemetry_rate = RateLimit(TELEMETRY_PER_S, TELEMETRY_BURST, now=monotonic())
        self._unpublished = 0
        self._next_report = monotonic()
        self._writing = False  # the worker's request has reached its write
        # the clear of old advert positions: the contacts to clear, with their record's advert
        # time; per contact the session, advert and number of its attempts, when a withdrawn one
        # is tried again, and when it was last cleared (monotonic)
        self._marks: dict[str, int] = {}
        self._tried: dict[str, tuple[int, int, int]] = {}
        self._retry_at: dict[str, float] = {}
        self._cleared_at: dict[str, float] = {}
        self._wake = asyncio.Event()
        # Enrolling (ADR 0038), told of each contact added on a request: True while its window
        # is open, which makes the device one added during it
        self.enrolling_add: Callable[[str], bool] | None = None

    @property
    def manage(self) -> bool:
        return self._config.contacts.manage

    def takes_requests(self, info: RadioInfo | None) -> bool:
        """Whether requests can be written on this radio: the switch, and firmware the gateway
        is tested with (as the managed profile: ADR 0020's firmware gate) unless the profile
        says `always`. Without a radio, the switch alone."""
        return self.manage and (info is None or self._firmware_allowed(info))

    def refusal(self, info: RadioInfo | None) -> str | None:
        """Why an add or remove request would be refused now, None while they are taken: the
        switch, no radio (`info` None), or firmware the gateway is not tested with (OPS-007)."""
        if not self.manage:
            return "management_off"
        if info is None:
            return "no_radio"
        return None if self._firmware_allowed(info) else "untested_firmware"

    def _firmware_allowed(self, info: RadioInfo) -> bool:
        tested = info.device.firmware_code in policy.TESTED_FIRMWARE
        return tested or self._config.radio.profile.manage == "always"

    def profile_writes(self, info: RadioInfo) -> bool:
        """Whether the managed profile writes to this radio (ADR 0020): never while it only
        observes, else under the firmware gate. The clear of an old advert position (ADR 0035)
        and the advert after a new name (ADR 0038) follow it."""
        return self._config.radio.profile.manage != "observe" and self._firmware_allowed(info)

    # --- accept ---------------------------------------------------------------------------------

    def accept(self, request: ContactRequest) -> None:
        """Check a request at once: refused, or queued for the worker; a telemetry request is
        taken at once."""
        if request.kind == "telemetry":
            self._telemetry(request)
            return
        seen = _Seen(secrets.token_hex(4))
        try:
            job = self._checked(request, seen)
            self._jobs.put_nowait(job)
        except RefusedError as exc:
            level = request.key if request.kind == "remove" and seen.key is None else None
            self._refuse(
                request.kind, seen.key, seen.request_id, exc.reason, seen.claim, level=level
            )
        except asyncio.QueueFull:
            self._refuse(request.kind, seen.key, seen.request_id, "busy", seen.claim)

    def _checked(self, request: ContactRequest, seen: _Seen) -> Job:
        """The checks in their documented order; the first that fails names the reason."""
        text = self._envelope(request, seen)
        target = None  # why the target is refused, once retained requests are
        if request.kind == "remove":  # the level is any text: logged with %r, never echoed
            seen.key = request.key if request.key is not None and is_key(request.key) else None
            target = None if seen.key else "unknown_contact"
        elif request.node_label:  # Home Assistant's select: a heard node (or a contact)
            seen.claim = self._labelled(text)
            seen.key = seen.claim.public_key if seen.claim else None
            target = None if seen.claim else "unknown_node"
        else:
            try:
                seen.claim = parse_contact_text(text)
                seen.key = seen.claim.public_key
            except LinkError as exc:
                target = exc.reason
        if request.retained:
            raise RefusedError("retained")
        if target is not None or seen.key is None:
            raise RefusedError(target or "unknown_contact")
        return self._job(request.kind, seen.key, seen.request_id, seen.claim, forget=seen.forget)

    def _envelope(self, request: ContactRequest, seen: _Seen) -> str:
        """The request's text (add); its id goes to `seen` as soon as it is valid."""
        text = request_text(request.payload)
        if text.lstrip().startswith("{"):
            text = self._json_envelope(text, request.kind, seen)
        try:  # a JSON \ud800 escape is valid UTF-8 on the wire, but no text
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise RefusedError("invalid_utf8") from None
        return text

    def _json_envelope(self, text: str, kind: str, seen: _Seen) -> str:
        envelope = json_object(text)
        seen.request_id = request_id(envelope) or seen.request_id
        contact = envelope.get("contact")
        if kind == "add" and not isinstance(contact, str):
            raise RefusedError("invalid_request")  # an empty text is judged as a text
        if kind == "remove":
            forget = envelope.get("forget", False)
            if not isinstance(forget, bool):
                raise RefusedError("invalid_request")
            seen.forget = forget
        return contact if isinstance(contact, str) else ""

    def _labelled(self, label: str) -> LinkContact | None:
        """The node a label names, among the heard nodes and the contacts, as known now."""
        mesh = self._observer.mesh
        key = key_from_label(label, {*mesh.nodes, *mesh.contacts})
        tracked = (mesh.nodes.get(key) or mesh.contacts.get(key)) if key else None
        if key is None or tracked is None:
            return None
        name = contact_name(tracked.node.name) or None  # as a link's: as an add writes it
        return LinkContact(key, name, tracked.node.node_type, "heard")

    def _job(
        self,
        kind: str,
        key: str,
        request_id: str,
        claim: LinkContact | None,
        *,
        forget: bool = False,
    ) -> Job:
        if not self.manage:
            raise RefusedError("management_off")
        session = self._session()
        info = session.info if session is not None else None
        if kind == "add" and info is not None and key == info.public_key:
            raise RefusedError("own_key")
        if kind == "remove":
            if key in self._protected:
                raise RefusedError("protected")
            return Job("remove", key, request_id, "topic", node_type=None, forget=forget)
        assert claim is not None  # noqa: S101 - parsed above
        heard = self._observer.mesh.nodes.get(key)
        return Job(
            "add",
            key,
            request_id,
            claim.source,
            claim.name,
            claim.node_type,
            heard.node if heard is not None else None,
        )

    # --- telemetry (ADR 0018) --------------------------------------------------------------------

    def _telemetry(self, request: ContactRequest) -> None:
        """Exclude a companion from telemetry or include it again. Nothing here awaits, so the
        exclusion, its documents and its event cannot interleave with the poller."""
        seen = _Seen(secrets.token_hex(4))
        try:
            excluding, forget = self._telemetry_checked(request, seen)
        except RefusedError as exc:
            level = request.key if seen.key is None else None
            self._refuse("telemetry", seen.key, seen.request_id, exc.reason, None, level=level)
            return
        key = seen.key
        assert key is not None  # noqa: S101 - checked above
        kind, reason = self._exclude(key, forget) if excluding else self._include(key)
        log.info(
            "contact request %s telemetry %s %s: %s%s",
            seen.request_id,
            "off" if excluding else "on",
            key[:12],
            kind,
            f" ({reason})" if reason else "",
        )
        tracked = self._observer.mesh.contacts.get(key)
        self._observer.contact_result(
            contact_event(
                kind,
                key,
                tracked.node if tracked is not None else None,
                request="telemetry",
                request_id=seen.request_id,
                reason=reason,
            )
        )

    def _telemetry_checked(self, request: ContactRequest, seen: _Seen) -> tuple[bool, bool]:
        """The checks in their documented order: whether the request excludes, and whether it
        forgets the contact's history too."""
        excluding, forget = _telemetry_envelope(request.payload, seen)
        seen.key = request.key if request.key is not None and is_key(request.key) else None
        if request.retained:
            raise RefusedError("retained")
        if not self._telemetry_rate.allow(self._mono()):  # also one refused below counts
            raise RefusedError("rate_limited")
        exclusions, key = self._observer.exclusions, seen.key
        excluded = exclusions.keys  # not those only not included (`ask = household`)
        tracked = self._observer.mesh.contacts.get(key) if key is not None else None
        if key is None or (tracked is None and not excluding and key not in excluded):
            raise RefusedError("unknown_contact")
        if tracked is not None and tracked.node.node_type not in self._observer.telemetry_types:
            raise RefusedError("not_a_companion")  # only companions are asked, or sensors too
        if self._no_room(key, excluding=excluding):
            raise RefusedError("too_many")
        return excluding, forget

    def _no_room(self, key: str, *, excluding: bool) -> bool:
        """Whether the set that keeping `key` would grow is full (`too_many`): the exclusions
        for `off`; with `ask = "household"`, the inclusions for `on` and for a device added
        during a window of Enrolling. A key already in it takes no room."""
        exclusions = self._observer.exclusions
        kept = (
            exclusions.keys if excluding else exclusions.included if exclusions.household else None
        )
        return kept is not None and key not in kept and len(kept) >= exclusions.LIMIT

    def _exclude(self, key: str, forget: bool) -> tuple[str, str | None]:
        """In effect also when it cannot be stored: written again at every status tick. A failed
        forget is reported before that: an unsaved set heals itself, and the log says when."""
        stored = self._observer.exclusions.exclude(key)
        forgotten = self._excluded(key, True, forget)
        if forgotten is False:
            return "excluded", "not_forgotten"
        return "excluded", None if stored else "not_saved"

    def _include(self, key: str) -> tuple[str, str | None]:
        """Only once stored; the poller is told only of a change (it asks an included contact
        at once)."""
        exclusions = self._observer.exclusions
        was = key in exclusions
        if not exclusions.include(key):
            return "failed", "state_unwritable"
        if was:
            self._excluded(key, False, False)
        return "included", None

    def _excluded(self, key: str, excluded: bool, forget: bool) -> bool | None:
        """The observer forgets the values, tells the poller and publishes: a bug there must not
        lose the result."""
        try:
            return self._observer.telemetry_excluded(key, excluded, forget=forget)
        except Exception:
            log.exception("contact request telemetry %s: observer failed", key[:12])
            return False if forget else None

    # --- the worker -----------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            job = await self._next_job()
            if job is None:
                try:
                    await self._clear_one()
                except asyncio.CancelledError:
                    raise
                except Exception:  # a bug: the worker goes on with the requests
                    log.exception("clear of an old advert position failed")
                continue
            self._writing = False
            try:
                await self._handle(job)
            except RefusedError as exc:
                self._refuse(job.kind, job.key, job.request_id, exc.reason, job)
            except asyncio.CancelledError:
                raise
            except Exception:  # a bug: the request still ends, the worker goes on
                log.exception("contact request %s failed", job.request_id)
                try:
                    if self._writing:
                        await self._done(job, "failed", "internal_error")
                    else:
                        self._observer.contact_result(self._event("failed", job, "internal_error"))
                except Exception:  # not even the result: the service must stay up
                    log.exception("contact request %s: no result published", job.request_id)

    # --- the clear of old advert positions (ADR 0035) --------------------------------------------

    def old_positions(self, marks: Mapping[str, int]) -> None:
        """The companions whose record keeps a position their newest checked advert lacks, with
        the record's advert time, as the last table read shows them (the observer). A contact
        newly marked waits CLEAR_RETRY_S: the push of its advert came moments ago."""
        now = self._mono()
        for key, advert in marks.items():
            if self._marks.get(key) != advert:
                self._retry_at[key] = now + CLEAR_RETRY_S
        self._marks = dict(marks)
        for kept in (self._retry_at, self._tried):
            for key in [k for k in kept if k not in marks]:
                del kept[key]
        for key in [k for k, at in self._cleared_at.items() if now - at >= CLEAR_EVERY_S]:
            del self._cleared_at[key]
        if marks:
            self._wake.set()

    def forgotten(self, key: str) -> None:
        """Observer listener: the contact is forgotten (ADR 0037); so is the clear of its old
        advert position."""
        self._marks.pop(key, None)
        self._tried.pop(key, None)
        self._retry_at.pop(key, None)
        self._cleared_at.pop(key, None)

    async def _next_job(self) -> Job | None:
        """The next request; None once none waits and a clear is due. Requests come first, and a
        clear never takes a place in their queue."""
        while True:
            if not self._jobs.empty():
                return self._jobs.get_nowait()
            if self._due(self._session()) is not None:
                return None
            self._wake.clear()
            job = asyncio.ensure_future(self._jobs.get())
            wake = asyncio.ensure_future(self._wake.wait())
            try:
                await asyncio.wait(
                    {job, wake},
                    timeout=CLEAR_TICK_S if self._marks else None,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                wake.cancel()
                if not job.done():
                    job.cancel()  # a request it took stays in the queue
            if job.done() and not job.cancelled():
                return job.result()

    def _due(self, session: RadioPort | None) -> str | None:
        """The first marked contact to clear now: the radio is there and the profile writes to
        it, the clear leaves CLEAR_LEAVES tokens to the requests, the contact was not cleared in
        CLEAR_EVERY_S, and in this session its advert was not tried yet, or a push withdrew the
        first attempt and CLEAR_RETRY_S have passed."""
        if not self._marks or session is None or session.closed or session.info is None:
            return None
        now = self._mono()
        if not self.profile_writes(session.info) or not self._work.at_least(now, CLEAR_LEAVES + 1):
            return None
        for key, advert in self._marks.items():
            waits = now < self._retry_at.get(key, now)
            if waits or now - self._cleared_at.get(key, -math.inf) < CLEAR_EVERY_S:
                continue
            serial, tried, attempts = self._tried.get(key, (-1, -1, 0))
            if (serial, tried) != (session.serial, advert) or (
                attempts == 1 and key in self._retry_at
            ):
                return key
        return None

    async def _clear_one(self) -> None:
        """Clear the old advert position of the first contact due, then read the table: the
        documents show the record without it, and one `position_cleared` follows them."""
        session = self._session()
        key = self._due(session)
        if key is None or session is None or not self._work.allow(self._mono()):
            return
        advert = self._marks[key]
        serial, tried, attempts = self._tried.get(key, (-1, -1, 0))
        first = (serial, tried) != (session.serial, advert)
        self._tried[key] = (session.serial, advert, 1 if first else attempts + 1)
        self._retry_at.pop(key, None)
        try:
            result = await session.clear_position(bytes.fromhex(key), advert)
        except CommandFailedError as exc:
            log.info(
                "contact %s: its old advert position was not cleared (%s)", key[:12], exc.reason
            )
            return
        except RadioError:  # the session ended: the next one's first table read marks it again
            return
        if result.outcome == "withdrawn":
            if first:
                self._retry_at[key] = self._mono() + CLEAR_RETRY_S
            log.debug("contact %s: the clear waits for the radio's push to settle", key[:12])
            return
        if result.outcome != "cleared":  # gone, or a newer advert: its own check decides
            log.debug("contact %s: no old advert position to clear (%s)", key[:12], result.outcome)
            return
        self._cleared_at[key] = self._mono()
        if "advert" in result.pushed:
            self._observer.advert_unchecked(key)
        try:
            await session.refresh_contacts(newer_than=session.commands_sent)
        except RadioError:
            return
        await self._settled()  # after the documents of that read
        record = session.contact_records.get(key)
        if record is not None and record.position is None:
            self._observer.position_cleared(key)

    async def _handle(self, job: Job) -> None:
        session = self._session()
        if session is None or session.closed or session.info is None:
            raise RefusedError("no_radio")
        info = session.info
        writes = self._firmware_allowed(info)
        # a remove with forget may find a former contact, which writes nothing (ADR 0037)
        if not writes and not job.forget:
            raise RefusedError("untested_firmware")
        if not self._work.allow(self._mono()):
            raise RefusedError("rate_limited")
        await self._fresh_table(session)
        if job.kind == "add":
            await self._add(session, info.public_key, info.device.max_contacts, job)
        else:
            await self._remove(session, job, writes=writes)

    async def _settled(self) -> None:
        """Return once the events before now are handled: the observer's documents and events
        show the table reads before."""
        barrier = Barrier()
        await self._events.put(barrier)
        await barrier.done.wait()

    async def _fresh_table(self, session: RadioPort) -> None:
        """The rules apply to the table as the radio has it now: read again if it changed since
        the last read began (a read in progress that began later is waited for, not repeated)."""
        try:
            await session.refresh_contacts(newer_than=session.contacts_changed_at)
        except CommandFailedError as exc:
            raise RefusedError(exc.reason) from None
        except RadioError:
            raise RefusedError("no_radio") from None

    async def _add(self, session: RadioPort, own_key: str, limit: int, job: Job) -> None:
        heard = job.heard or _node(self._observer.mesh.nodes.get(job.key))
        if heard is not None:  # its own signed advert: name, type and time are the node's
            name, node_type, advert = contact_name(heard.name), heard.node_type, heard.last_advert
        else:  # a claim, parsed as an add writes it (protocol.links); the node's first advert
            # replaces its name and type (ADR 0017)
            name, node_type, advert = job.name or "", job.node_type or 1, 0
        reason = add_refusal(
            job.key,
            node_type,
            table=session.contact_records,
            protected=self._protected,
            own_key=own_key,
            max_contacts=limit,
        )
        if reason is not None:
            raise RefusedError(reason)
        request = codec.new_contact(  # the key's first 12 digits stand in for no name
            bytes.fromhex(job.key), name or job.key[:12], 0, node_type=node_type, last_advert=advert
        )
        claimed = Job(
            job.kind, job.key, job.request_id, job.source, name or None, node_type, job.heard
        )  # a result names no name as null, not by the digits that stand in for it
        await self._write(session, claimed, session.write_contact(request))

    async def _remove(self, session: RadioPort, job: Job, *, writes: bool) -> None:
        """A key the table lacks is refused; with `forget` it is a former contact, which is
        only forgotten (ADR 0037), on any firmware: nothing is written. That waits until the
        observer handled the table read that found the contact gone, which would otherwise
        make it a heard node again after the forget. `writes`: the firmware gate allows the
        removal."""
        if job.forget and job.key not in session.contact_records:
            await self._settled()
            gone = job.key not in session.contact_records
            if gone and job.key not in self._observer.mesh.contacts:
                log.info(
                    "contact request %s remove %s: a former contact", job.request_id, job.key[:12]
                )
                self._observer.forget_former(job.key, job.request_id)
                return
        if not writes:
            raise RefusedError("untested_firmware")
        record = session.contact_records.get(job.key)
        reason = remove_refusal(job.key, table=session.contact_records)
        if reason is not None or record is None:
            raise RefusedError(reason or "unknown_contact")
        name = canonical_name(record.name) if self._config.messages.clean_received else record.name
        named = replace(job, name=name, node_type=record.node_type)
        await self._write(session, named, session.remove_contact(record.public_key))

    async def _write(self, session: RadioPort, job: Job, write: Awaitable[None]) -> None:
        """Write once, read the table back; the result after the events before it."""
        expected = _RESULT[job.kind]
        self._writing = True  # from here on, the result follows the events before it
        self._observer.expect(expected, job.key, job.kind, job.request_id, forget=job.forget)
        try:
            await write
        except NotSentError:
            await self._done(job, "refused", "no_radio")
            return
        except CommandFailedError as exc:
            await self._done(job, "failed", exc.reason)
            return
        except RadioError:
            await self._done(job, "failed", "outcome_unknown")
            return
        try:
            await session.refresh_contacts(newer_than=session.commands_sent)
        except RadioError:  # also the radio refusing the read: the write's outcome is unknown
            await self._done(job, "failed", "outcome_unknown")
            return
        present = job.key in session.contact_records
        if present == (job.kind == "add"):
            await self._done(job, expected, None)  # reported by the read, normally
            return
        log.warning(
            "contact request %s %s %s: the radio answered OK, but its table does not "
            "show the change",
            job.request_id,
            job.kind,
            job.key[:12],
        )
        await self._done(job, "failed", "not_confirmed")

    async def _done(self, job: Job, kind: str, reason: str | None) -> None:
        """The result of a request whose write was tried: after the table read it caused."""
        await self._settled()
        if reason is not None:
            log.info(
                "contact request %s %s %s: %s (%s)",
                job.request_id,
                job.kind,
                job.key[:12],
                kind,
                reason,
            )
        self._observer.request_done(_RESULT[job.kind], job.key, self._event(kind, job, reason))
        if kind == "added":
            self._enrolled(job)

    def _enrolled(self, job: Job) -> None:
        """An add during a window of Enrolling (ADR 0038): the device is included, after the
        add's own result, if the gateway asks its type and the household did not exclude its
        key: the excluded mark wins. Within the limit of stored keys, as a telemetry request
        `on`: beyond it, `refused` with `too_many`. A bug in Enrolling loses nothing but the
        inclusion."""
        try:
            during = self.enrolling_add is not None and self.enrolling_add(job.key)
        except Exception:
            log.exception("contact request %s: Enrolling failed", job.request_id)
            return
        tracked = self._observer.mesh.contacts.get(job.key)  # the table as read
        if not during or tracked is None:
            return
        if tracked.node.node_type not in self._observer.telemetry_types:
            return  # listed; never asked
        if job.key in self._observer.exclusions.keys:
            log.info("contact %s added during Enrolling: it stays excluded", job.key[:12])
            return
        kind: str
        reason: str | None
        if self._no_room(job.key, excluding=False):
            kind, reason = "refused", "too_many"
        else:
            kind, reason = self._include(job.key)
        log.info(
            "contact request %s add %s during Enrolling: %s%s",
            job.request_id,
            job.key[:12],
            kind,
            f" ({reason})" if reason else "",
        )
        self._observer.contact_result(
            contact_event(
                kind,
                job.key,
                tracked.node,
                request="enrolling",
                request_id=job.request_id,
                reason=reason,
            )
        )

    # --- results --------------------------------------------------------------------------------

    def _refuse(
        self,
        kind: str,
        key: str | None,
        request_id: str,
        reason: str,
        claim: LinkContact | Job | None,
        *,
        level: str | None = None,
    ) -> None:
        """A refusal (nothing written), at a bounded rate: a flood of requests must not flood
        the bus. `level`: the topic level of a remove request that names no key."""
        named = key[:12] if key else repr(level[:80]) if level is not None else None
        log.info("contact request %s %s %s refused: %s", request_id, kind, named, reason)
        if not self._refusals.allow(self._mono()):
            self._unpublished += 1
            self.report_unpublished()
            return
        name = claim.name if claim is not None else None
        node_type = claim.node_type if claim is not None else None
        mesh = self._observer.mesh
        tracked = (
            mesh.contacts.get(key) or (mesh.nodes.get(key) if kind == "add" else None)
            if key
            else None
        )  # as known now: a node's own record over a claim
        node = tracked.node if tracked is not None else None
        self._observer.contact_result(
            contact_event(
                "refused",
                key,
                node,
                name=name,
                node_type=node_type,
                request=kind,
                request_id=request_id,
                reason=reason,
            )
        )

    def _event(self, kind: str, job: Job, reason: str | None) -> dict[str, Any]:
        return contact_event(
            kind,
            job.key,
            name=job.name,
            node_type=job.node_type,
            request=job.kind,
            request_id=job.request_id,
            reason=reason,
        )

    def report_unpublished(self) -> None:
        now = self._mono()
        if self._unpublished and now >= self._next_report:
            log.warning(
                "contact events of refused requests not published (limit %g per second, bursts "
                "of %g): %d",
                REFUSED_EVENTS_PER_S,
                REFUSED_EVENTS_BURST,
                self._unpublished,
            )
            self._unpublished = 0
            self._next_report = now + REFUSED_REPORT_INTERVAL_S


def _node(tracked: Any) -> Node | None:
    return tracked.node if tracked is not None else None


def _telemetry_envelope(payload: bytes, seen: _Seen) -> tuple[bool, bool]:
    """`on` or `off` (spaces around stripped), or JSON with `telemetry`, `id` and `forget`:
    whether it excludes, and whether it forgets the history too (only with `off`). Its id goes to
    `seen` as soon as it is valid."""
    value: object = request_text(payload)
    forget: object = False
    if isinstance(value, str) and value.lstrip().startswith("{"):
        envelope = json_object(value)
        seen.request_id = request_id(envelope) or seen.request_id
        value, forget = envelope.get("telemetry"), envelope.get("forget", False)
    if not isinstance(value, str) or not isinstance(forget, bool):
        raise RefusedError("invalid_request")
    state = value.strip()
    if state not in _EXCLUDED or (forget and state == "on"):
        raise RefusedError("invalid_request")
    return _EXCLUDED[state], forget
