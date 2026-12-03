"""Frame layer of the companion protocol over USB serial and TCP (docs/protocol.md, "Framing").

To the radio: '<' (0x3C), payload length as uint16 little endian, payload.
From the radio: '>' (0x3E), same length field, payload.
MAX_FRAME_SIZE: MeshCore v1.18.0, src/helpers/BaseSerialInterface.h.

Between frames an ESP32 radio's ROM prints, after every reset, a line with why and how it booted,
`rst:0xNN (REASON),boot:0xNN (MODE)`, at 115200 bps, which a board with a USB-UART bridge passes
to the port; a MODE that starts with DOWNLOAD waits for a firmware upload (esptool
documentation, Boot Mode Selection, Boot Log; #180).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TO_RADIO = 0x3C
FROM_RADIO = 0x3E
MAX_FRAME_SIZE = 176
NOISE_KEPT = 512  # the newest bytes between frames kept, to find a boot line in them
_HEADER = 3
_BOOT = re.compile(
    rb"rst:0x[0-9a-fA-F]{1,2} \(([A-Z0-9_]{1,40})\),boot:0x[0-9a-fA-F]{1,2} \(([A-Z0-9_]{1,40})"
)


@dataclass(frozen=True, slots=True)
class Boot:
    """The ROM's boot line of an ESP32 radio."""

    reason: str  # why it reset, such as POWERON_RESET
    mode: str  # how it booted, such as SPI_FAST_FLASH_BOOT, without the pins in brackets

    @property
    def download(self) -> bool:
        """In the download mode it waits for a firmware upload and runs no firmware."""
        return self.mode.startswith("DOWNLOAD")


def boot_line(noise: bytes) -> Boot | None:
    """The newest boot line in the bytes between frames, if there is one."""
    lines = list(_BOOT.finditer(noise))
    return Boot(lines[-1][1].decode(), lines[-1][2].decode()) if lines else None


def encode_frame(payload: bytes) -> bytes:
    if not 0 < len(payload) <= MAX_FRAME_SIZE:
        raise ValueError(f"frame payload must be 1..{MAX_FRAME_SIZE} bytes, got {len(payload)}")
    return bytes([TO_RADIO]) + len(payload).to_bytes(2, "little") + payload


class FrameDecoder:
    """Incremental decoder for frames from the radio.

    Bytes before a start marker are discarded (and counted in `discarded`); the newest of them
    are kept for `boot()`. A length of zero or
    above the maximum cannot be a frame: the marker is skipped and the search continues.
    `reset()` drops a partial frame; the session calls it after the flush at session start,
    and each new session has its own decoder.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._noise = bytearray()
        self.discarded = 0

    @property
    def pending(self) -> int:
        return len(self._buffer)

    def reset(self) -> None:
        self._discard(len(self._buffer))

    def boot(self) -> Boot | None:
        """A boot line among the bytes discarded since the last one found, once."""
        boot = boot_line(bytes(self._noise))
        if boot is not None:
            self._noise.clear()
        return boot

    def _discard(self, count: int) -> None:
        self._noise += self._buffer[:count]
        del self._noise[:-NOISE_KEPT]
        del self._buffer[:count]
        self.discarded += count

    def feed(self, data: bytes) -> list[bytes]:
        self._buffer += data
        frames: list[bytes] = []
        while True:
            start = self._buffer.find(FROM_RADIO)
            if start < 0:
                self.reset()
                return frames
            if start:
                self._discard(start)
            if len(self._buffer) < _HEADER:
                return frames
            length = int.from_bytes(self._buffer[1:3], "little")
            if not 0 < length <= MAX_FRAME_SIZE:
                self._discard(1)
                continue
            if len(self._buffer) < _HEADER + length:
                return frames
            frames.append(bytes(self._buffer[_HEADER : _HEADER + length]))
            del self._buffer[: _HEADER + length]
