"""One connection to a MeshCore companion radio (design §6.1, docs/protocol.md).

The firmware answers one command at a time, without request ids, and sends unsolicited push
frames (codes >= 0x80) in between. The session therefore

* sends one command at a time (`asyncio.Lock`) and hands the waiting command only the frames
  with the response codes it expects; anything else is logged and dropped;
* routes push frames: new messages trigger a sync, acknowledgements, received-packet logs,
  adverts, path updates and telemetry answers go to the event queue, adverts and path updates
  also mark the contact table for a refresh;
* numbers every frame it reads, so an answer pushed before or after a command's answer can be
  told apart (telemetry, ADR 0018), and so can the log directly before an advert's push;
* reports every contact table it reads and the radio's statistics (with the battery heartbeat)
  to the event queue, for the views of the radio and its contacts;
* reports every full key the radio names to `on_contact_key`, with whether the radio holds or
  held that contact: pushes (advert, path, overwrite; a new advert is from a node it did not add)
  before any later frame is handled, a table read record by record before the read returns. The
  bridge's memory of look-alikes is therefore never behind a verdict (ADR 0009);
* keeps the radio's clock on the host's: forward whenever it falls behind, back by a restart of
  the radio when it is ahead and `may_restart` allows it (docs/protocol.md, section 5);
* closes itself on a transport error or a command timeout; the bridge then reconnects.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import itertools
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any, TypeVar

from meshcore_home_gateway.core.clock import CLOCK_OFF_S
from meshcore_home_gateway.core.contacts import Contact, ContactBook
from meshcore_home_gateway.health import FAILURES
from meshcore_home_gateway.ports import (
    AckReceived,
    AdvertHeard,
    CommandFailedError,
    ContactsRead,
    MessageReceived,
    NotSentError,
    PacketLogged,
    PathChanged,
    PathReset,
    PositionCleared,
    RadioError,
    RadioEvent,
    RadioInfo,
    RadioProfileHook,
    RadioRestartedError,
    StatsRead,
    TelemetryReceived,
    TelemetrySent,
    Transport,
)
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.protocol.codes import PUSH_MIN, Push, Response, StatsType
from meshcore_home_gateway.protocol.framing import FrameDecoder, encode_frame
from meshcore_home_gateway.radio.transport import ClosedByRadioError

log = logging.getLogger(__name__)
log.addFilter(FAILURES)  # caught bugs counted, their tracebacks thinned out

APP_NAME = "meshcore-home-gateway"
COMMAND_TIMEOUT_S = 5.0  # the firmware documentation recommends about 5 s per command
STALL_TURNS = 3  # turns of the loop a timed-out wait gives an answer already read (CODE-001)
FLUSH_BYTES = 256  # completes any partial frame in the serial parser (docs/protocol.md)
FLUSH_SETTLE_S = 0.5
# the reading's resolution (whole seconds, read a moment apart): a radio clock further behind is
# set, an offset that moved further is kept; how far it may be off is core.clock's CLOCK_OFF_S
CLOCK_SET_THRESHOLD_S = 2
# The radio's clock moves only forward over the protocol (SET_DEVICE_TIME refuses an earlier time,
# docs/protocol.md section 5), so a wrong host clock written to it stays (SEC-002). At start the
# firmware sets it to its newest contact time plus a second, also back (BaseChatMesh.cpp:60-70):
# a restart sets a clock ahead back. Up to an hour: nodes and repeaters ignore the radio's adverts
# and logins until real time passes the times it sent before (BaseChatMesh.cpp:133).
CLOCK_RESTART_MAX_S = 3600
# The step forward that follows a restart is judged for a connect this much later: the radio is
# back within seconds, a connect that fails waits longer.
RESTART_RECONNECT_S = 3600
# On nRF52 without a clock chip MeshCore's clock jumps this far ahead every 48.5 days of uptime
# (ArduinoHelpers.h:15-19, MeshCore #3565); whole jumps are set back at any size.
CLOCK_JUMP_S = 100_663.296
CLOCK_JUMP_TOLERANCE_S = 600  # the offset before the jump, and the drift since
CLOCK_JUMPS_MAX = 8
# No release of the gateway is older than this: a clock before it was never set. A radio without
# a clock chip starts at 2024-05-15, or at the newest time it wrote to a contact
# (ArduinoHelpers.h:11, BaseChatMesh.cpp:60-70). Raised at every release (docs/development.md).
RELEASED_AFTER = 1_796_083_200  # 2026-12-01T00:00:00Z, the release of 2.2.1
HOST_CLOCK_PLAUSIBLE_S = 10 * 365 * 86_400  # a host clock beyond the release by more is wrong
DAY_S = 86_400
SYNC_INTERVAL_S = 300.0  # safety net in case a MSG_WAITING push was lost
HEARTBEAT_INTERVAL_S = 60.0
CONTACTS_REFRESH_DELAY_S = 2.0
# malformed pushes: a warning at most this often, with the count; a run of this many ends the
# session, which the reconnect resynchronises (the radio is out of step, or no radio) (SEC-014)
MALFORMED_REPORT_S = 60.0
MALFORMED_RUN = 20
# the gateway's clear of an old advert position writes nothing this soon after a push for the
# contact (ADR 0035)
PUSH_QUIET_S = 10.0

ResponseCodes = frozenset[int]
_SIMPLE = frozenset({Response.OK, Response.ERR, Response.DISABLED})
T = TypeVar("T")
S = TypeVar("S", codec.CoreStats, codec.RadioStats, codec.PacketStats)


@dataclass
class _Pending:
    expected: ResponseCodes
    frames: asyncio.Queue[bytes] = field(default_factory=asyncio.Queue)
    seq: int = -1  # the number of the first frame queued


class _WithdrawnError(Exception):
    """A command's `unless` held once it had the lock: nothing was written."""


