"""The order of a push and the OK of the gateway's clear of an old advert position (ADR 0035,
#253), with the gateway's session on the real firmware.

The clear reads B's record with GET_CONTACT_BY_KEY (30) and writes it back with a zeroed position
with ADD_UPDATE_CONTACT (9). The session takes a push for B between the read's CONTACT and the
write's OK as a change the radio made between the read and the write, and undoes its own effect.
That holds if the radio writes pushes and answers to its link in the order it handles them. Here
a packet that makes A push for B reaches A at a set moment of the clear:

* `with the write`: A's loop is held between two passes (`Node.held()`), the air hands A the
  packet, the session writes the command into A's serial port, and A goes on, so both wait for
  the same pass of its loop;
* `after the OK`: the packet reaches A once A has answered the write.

A sends nothing meanwhile. The first test runs with the default receive delay 0, the second
with a receive delay base of 10, which holds back only a flood whose computed delay is 50 ms or
more. The test reads the order on the link and B's record, which shows whether A took the packet
before or after the write; A's log shows that the hold held and that the packet was the first A
took after it. A run in which the push does not come where its case puts it fails.
test_advert_check.py shows what the gateway's service then does with the advert.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest

from meshcore_home_gateway.ports import PositionCleared, RadioEvent
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.protocol.codes import Command, Push, Response
from meshcore_home_gateway.protocol.framing import FrameDecoder, encode_frame
from meshcore_home_gateway.radio.session import CompanionSession
from meshcore_home_gateway.radio.transport import SerialTransport
from tests.firmware.air import AirThread, StandIn, Transmission, wait_for_hellos
from tests.firmware.app import App
from tests.firmware.conftest import Nodes
from tests.firmware.household import LANDMARK, SNR
from tests.firmware.node import Node, received_line

STAND_IN = 9  # a node on the air that plays B's path packet to A once more
WAIT_S = 10.0
ADVERT_GAP_S = 1.2  # an advert's time is in seconds: the next one is newer
PUSHES = {"advert": Push.ADVERT, "path": Push.PATH_UPDATED}
CLEARING = [Command.GET_CONTACT_BY_KEY, Command.ADD_UPDATE_CONTACT]
NO_PATH = 0xFF
OLDER_PATH = b"\x42"  # A's path to B before the clear: one hop, over a repeater not on the air
DIRECT = 0  # the out_path_len of B's path packet: B heard A directly
RECEIVE_DELAY_MILLI = 10_000  # SET_TUNING_PARAMS: a receive delay base of 10
# On the stand-in's link to A: at 8 dB the path packet's score is 1 and its computed delay with a
# base of 10 below 0; at -5 dB its score is about 0.46 and its delay about 550 ms
# (MyMesh.cpp:273-276, board/SimRadio.cpp's packetScore).
SIGNALS = {"strong": SNR, "weak": -5.0}

Write = Callable[[], Awaitable[None]]
Hook = Callable[[Write], Awaitable[None]]


class Link(SerialTransport):
    """The gateway's serial transport. It keeps every frame the radio writes, in order, and the
    code of every command the session writes, and hands the write of a command to the test's
    hook for its code, once."""

    def __init__(self, node: Node) -> None:
        super().__init__(str(node.serial))
        self.frames: list[bytes] = []
        self.written: list[int] = []
        self.hooks: dict[int, Hook] = {}
        self._decoder = FrameDecoder()

    async def read(self) -> bytes:
        data = await super().read()
        self.frames.extend(self._decoder.feed(data))
        return data

    async def write(self, data: bytes) -> None:
        if data[:1] != b"<" or len(data) <= 3:  # the zeros of the resynchronisation
            await super().write(data)
            return
        self.written.append(data[3])
        hook = self.hooks.pop(data[3], None)
        if hook is None:
            await super().write(data)
        else:
            await hook(lambda: SerialTransport.write(self, data))

    async def peek(self, request: bytes) -> None:
        """A command of the test's own, past the session, which drops its answer as a frame it
        did not wait for."""
        await SerialTransport.write(self, encode_frame(request))

    async def until(self, found: Callable[[bytes], bool], since: int, what: str) -> int:
        """The index of the first frame from `since` on that `found` accepts."""
        deadline = time.monotonic() + WAIT_S
        while True:
            for index in range(since, len(self.frames)):
                if found(self.frames[index]):
                    return index
            if time.monotonic() > deadline:
                raise AssertionError(f"no {what} within {WAIT_S:g} s")
            await asyncio.sleep(0.01)


@dataclass
class Clear:
    """What the link saw of one clear, from the read on."""

    frames: list[bytes]  # what the radio wrote, in order
    written: list[int]  # the codes of the commands the session wrote
    result: PositionCleared
    read: codec.ContactRecord  # B's record as the clear read it
    between: codec.ContactRecord | None  # after the write's OK, before the session's undo
    after: codec.ContactRecord  # once the session was done
    sent: Transmission  # B's advert or path packet

    @property
    def codes(self) -> list[int]:
        return [frame[0] for frame in self.frames]

    def index(self, code: int, key: bytes | None = None) -> int:
        """The first frame with this code (for a push, the first for the contact's key)."""
        found = [
            i
            for i, frame in enumerate(self.frames)
            if frame[0] == code and (key is None or frame[1:33] == key)
        ]
        assert found, f"no frame 0x{code:02x} in {self.codes}"
        return found[0]


async def delivered(air: AirThread, sent: Transmission, receiver: int) -> None:
    """Until the air has handed the packet to the receiver."""
    deadline = time.monotonic() + WAIT_S
    while not air.again(sent).heard_by(receiver):
        if time.monotonic() > deadline:
            raise AssertionError(f"node {receiver} did not receive {sent.kind}")
        await asyncio.sleep(0.02)


def clear_with_a_packet(
    nodes: Nodes,
    air: AirThread,
    push: str,
    when: str,
    *,
    receive_delay_milli: int = 0,
    snr: float = SNR,
) -> Clear:
    """The gateway's clear of B's position on A, while B's advert (`advert`) or B's path packet
    to A (`path`, on a link with this `snr`) reaches A `with the write` or `after the OK`. For
    `path`, A holds an older path to B, one hop. A run whose hold did not hold, or in which A
    took another packet first after it, fails."""
    alice, bob = (nodes.companion(name, wait=False) for name in ("A", "B"))
    nodes.ready()
    air.link(alice.node_id, bob.node_id, snr=SNR)
    stand_in = StandIn(STAND_IN, air.port)
    wait_for_hellos(air, [stand_in])
    air.link(STAND_IN, alice.node_id, snr=snr, both=False)
    latitude, longitude, _ = LANDMARK
    packets: list[Transmission] = []

    async def scenario() -> Clear:
        async with App(alice) as a, App(bob) as b:
            alice_key = (await a.start()).public_key
            if receive_delay_milli:
                await set_receive_delay(a, receive_delay_milli)
            bob_key = (await b.start()).public_key
            await a.advert(flood=False)
            await b.wait_for_contact(alice_key)  # so B can read A's message
            await b.set_position(latitude, longitude)
            await b.settings(0, share_position=True)
            await asyncio.sleep(ADVERT_GAP_S)
            since = a.mark()
            await b.advert(flood=False)  # a fresh radio adds B, with its position
            await a.push(Push.ADVERT, since, bob_key, timeout_s=WAIT_S)
            path = None
            if push == "path":  # B's answer to A's message: its path, which A does not hear now
                air.unlink(bob.node_id, alice.node_id, both=False)
                after = air.count()
                await a.send_text(bob_key, "Hello Bob")
                path = await air.next_sent(bob.node_id, "PATH/", after=after, timeout_s=WAIT_S)
                air.link(bob.node_id, alice.node_id, snr=SNR, both=False)
                await a.set_path(bob_key, OLDER_PATH)
            held = await a.contact(bob_key)
            await asyncio.sleep(ADVERT_GAP_S)

        async def packet() -> None:
            """B's advert, or its path packet, sent and handed to A."""
            after = air.count()
            if path is None:
                bob.control("advert")  # B's Advert button
                sent = await air.next_sent(bob.node_id, "ADVERT/", after=after)
            else:
                stand_in.transmit(path.packet, path.airtime_ms)
                sent = await air.next_sent(STAND_IN, "PATH/", after=after)
            await delivered(air, sent, alice.node_id)
            packets.append(sent)

        link = Link(alice)
        pushed_for_bob = PUSHES[push]

        def bobs_push(frame: bytes) -> bool:
            return frame[0] == pushed_for_bob and frame[1:33] == bob_key

        async def with_the_write(write: Write) -> None:
            async with alice.held():
                await packet()
                await write()  # into A's serial port, behind the packet

        async def after_the_ok(write: Write) -> None:
            since = len(link.frames)
            await write()
            ok = await link.until(lambda f: f[0] == Response.OK, since, "OK")
            await packet()
            await link.until(bobs_push, ok, "push")

        async def before_the_undo(write: Write) -> None:
            await link.peek(codec.get_contact_by_key(bob_key))
            await write()

        events: asyncio.Queue[RadioEvent] = asyncio.Queue()
        session = CompanionSession(link, events, set_clock=False)
        try:
            await session.start(fetch_messages=False)
            mark, commands = len(link.frames), len(link.written)
            hook = with_the_write if when == "with the write" else after_the_ok
            link.hooks[Command.ADD_UPDATE_CONTACT] = hook
            link.hooks[Command.RESET_PATH] = before_the_undo
            result = await session.clear_position(bob_key, held.last_advert)
            await link.until(bobs_push, mark, "push")  # had it come after the session's end
            frames, written = link.frames[mark:], link.written[commands:]
        finally:
            await session.close()
        async with App(alice) as a:
            after_record = await a.contact(bob_key)
        read, *peeked = [codec.decode(f) for f in frames if f[0] == Response.CONTACT]
        between = peeked[0] if peeked else None
        assert isinstance(read, codec.ContactRecord)
        assert between is None or isinstance(between, codec.ContactRecord)
        (sent,) = packets
        return Clear(frames, written, result, read, between, after_record, sent)

    try:
        clear = asyncio.run(scenario())
    finally:
        stand_in.socket.close()
    if when == "with the write":  # the hold held, and B's packet was the first A took after it
        taken = alice.received_after_hold()
        assert taken, "A took no packet after the hold"
        assert received_line(clear.sent.packet) in taken[0], taken[:2]
    read = clear.read
    older = (len(OLDER_PATH), OLDER_PATH) if push == "path" else (NO_PATH, b"")
    assert ((read.latitude_e6, read.longitude_e6), (read.out_path_len, read.out_path)) == (
        position_of(LANDMARK),
        older,
    )
    return clear


def position_of(landmark: tuple[float, float, float]) -> tuple[int, int]:
    latitude, longitude, _ = landmark
    return round(latitude * 1e6), round(longitude * 1e6)


async def set_receive_delay(app: App, milli: int) -> None:
    """The radio's receive delay base, x 1000, with its airtime factor as it was."""
    tuning = codec.decode(
        await app.command(codec.get_tuning_params(), {Response.TUNING_PARAMS}, "tuning")
    )
    assert isinstance(tuning, codec.TuningParams)
    await app.ok(codec.set_tuning_params(milli, tuning.airtime_factor_milli), "receive delay")
    tuning = codec.decode(
        await app.command(codec.get_tuning_params(), {Response.TUNING_PARAMS}, "tuning")
    )
    assert isinstance(tuning, codec.TuningParams)
    assert tuning.rx_delay_base_milli == milli


def assert_push_before_the_ok(clear: Clear, push: str) -> None:
    """The push comes between the read's CONTACT and the write's OK, and the write has put back
    what the read held: B's advert time, or the older path. The session reports the push, and for
    the path resets it (RESET_PATH), so that A floods until B's next path."""
    read, after = clear.read, clear.after
    answer, pushed, ok = (
        clear.index(Response.CONTACT),
        clear.index(PUSHES[push], read.public_key),
        clear.index(Response.OK),
    )
    assert answer < pushed < ok, clear.codes
    assert clear.result == PositionCleared("cleared", frozenset({push}))
    if push == "advert":
        assert clear.written == CLEARING
        assert after.last_advert == read.last_advert  # the write put the read's back
        assert after.position is None
    else:
        assert clear.written == [*CLEARING, Command.RESET_PATH]
        assert clear.between is not None
        between = clear.between
        older = (len(OLDER_PATH), OLDER_PATH)
        assert (between.out_path_len, between.out_path) == older  # the write put the read's back
        assert (after.out_path_len, after.position) == (NO_PATH, None)  # and the session reset it


def assert_push_after_the_ok(clear: Clear, push: str) -> None:
    """The push comes after the OK, the record keeps what the packet brought (the newer advert
    with its position, or the direct path), and the session undoes nothing."""
    read, after = clear.read, clear.after
    answer, pushed, ok = (
        clear.index(Response.CONTACT),
        clear.index(PUSHES[push], read.public_key),
        clear.index(Response.OK),
    )
    assert answer < ok < pushed, clear.codes
    assert clear.result == PositionCleared("cleared")
    assert clear.written == CLEARING
    if push == "advert":
        assert after.last_advert > read.last_advert  # the newer advert stands
        assert (after.latitude_e6, after.longitude_e6) == position_of(LANDMARK)
    else:
        assert clear.between is None
        assert (after.out_path_len, after.position) == (DIRECT, None)  # the path stands


@pytest.mark.parametrize("when", ["with the write", "after the OK"])
@pytest.mark.parametrize("push", ["advert", "path"])
def test_a_push_comes_before_the_clears_ok_only_for_a_packet_the_radio_took_before_the_write(
    nodes: Nodes, air: AirThread, push: str, when: str
) -> None:
    """With the default receive delay 0. `with the write`: the packet and the command wait for
    the same pass of A's loop, which takes the packet first (its receive step comes before its
    serial step), so its push (ADVERT or PATH_UPDATED) comes before the write's OK. `after the
    OK`: the push comes after the OK."""
    clear = clear_with_a_packet(nodes, air, push, when)
    if when == "with the write":
        assert_push_before_the_ok(clear, push)
    else:
        assert_push_after_the_ok(clear, push)


@pytest.mark.parametrize(
    ("push", "signal"), [("advert", "strong"), ("path", "strong"), ("path", "weak")]
)
def test_with_a_receive_delay_only_a_flood_the_radio_holds_back_pushes_after_the_ok(
    nodes: Nodes, air: AirThread, push: str, signal: str
) -> None:
    """A's receive delay base is 10, and the packet and the write wait for the same pass of A's
    loop. The radio takes a direct packet at once, and a flood at once if its computed delay is
    under 50 ms (MyMesh.cpp:273-276, Dispatcher.cpp:241-257): B's zero-hop advert, and B's path
    packet, a flood, on a strong signal (its delay is below 0). Their push comes before the OK,
    as with delay 0. On a weak signal the path packet's delay is about 550 ms: the radio queues
    it and takes it in a later pass, so its push comes after the OK, and the path stands."""
    clear = clear_with_a_packet(
        nodes,
        air,
        push,
        "with the write",
        receive_delay_milli=RECEIVE_DELAY_MILLI,
        snr=SIGNALS[signal],
    )
    if signal == "strong":
        assert_push_before_the_ok(clear, push)
    else:
        assert_push_after_the_ok(clear, push)