class CompanionSession:
    def __init__(
        self,
        transport: Transport,
        events: asyncio.Queue[RadioEvent],
        *,
        wall_clock: Callable[[], float] = time.time,
        command_timeout_s: float = COMMAND_TIMEOUT_S,
        flush_settle_s: float = FLUSH_SETTLE_S,
        set_clock: bool = True,
        set_clock_max_days: int = 30,
    ) -> None:
        self._transport = transport
        self._events = events
        self._wall = wall_clock
        self._timeout = command_timeout_s
        self._flush_settle = flush_settle_s
        self._set_clock = set_clock
        self.set_clock_max_days = set_clock_max_days  # 0: no limit
        self.clock_offset_s: int | None = None  # the radio's clock minus the host's, last read
        self.may_restart: Callable[[], bool] | None = None  # None: never restarted for the clock
        self._clock_refusal_said = False  # a refused forward step is logged once until one is made
        self._decoder = FrameDecoder()
        self._lock = asyncio.Lock()
        self._pending: _Pending | None = None
        self._discarding = False
        self._closed = asyncio.Event()
        self._failure: BaseException | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._sync_wanted = asyncio.Event()
        self._contacts_dirty = asyncio.Event()
        self.info: RadioInfo | None = None
        # an ESP32 radio said that it restarted into its download mode (_boot_line)
        self.download_mode = False
        self.autoadd: codec.AutoAddConfig | None = None
        self.on_contact_key: Callable[[str, bool], None] | None = None  # key, held as contact
        self.profile: RadioProfileHook | None = None  # the managed radio profile (ADR 0020)
        self.contacts_read_at = -1  # command count of the read behind contact_records
        self.contacts_read_started_at = -1  # command count of the newest read, also one running
        self._contacts_changed_at = -1  # command count at the last contact push
        self._commands_sent = 0
        self._frames_read = 0
        self._malformed_run = 0  # malformed pushes since the last good frame
        self._malformed_unreported = 0
        self._malformed_reported_at: float | None = None  # the event loop's clock
        # per contact, its last push of each kind (`advert`, `path`, `deleted`): the frame's
        # number and the event loop's clock (the clear of an old advert position, ADR 0035)
        self._key_pushes: dict[str, dict[str, tuple[int, float]]] = {}
        self.serial = next(_SERIALS)  # tells this session's frame numbers from another's
        self.contact_records: dict[str, codec.ContactRecord] = {}
        self.channels: dict[int, str] = {}
        self.battery: codec.Battery | None = None
        self.tuning: codec.TuningParams | None = None  # None: not known to the firmware
        self.stats: StatsRead | None = None
        self._stats_supported = True
        self.closed_by_radio = False  # the radio ended the TCP connection (core.link)

    # --- life cycle -----------------------------------------------------------------------------

    async def start(self, *, fetch_messages: bool = True) -> RadioInfo:
        """Open the transport, resynchronise, identify the radio and fetch its tables.

        `fetch_messages=False` leaves waiting messages in the radio (a probe while the service is
        stopped must not take them away from it).
        """

        await self._transport.open()
        self._tasks.append(asyncio.create_task(self._read_loop(), name="radio-reader"))
        await self._flush()
        self_info = await self._expect(
            codec.app_start(APP_NAME), Response.SELF_INFO, codec.SelfInfo, "app start"
        )
        device = await self._expect(
            codec.device_query(), Response.DEVICE_INFO, codec.DeviceInfo, "device query"
        )
        self.info = RadioInfo(self_info, device)
        # %r: the name, version and model come from the radio, which anyone that may set its name
        # (another app, a client of its TCP link) fills with any bytes (ADR 0034)
        log.info(
            "radio %s: %r, firmware %r (code %d), %r",
            self._transport.description,
            self_info.name,
            device.version,
            device.firmware_code,
            device.model,
        )
        self.autoadd = await self._optional(
            codec.get_autoadd_config(),
            Response.AUTOADD_CONFIG,
            codec.AutoAddConfig,
            "get auto-add settings",
        )
        self.tuning = await self._optional(
            codec.get_tuning_params(),
            Response.TUNING_PARAMS,
            codec.TuningParams,
            "get tuning parameters",
        )
        await self._apply_profile("before_contacts")  # the policy holds before a message is judged
        _warn_about_contact_adding(self.info.self_info, self.autoadd)
        await self._sync_clock()
        await self.refresh_contacts()
        if await self._apply_profile("after_contacts"):
            await self.refresh_contacts()
        await self.refresh_channels(device.max_channels)
        await self.read_status()
        if fetch_messages:
            await self.sync_messages(at_connect=True)
        # after the sync: a restart drops the messages the radio keeps
        await self._set_back_if_ahead(quiet=False, restart=fetch_messages)
        if fetch_messages:
            self._tasks.append(asyncio.create_task(self._maintenance(), name="radio-maintenance"))
        return self.info

    async def _apply_profile(self, step: str) -> bool:
        """A step of the profile; a bug in it is logged and must not keep the radio away."""
        if self.profile is None:
            return False
        try:
            return bool(await getattr(self.profile, step)(self))
        except RadioError:
            raise
        except Exception:
            log.exception("radio profile: %s failed", step)
            return False

    async def write_setting(self, what: str, request: bytes) -> None:
        """A setter of the profile; CommandFailedError when the radio refuses it."""
        await self._expect_ok(f"set {what}", request)

    async def write_contact(self, request: bytes) -> None:
        """ADD_UPDATE_CONTACT. The key counts as held before the radio gets it (ADR 0009); the
        table counts as changed afterwards, also when no answer came."""
        self._report_key(request[1 : 1 + codec.KEY_BYTES])
        try:
            await self._expect_ok("add or update contact", request)
        finally:
            self._contacts_changed()

    async def remove_contact(self, public_key: bytes) -> None:
        """REMOVE_CONTACT; the table counts as changed afterwards, also when no answer came."""
        try:
            await self._expect_ok("remove contact", codec.remove_contact(public_key))
        finally:
            self._contacts_changed()

    async def clear_position(self, public_key: bytes, last_advert: int) -> PositionCleared:
        """The gateway's clear of an old advert position (ADR 0035), in one hold of the command
        lock, so that no other command comes between. GET_CONTACT_BY_KEY reads the record as
        the radio has it now; its answer is frame s0. The record must hold a position and the
        advert time `last_advert`, which the gateway checked; ADD_UPDATE_CONTACT then writes it
        back with 0, 0, unless a push for the contact came after s0 or within PUSH_QUIET_S. The
        radio writes pushes and answers in the order it handles them (MyMesh.cpp:2415-2434), so a
        push between s0 and the write's OK is a change it made between the read and the write:
        the session undoes its own effect, REMOVE_CONTACT for a contact it deleted, RESET_PATH
        for a path it learnt; an advert it took is the caller's to treat as unchecked.
        CommandFailedError: the radio refused a command; RadioError: lost."""
        key, name = public_key.hex(), "clear position"
        if self.closed:
            raise self._not_sent()
        async with self._lock:
            read = codec.get_contact_by_key(public_key)
            async with self._command(read, {Response.CONTACT}, held=True) as pending:
                record = self._decode(await self._next(pending), name)
                s0 = pending.seq
            if isinstance(record, codec.Err) and record.name == "not_found":
                return PositionCleared("gone")
            if isinstance(record, codec.Err):
                raise CommandFailedError(name, record.name)
            if not isinstance(record, codec.ContactRecord) or record.public_key != public_key:
                error = RadioError(f"{name}: unexpected answer {type(record).__name__}")
                self._end(error)
                raise error
            if record.position is None or record.last_advert != last_advert:
                return PositionCleared("changed")
            if self._pushed_after(key, s0):
                return PositionCleared("withdrawn")
            try:
                write = codec.contact_without_position(record)
                async with self._command(write, _SIMPLE, held=True) as pending:
                    answer = self._decode(await self._next(pending), name)
                    s1 = pending.seq
            finally:
                self._contacts_changed()
            if isinstance(answer, codec.Err):
                raise CommandFailedError(name, answer.name)
            if isinstance(answer, codec.Disabled):
                raise CommandFailedError(name, "disabled")
            pushed = self._pushed_between(key, s0, s1)
            if "deleted" in pushed:  # the write added it again
                await self._expect_ok("remove contact", codec.remove_contact(public_key), held=True)
            elif "path" in pushed:  # the write put the older path back
                await self._reset_path(public_key, held=True)
            return PositionCleared("cleared", pushed)

    async def reread_settings(self) -> None:
        """Read the settings again after the profile wrote some (SELF_INFO comes with APP_START)."""
        info = self.info
        assert info is not None  # noqa: S101 - after the start
        self_info = await self._expect(
            codec.app_start(APP_NAME), Response.SELF_INFO, codec.SelfInfo, "app start"
        )
        self.info = RadioInfo(self_info, info.device)
        self.autoadd = await self._optional(
            codec.get_autoadd_config(),
            Response.AUTOADD_CONFIG,
            codec.AutoAddConfig,
            "get auto-add settings",
        )
        self.tuning = await self._optional(
            codec.get_tuning_params(),
            Response.TUNING_PARAMS,
            codec.TuningParams,
            "get tuning parameters",
        )

    async def wait_closed(self) -> None:
        """Return when the session ends; re-raise the error that ended it."""
        await self._closed.wait()
        if self._failure is not None:
            raise self._failure

    async def close(self) -> None:
        try:
            syncing = self._pending is not None and self._pending.expected >= _SYNC_CODES
            if syncing and not self.closed and asyncio.current_task() not in self._tasks:
                # the answer to the command in flight may hold a message the radio has already
                # taken out of its queue: let it arrive before closing
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self._timeout), self._lock:
                        self._end(None)
        finally:
            await self._close_now()

    async def _close_now(self) -> None:
        self._end(None)
        current = asyncio.current_task()
        others = [task for task in self._tasks if task is not current]
        for task in others:
            task.cancel()
        try:
            # gather, not `await task` in a suppress block: that would also swallow a
            # cancellation of the caller (a shutdown) and keep it running
            await asyncio.gather(*others, return_exceptions=True)
        finally:
            await self._transport.close()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def _end(self, failure: BaseException | None) -> None:
        if not self._closed.is_set():
            self._failure = failure
            self._closed.set()

    # --- commands -------------------------------------------------------------------------------

    @property
    def contacts(self) -> ContactBook:
        return ContactBook(Contact(key, rec.name) for key, rec in self.contact_records.items())

    @property
    def commands_sent(self) -> int:
        """Commands sent in this session: with `refresh_contacts(newer_than=...)`, a read that
        started after a given command."""
        return self._commands_sent

    @property
    def contacts_changed_at(self) -> int:
        """The command count at the last change of the table the radio reported (or a write)."""
        return self._contacts_changed_at

    @property
    def contacts_outdated(self) -> bool:
        """The radio has reported a contact change that the table as last read may not show: no
        read has started since (the maintenance task reads it again only after a delay)."""
        return self._contacts_changed_at >= self.contacts_read_at

    async def get_time(self) -> int:
        frame = await self._expect(
            codec.get_device_time(), Response.CURR_TIME, codec.CurrentTime, "get time"
        )
        return frame.timestamp

    async def set_time(self, timestamp: int) -> None:
        await self._expect_ok("set time", codec.set_device_time(timestamp))

    async def get_battery(self) -> codec.Battery:
        return await self._expect(
            codec.get_battery(), Response.BATT_AND_STORAGE, codec.Battery, "get battery"
        )

    async def read_status(self) -> StatsRead:
        """Battery, the radio's clock and statistics (the heartbeat); reported to the event queue
        as well.

        Firmware without `GET_STATS` answers `ERR`: the statistics are then not asked again in
        this session.
        """
        self.battery = battery = await self.get_battery()
        await self._forward_clock(await self._read_clock(), loud=False)
        core = radio = packets = None
        if self._stats_supported:
            core = await self._stats(StatsType.CORE, codec.CoreStats)
            if core is None:
                self._stats_supported = False
                log.info("radio: no statistics (firmware without GET_STATS)")
            else:
                radio = await self._stats(StatsType.RADIO, codec.RadioStats)
                packets = await self._stats(StatsType.PACKETS, codec.PacketStats)
        self.stats = stats = StatsRead(battery, core, radio, packets, self._wall())
        await self._events.put(stats)
        return stats

    async def _stats(self, kind: StatsType, answer: type[S]) -> S | None:
        return await self._optional(codec.get_stats(kind), Response.STATS, answer, "get statistics")

    async def send_text(self, prefix: bytes, text: str, timestamp: int, attempt: int) -> codec.Sent:
        request = codec.send_text(prefix, text, timestamp, attempt)
        return await self._expect(request, Response.SENT, codec.Sent, "send text")

    async def send_channel_text(self, index: int, text: str, timestamp: int) -> None:
        await self._expect_ok("send channel text", codec.send_channel_text(index, text, timestamp))

    async def reset_path(self, public_key: bytes) -> None:
        """RESET_PATH. The radio changes only the path length (MyMesh.cpp:1317-1327) and pushes
        nothing: the cached record is patched the same way, so nothing plans on the path it
        forgot, and a `PathReset` goes to the event queue."""
        await self._reset_path(public_key)

    async def _reset_path(self, public_key: bytes, *, held: bool = False) -> None:
        await self._expect_ok("reset path", codec.reset_path(public_key), held=held)
        key = public_key.hex()
        record = self.contact_records.get(key)
        if record is not None and record.path_known:
            raw = record.raw
            if len(raw) == codec.CONTACT_RECORD_BYTES:  # byte 34 is the path length
                raw = raw[:34] + bytes([codec.NO_PATH]) + raw[35:]
            patched = replace(record, out_path_len=codec.NO_PATH, out_path=b"", raw=raw)
            # a new mapping: a table already reported keeps the one it was read as
            self.contact_records = {**self.contact_records, key: patched}
        await self._events.put(PathReset(public_key))

    async def send_self_advert(self, *, unless: Callable[[], bool] | None = None) -> bool:
        """SEND_SELF_ADVERT, zero hop (ADR 0033). True on OK, which means the radio queued it;
        False when `unless()` held once the command had the lock (nothing written).
        CommandFailedError: the radio's ERR name (`table_full`: no packet buffer free,
        Mesh.cpp:407-410) or `disabled`; NotSentError: closed before the write; RadioError:
        lost after it."""
        name = "send advert"
        try:
            async with self._command(codec.send_self_advert(), _SIMPLE, unless=unless) as pending:
                decoded = self._decode(await self._next(pending), name)
        except _WithdrawnError:
            return False
        if isinstance(decoded, codec.Err):
            raise CommandFailedError(name, decoded.name)
        if isinstance(decoded, codec.Disabled):
            raise CommandFailedError(name, "disabled")
        return True

    async def read_clock_offset(self) -> int:
        """The radio's clock minus the host's, read now (GET_DEVICE_TIME), never the offset of
        the last heartbeat: the clock can jump between two (ADR 0033). `clock_offset_s` follows
        it as at the heartbeat; nothing is written."""
        radio_time = await self._read_clock()
        return radio_time - int(self._wall())

    async def request_telemetry(
        self, public_key: bytes, *, unless: Callable[[], bool] | None = None
    ) -> TelemetrySent | None:
        """SEND_TELEMETRY_REQ; the answer comes later as a `TelemetryReceived`. None: `unless()`
        was true once the command had the lock, and nothing was written. CommandFailedError:
        `unsupported_cmd` (no such command), `not_found` (no such contact), `table_full` (no
        packet buffer free) (MyMesh.cpp:1680-1699)."""
        name = "telemetry request"
        request = codec.send_telemetry_request(public_key)
        try:
            async with self._command(request, {Response.SENT}, unless=unless) as pending:
                decoded = self._decode(await self._next(pending), name)
                seq = pending.seq
        except _WithdrawnError:
            return None
        if isinstance(decoded, codec.Err):
            raise CommandFailedError(name, decoded.name)
        if not isinstance(decoded, codec.Sent):
            error = RadioError(f"{name}: unexpected answer {type(decoded).__name__}")
            self._end(error)
            raise error
        return TelemetrySent(decoded.flood, decoded.timeout_ms, seq)

    async def refresh_contacts(self, *, newer_than: int | None = None) -> None:
        """Read the contact table. With `newer_than`, a read that started after that command count
        is enough: one in progress is awaited instead of sending another, unless the radio
        reported a change while it ran (then the table read may not show it)."""
        if newer_than is not None:
            async with self._lock:  # wait for the command in progress, perhaps such a read
                pass
            if self.contacts_read_at > max(newer_than, self._contacts_changed_at):
                return
        records: dict[str, codec.ContactRecord] = {}
        async with self._command(codec.get_contacts(), _CONTACT_CODES) as pending:
            started = self.contacts_read_started_at = self._commands_sent
            while True:
                decoded = self._decode(await self._next(pending), "get contacts")
                if isinstance(decoded, codec.Err):
                    raise CommandFailedError("get contacts", decoded.name)
                if isinstance(decoded, codec.ContactRecord):
                    records[decoded.public_key.hex()] = decoded
                    self._report_key(decoded.public_key)
                elif isinstance(decoded, codec.EndOfContacts):
                    break
        self.contact_records = records
        self.contacts_read_at = started
        log.debug("radio: %d contacts", len(records))
        await self._events.put(ContactsRead(records, self._wall()))

    async def refresh_channels(self, max_channels: int) -> None:
        """The names of the radio's channels: every slot it reports (`max_channels` of
        DEVICE_INFO), one command each. A round trip per slot at every connect, paid because
        connects are rare and a channel may have changed while the gateway was away (CODE-011)."""
        channels: dict[int, str] = {}
        for index in range(max_channels):
            frame = await self._expect(
                codec.get_channel(index), Response.CHANNEL_INFO, codec.ChannelInfo, "get channel"
            )
            if frame.name:
                channels[index] = frame.name
        self.channels = channels
        log.debug("radio: channels %s", channels)

    async def sync_messages(self, *, at_connect: bool = False) -> int:
        """Fetch queued messages until the radio reports none; returns how many arrived.

        The messages go out as events only after the batch, so one contact read by the bridge
        can serve all of them; also on an error, because the radio has already handed them over.
        `at_connect` marks the batch fetched while connecting: those messages may have arrived
        while no session saw the radio's pushes.
        """
        fetched: list[MessageReceived] = []
        try:
            while True:
                async with self._command(codec.sync_next_message(), _SYNC_CODES) as pending:
                    frame = await self._next(pending)
                    fetched_at = self._commands_sent
                code = frame[0]
                if code == Response.NO_MORE_MESSAGES:
                    return len(fetched)
                if code == Response.ERR:
                    error = codec.Err(frame[1] if len(frame) > 1 else 0)
                    raise CommandFailedError("sync", error.name)
                if code == Response.CHANNEL_DATA_RECV:
                    log.debug("radio: channel data frame ignored")
                    continue
                try:
                    message = codec.decode_message(frame, received_at=self._wall())
                except codec.ProtocolError as exc:
                    log.warning("radio: undecodable message skipped: %s", exc)
                    continue
                fetched.append(MessageReceived(message, self, fetched_at, at_connect))
        finally:
            for event in fetched:
                await self._events.put(event)

    # --- internals ------------------------------------------------------------------------------

    async def _flush(self) -> None:
        """Complete any partial frame in the firmware parser, then drop whatever comes back.
        Only for transports that need it: over TCP the zeros would break the next frame."""
        if not self._transport.needs_flush:
            return
        self._discarding = True
        try:
            await self._transport.write(bytes(FLUSH_BYTES))
            await asyncio.sleep(self._flush_settle)
        finally:
            self._discarding = False
            self._decoder.reset()

    async def _optional(self, request: bytes, code: int, kind: type[T], name: str) -> T | None:
        """The answer to a command that older firmware does not know; None on `ERR`."""
        try:
            return await self._expect(request, code, kind, name)
        except CommandFailedError:
            return None

    async def _read_clock(self) -> int:
        """The radio's time; its offset from the host's is kept, unless it moved by no more than
        the reading's own resolution (whole seconds, read a moment apart)."""
        radio_time = await self.get_time()
        offset = radio_time - int(self._wall())
        before = self.clock_offset_s
        if before is None or abs(offset - before) > CLOCK_SET_THRESHOLD_S:
            self.clock_offset_s = offset
        return radio_time

    async def _sync_clock(self) -> None:
        """At connect: read the radio's clock and, with `set_clock`, move it forward."""
        await self._forward_clock(await self._read_clock(), loud=True)

    async def _forward_clock(self, radio_time: int, *, loud: bool) -> None:
        """With `set_clock`, move a radio clock behind the host's forward to it, at connect and
        at every heartbeat (a small step then logged at debug level). The host's time is written
        only when it is plausible: not before the release, at most ten years after it, and at
        most `set_clock_max_days` ahead of a radio clock that was set (0: no limit, also not the
        ten years). A radio clock before the release was never set: after a restart without a
        clock chip and contacts."""
        now = int(self._wall())
        ahead = now - radio_time
        if ahead <= CLOCK_SET_THRESHOLD_S or not self._set_clock:
            return
        refused = self._clock_refused(now, radio_time)
        if refused is None:
            await self.set_time(now)
            self.clock_offset_s = 0
            self._clock_refusal_said = False
            level = logging.INFO if loud or ahead > CLOCK_OFF_S else logging.DEBUG
            log.log(level, "radio clock moved forward by %d s", ahead)
        elif not self._clock_refusal_said:
            self._clock_refusal_said = True
            log.warning("radio clock left %d s behind the host's: %s", ahead, refused)

    async def _set_back_if_ahead(self, *, quiet: bool, restart: bool = True) -> None:
        """A radio clock more than CLOCK_OFF_S ahead of the host's: restart the radio when
        that sets it back and `may_restart` allows it, which ends the session with
        RadioRestartedError; else say why, unless `quiet`. `restart=False`: only read the radio."""
        ahead = self.clock_offset_s
        if ahead is None or ahead <= CLOCK_OFF_S:
            return
        refused = self._restart_refused(ahead) if restart else "the radio is only read"
        if refused is None:
            await self.sync_messages()  # the radio keeps waiting messages in memory only
            await self.refresh_contacts()  # the restart starts the clock at their newest time
            refused = self._restart_time_refused() or await self._set_contact_times_back()
        if refused is not None:
            if not quiet:
                log.warning(
                    "radio clock is %d s ahead of the host's and not set back (%s): its adverts "
                    "and contact times carry that time (docs/deployment.md, Troubleshooting)",
                    ahead,
                    refused,
                )
            return
        if _jumped(ahead):
            log.warning(
                "radio clock is %d s ahead of the host's, %d times the jump MeshCore's clock "
                "makes on nRF52 boards without a clock chip every 48.5 days of uptime",
                ahead,
                round(ahead / CLOCK_JUMP_S),
            )
        log.warning(
            "radio clock is %d s ahead of the host's: restarting the radio to set it back", ahead
        )
        async with self._command(codec.reboot(), ()):
            pass  # it restarts without an answer
        error = RadioRestartedError(f"restarted to set its clock back by {ahead} s")
        self._end(error)
        await self._transport.close()  # before it is back: a USB radio keeps its device name
        raise error

    def _restart_refused(self, ahead: int) -> str | None:
        """Why the radio is not restarted to set its clock back now, or None."""
        if not self._set_clock:
            return "set_clock = false"
        if ahead > CLOCK_RESTART_MAX_S and not _jumped(ahead):
            return (
                "more than an hour: nodes and repeaters would ignore it that long after a restart"
            )
        refused = self._restart_time_refused()
        if refused is not None:
            return refused
        if self.may_restart is None or not self.may_restart():
            return "once no message is being delivered, at most once a day"
        return None

    def _restart_time_refused(self) -> str | None:
        """Why the time a restart starts the clock at does not help, or None. That time is the
        newest contact time plus a second, once the times the clock stamped ahead are set back
        (`_contact_time`), and the next connect must move it forward from there, which
        `_clock_refused` may refuse: the radio would stay behind (#86)."""
        now = int(self._wall())
        newest = max(
            (self._contact_time(r.last_modified, now) for r in self.contact_records.values()),
            default=0,
        )
        if not newest:
            return "without contacts a restart does not set it back"
        # the time the restart sets, judged now and for a connect up to an hour later; not an
        # hour earlier time, which may be before this release, where no limit holds
        stuck = self._clock_refused(now, newest + 1) or self._clock_refused(
            now + RESTART_RECONNECT_S, newest + 1
        )
        if stuck is not None:
            return (
                f"a restart would leave it at its newest contact time, {_iso(newest)}, and the "
                f"next connect would not move it forward: {stuck}"
            )
        return None

    def _contact_time(self, last_modified: int, now: int) -> int:
        """A contact time as a restart should find it: one the clock stamped ahead goes back by as
        much as the clock is ahead, and so far behind the host's time that the clock the restart
        starts at it, plus a second, is more than CLOCK_SET_THRESHOLD_S behind (MeshCore #3050)."""
        latest = now - CLOCK_SET_THRESHOLD_S - 2
        if last_modified <= latest:
            return last_modified
        return min(last_modified - (self.clock_offset_s or 0), latest)

    async def _set_contact_times_back(self) -> str | None:
        """Write the contact times the clock stamped ahead back (`_contact_time`); why not, or
        None. The restart saves them before it starts the clock at the newest."""
        now, written = int(self._wall()), 0
        for record in list(self.contact_records.values()):
            corrected = self._contact_time(record.last_modified, now)
            if corrected == record.last_modified:
                continue
            try:
                request = codec.contact_time(record, corrected)
                await self._expect_ok("set a contact time back", request)
            except CommandFailedError as exc:
                return f"a contact time ahead was not set back: {exc}"
            written += 1
        if written:
            log.info("radio: %d contact times the clock stamped ahead set back", written)
        return None

    def _clock_refused(self, now: int, radio_time: int) -> str | None:
        """Why the host's time `now` is not written to the radio, or None."""
        limit = self.set_clock_max_days
        if now < RELEASED_AFTER:
            return f"the host's clock ({_iso(now)}) is before this release: it is wrong"
        if limit == 0:
            return None
        if now > RELEASED_AFTER + HOST_CLOCK_PLAUSIBLE_S:
            return (
                f"the host's clock ({_iso(now)}) is more than ten years after this release; "
                "if it is right, set_clock_max_days = 0 writes it"
            )
        if radio_time >= RELEASED_AFTER and now - radio_time > limit * DAY_S:
            return (
                f"more than set_clock_max_days = {limit}; the radio cannot be set back, so a "
                f"wrong host clock would stay on it. If the host's clock ({_iso(now)}) is right, "
                "raise set_clock_max_days or set it to 0"
            )
        return None

    async def _maintenance(self) -> None:
        """Refresh contacts after adverts, then sync on MSG_WAITING; the battery is the heartbeat.

        Contacts come first, so a message from a contact added a moment ago finds it.
        """
        loop = asyncio.get_running_loop()
        next_sync = loop.time() + SYNC_INTERVAL_S
        next_beat = loop.time() + HEARTBEAT_INTERVAL_S
        try:
            while not self.closed:
                timeout = max(0.0, min(next_sync, next_beat) - loop.time())
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(timeout):  # not wait_for: cancellation on 3.11
                        await self._wanted()
                if self._contacts_dirty.is_set():
                    if not self._sync_wanted.is_set():
                        await asyncio.sleep(CONTACTS_REFRESH_DELAY_S)  # adverts come in bursts
                    self._contacts_dirty.clear()
                    # a read that started after the change is enough: a contact request's own,
                    # also one still in progress
                    await self.refresh_contacts(newer_than=self.contacts_changed_at)
                if self._sync_wanted.is_set() or loop.time() >= next_sync:
                    self._sync_wanted.clear()
                    await self.sync_messages()
                    next_sync = loop.time() + SYNC_INTERVAL_S
                if loop.time() >= next_beat:
                    await self.read_status()
                    await self._set_back_if_ahead(quiet=True)  # said at connect
                    self._report_malformed()  # the end of a run of malformed pushes
                    next_beat = loop.time() + HEARTBEAT_INTERVAL_S
        except RadioError as exc:
            self._end(exc)
        except Exception as exc:  # a bug must not leave a session that looks alive
            log.exception("radio: maintenance failed")
            self._end(RadioError(f"maintenance failed: {exc!r}"))

    async def _wanted(self) -> None:
        sync = asyncio.create_task(self._sync_wanted.wait())
        contacts = asyncio.create_task(self._contacts_dirty.wait())
        try:
            await asyncio.wait({sync, contacts}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            sync.cancel()
            contacts.cancel()

    async def _read_loop(self) -> None:
        try:
            while True:
                data = await self._transport.read()
                discarded = self._decoder.discarded
                for frame in self._decoder.feed(data):
                    if not self._discarding:
                        await self._dispatch(frame)
                if self._decoder.discarded != discarded:
                    self._boot_line()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - any failure ends the session
            # a session that ended already closed its transport itself, after a restart for the
            # clock while this read waited: the end of the stream is its own (core.link, #88)
            self.closed_by_radio = isinstance(exc, ClosedByRadioError) and not self.closed
            self._end(exc if isinstance(exc, RadioError) else RadioError(str(exc) or repr(exc)))

    def _boot_line(self) -> None:
        """An ESP32 radio's ROM said that it restarted (#180, protocol.framing); in its download
        mode it runs no firmware, so its silence that follows has a cause the log can name."""
        boot = self._decoder.boot()
        if boot is None:
            return
        if boot.download:
            self.download_mode = True  # the bridge's findings (ADR 0040)
            log.error(
                "radio: it restarted into its download mode (%s, reset reason %s) and waits for "
                "a firmware upload: press its reset button, or switch it off and on, without "
                "holding its BOOT button",
                boot.mode,
                boot.reason,
            )
        else:
            log.warning("radio: it restarted (reset reason %s)", boot.reason)

    async def _dispatch(self, frame: bytes) -> None:
        self._frames_read += 1
        seq, code = self._frames_read, frame[0]
        if code >= PUSH_MIN:
            await self._push(frame, seq)
            return
        self._malformed_run = 0  # an answer: the stream is in step
        if self._pending is not None and code in self._pending.expected:
            if self._pending.seq < 0:
                self._pending.seq = seq
            self._pending.frames.put_nowait(frame)
        else:
            log.debug("radio: unexpected frame 0x%02x dropped", code)

    async def _push(self, frame: bytes, seq: int) -> None:
        try:
            decoded = codec.decode(frame)
        except codec.ProtocolError as exc:
            self._malformed(exc)
            return
        self._malformed_run = 0
        if isinstance(decoded, codec.MessageWaiting):
            self._sync_wanted.set()
        elif isinstance(decoded, codec.SendConfirmed):
            await self._events.put(AckReceived(decoded.ack, decoded.round_trip_ms))
        elif isinstance(decoded, codec.RxLog):
            await self._events.put(PacketLogged(decoded, self._wall(), seq, self.serial))
        elif isinstance(decoded, codec.Advert):
            self._report_key(decoded.public_key, held=not decoded.new)  # before later frames
            if not decoded.new:
                self._key_pushed(decoded.public_key, "advert", seq)
            if not decoded.new or self.autoadd is None:
                # a node the radio did not add changes nothing in the table, except on firmware
                # 1.11 and older (no auto-add settings), which also announce a contact they have
                # just added with NEW_ADVERT: a flood of strangers' adverts reads nothing
                self._contacts_changed()
            await self._events.put(AdvertHeard(decoded, self._wall(), seq, self.serial))
        elif isinstance(decoded, codec.PathUpdated | codec.ContactDeleted):
            self._report_key(decoded.public_key)
            kind = "path" if isinstance(decoded, codec.PathUpdated) else "deleted"
            self._key_pushed(decoded.public_key, kind, seq)
            self._contacts_changed()
            if isinstance(decoded, codec.PathUpdated):
                await self._events.put(PathChanged(decoded.public_key))
        elif isinstance(decoded, codec.TelemetryResponse):  # a prefix, not a key: none reported
            await self._events.put(
                TelemetryReceived(decoded.prefix, decoded.data, self._wall(), seq, self.serial)
            )
        elif frame[0] == Push.CONTACTS_FULL:
            self._contacts_changed()
        else:
            log.debug("radio: push 0x%02x ignored", frame[0])

    def _contacts_changed(self) -> None:
        self._contacts_changed_at = self._commands_sent
        self._contacts_dirty.set()

    def _key_pushed(self, public_key: bytes, kind: str, seq: int) -> None:
        now = asyncio.get_running_loop().time()
        self._key_pushes.setdefault(public_key.hex(), {})[kind] = (seq, now)

    def _pushed_after(self, key: str, seq: int) -> bool:
        """Whether the radio pushed for the contact after frame `seq`, or within PUSH_QUIET_S."""
        now = asyncio.get_running_loop().time()
        pushes = self._key_pushes.get(key, {}).values()
        return any(s > seq or now - at < PUSH_QUIET_S for s, at in pushes)

    def _pushed_between(self, key: str, first: int, last: int) -> frozenset[str]:
        pushes = self._key_pushes.get(key, {}).items()
        return frozenset(kind for kind, (s, _) in pushes if first < s < last)

    def _malformed(self, exc: codec.ProtocolError) -> None:
        """A push that does not decode is dropped. A radio out of step, or a client posing as
        one over TCP, can send them at the link's rate: the log counts them (SEC-014)."""
        self._malformed_run += 1
        self._malformed_unreported += 1
        self._report_malformed(str(exc))
        if self._malformed_run >= MALFORMED_RUN:
            self._end(RadioError(f"{MALFORMED_RUN} malformed pushes in a row"))

    def _report_malformed(self, last: str | None = None) -> None:
        """The malformed pushes since the last warning, at most every MALFORMED_REPORT_S."""
        now = asyncio.get_running_loop().time()
        reported = self._malformed_reported_at
        if not self._malformed_unreported or (
            reported is not None and now - reported < MALFORMED_REPORT_S
        ):
            return
        log.warning(
            "radio: malformed pushes ignored: %d%s",
            self._malformed_unreported,
            f" (the last: {last})" if last else "",
        )
        self._malformed_reported_at, self._malformed_unreported = now, 0

    def _report_key(self, public_key: bytes, *, held: bool = True) -> None:
        if self.on_contact_key is not None:
            self.on_contact_key(public_key.hex(), held)

    @contextlib.asynccontextmanager
    async def _command(
        self,
        request: bytes,
        expected: Iterable[int],
        *,
        unless: Callable[[], bool] | None = None,
        held: bool = False,
    ) -> AsyncIterator[_Pending]:
        """Send one command; the yielded queue receives the frames with the expected codes.
        `unless`: checked once the command has the lock; if true, nothing is written and
        `_WithdrawnError` is raised. `held`: the caller holds the lock already, for commands
        that no other may come between."""
        if self.closed:
            raise self._not_sent()
        async with contextlib.nullcontext() if held else self._lock:
            if self.closed:  # it ended while this command waited for the lock: send nothing
                raise self._not_sent()
            if unless is not None and unless():
                raise _WithdrawnError
            pending = _Pending(frozenset(expected) | {Response.ERR})
            self._pending = pending
            try:
                try:
                    await self._transport.write(encode_frame(request))
                except (ConnectionError, OSError) as exc:
                    error = RadioError(f"write failed: {exc}")
                    self._end(error)
                    raise error from exc
                self._commands_sent += 1
                yield pending
            finally:
                self._pending = None

    def _not_sent(self) -> NotSentError:
        return NotSentError(str(self._closed_error()))

    def _closed_error(self) -> RadioError:
        return RadioError(f"session closed: {self._failure}" if self._failure else "session closed")

    async def _next(self, pending: _Pending) -> bytes:
        closed = asyncio.create_task(self._closed.wait())
        frame = asyncio.create_task(pending.frames.get())
        try:
            done, _ = await asyncio.wait(
                {closed, frame}, timeout=self._timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:  # after a stall of the loop the answer may wait in the buffer (CODE-001)
                done = await _after_a_stall(closed, frame)
        finally:
            closed.cancel()
            if not frame.done():  # also when the caller is cancelled: no task left behind
                frame.cancel()
        if frame in done:
            return frame.result()
        if self._failure is not None:
            raise RadioError(f"connection lost: {self._failure}")
        if self.closed:  # closed by its owner (the bridge stops): no answer was missed
            raise self._closed_error()
        error = RadioError("no answer from the radio")
        self._end(error)
        raise error

    def _decode(self, frame: bytes, name: str) -> codec.Decoded:
        """Decode an answer; a malformed one ends the session (the bridge resynchronises)."""
        try:
            return codec.decode(frame)
        except codec.ProtocolError as exc:
            error = RadioError(
                f"{name}: malformed answer from the radio ({exc}); unsupported firmware?"
            )
            self._end(error)
            raise error from exc

    async def _expect(self, request: bytes, code: int, kind: type[T], name: str) -> T:
        async with self._command(request, {code}) as pending:
            decoded = self._decode(await self._next(pending), name)
        if isinstance(decoded, codec.Err):
            raise CommandFailedError(name, decoded.name)
        if not isinstance(decoded, kind):
            error = RadioError(f"{name}: unexpected answer {type(decoded).__name__}")
            self._end(error)  # out of step with the radio: reconnect and resynchronise
            raise error
        return decoded

    async def _expect_ok(self, name: str, request: bytes, *, held: bool = False) -> None:
        async with self._command(request, _SIMPLE, held=held) as pending:
            decoded = self._decode(await self._next(pending), name)
        if isinstance(decoded, codec.Err):
            raise CommandFailedError(name, decoded.name)
        if isinstance(decoded, codec.Disabled):
            raise CommandFailedError(name, "disabled")


_SERIALS = itertools.count(1)
_CONTACT_CODES = frozenset({Response.CONTACTS_START, Response.CONTACT, Response.END_OF_CONTACTS})
_SYNC_CODES = codec.MESSAGE_CODES | {Response.NO_MORE_MESSAGES}


def default_session_factory(
    transport: Transport, events: asyncio.Queue[RadioEvent], set_clock: bool
) -> CompanionSession:
    """The service's sessions (ports.SessionFactory)."""
    return CompanionSession(transport, events, set_clock=set_clock)


def _warn_about_contact_adding(
    self_info: codec.SelfInfo, autoadd: codec.AutoAddConfig | None
) -> None:
    """Automatic adding lets a look-alike of an allowed command sender into the table, and the
    bridge then rejects that sender's commands as ambiguous (ADR 0009). The radio passes on
    direct messages from contacts of every type, so every type counts."""
    if not self_info.manual_add_contacts:
        log.warning(
            "radio adds every new contact automatically; a node with the key prefix of a command "
            "sender would block that sender's commands: switch on manual adding and switch off "
            "every type in the auto-add settings (ADR 0009)"
        )
    elif types := codec.added_types(self_info, autoadd):
        log.warning(
            "radio adds new contacts of type %s automatically despite manual adding; a node with "
            "the key prefix of a command sender would block that sender's commands: switch these "
            "types off in the auto-add settings (ADR 0009)",
            ", ".join(codec.type_names(types)),
        )


async def _after_a_stall(*tasks: asyncio.Task[Any]) -> set[asyncio.Task[Any]]:
    """The tasks done after a few turns of the loop. When the loop resumes after a stall longer
    than the timeout, the timer and the radio's data are due together, and the waiter runs
    before the reader has put the frame into the queue and the getter has taken it: without
    these turns the session ended on an answer that had come (RES-009)."""
    for _ in range(STALL_TURNS):
        await asyncio.sleep(0)
        if done := {task for task in tasks if task.done()}:
            return done
    return set()


def _iso(timestamp: int) -> str:
    return datetime.datetime.fromtimestamp(timestamp, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _jumped(ahead: int) -> bool:
    """Whether a clock `ahead` s ahead is off by whole jumps of MeshCore's nRF52 clock."""
    jumps = round(ahead / CLOCK_JUMP_S)
    off = abs(ahead - jumps * CLOCK_JUMP_S)
    return 1 <= jumps <= CLOCK_JUMPS_MAX and off <= CLOCK_JUMP_TOLERANCE_S
