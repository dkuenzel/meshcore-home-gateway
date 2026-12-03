"""Frame layer of the companion protocol: '<' + length (uint16 LE) + payload, '>' from the radio."""

import pytest

from meshcore_home_gateway.protocol.framing import (
    MAX_FRAME_SIZE,
    NOISE_KEPT,
    Boot,
    FrameDecoder,
    boot_line,
    encode_frame,
)

# the ROM's lines after a reset (esptool docs, Boot Mode Selection, Boot Log)
ESP32_BOOT = (
    b"ets Jun  8 2016 00:22:57\r\n\r\n"
    b"rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\r\n"
    b"configsip: 0, SPIWP:0xee\r\n"
)
ESP32_DOWNLOAD = (
    b"ets Jun  8 2016 00:22:57\r\n\r\n"
    b"rst:0x1 (POWERON_RESET),boot:0x3 (DOWNLOAD_BOOT(UART0/UART1/SDIO_REI_REO_V2))\r\n"
    b"waiting for download\r\n"
)
ESP32_S3_DOWNLOAD = (
    b"ESP-ROM:esp32s3-20210327\r\nrst:0x15 (USB_UART_CHIP_RESET),boot:0x0 (DOWNLOAD(USB/UART0))\r\n"
)


def test_frames_to_the_radio_start_with_less_than_and_little_endian_length() -> None:
    assert encode_frame(b"\x01\x02\x03") == b"<\x03\x00\x01\x02\x03"
    assert encode_frame(bytes(MAX_FRAME_SIZE))[:3] == b"<\xb0\x00"


@pytest.mark.parametrize("size", [0, MAX_FRAME_SIZE + 1])
def test_frames_outside_the_size_limits_are_refused(size: int) -> None:
    with pytest.raises(ValueError, match="frame"):
        encode_frame(bytes(size))


def test_decoder_returns_complete_frames_from_the_radio() -> None:
    decoder = FrameDecoder()
    assert decoder.feed(b">\x02\x00\xaa\xbb>\x01\x00\xcc") == [b"\xaa\xbb", b"\xcc"]


def test_decoder_reassembles_frames_split_across_reads() -> None:
    decoder = FrameDecoder()
    assert decoder.feed(b">") == []
    assert decoder.feed(b"\x03") == []
    assert decoder.feed(b"\x00\x01\x02") == []
    assert decoder.feed(b"\x03>\x01") == [b"\x01\x02\x03"]
    assert decoder.feed(b"\x00\x09") == [b"\x09"]


def test_decoder_skips_noise_and_counts_it() -> None:
    decoder = FrameDecoder()
    assert decoder.feed(b"boot log\r\n>\x01\x00\x05") == [b"\x05"]
    assert decoder.discarded == len(b"boot log\r\n")


def test_decoder_accepts_a_frame_of_the_maximum_size() -> None:
    """A V3 direct message with the longest text, 160 bytes, is exactly this size."""
    message = bytes.fromhex("10 19 00 00 112233445566 02 00 0078E768") + b"x" * 160
    size = MAX_FRAME_SIZE.to_bytes(2, "little")
    assert len(message) == MAX_FRAME_SIZE
    assert FrameDecoder().feed(b">" + size + message) == [message]


def test_decoder_resynchronises_after_an_impossible_length() -> None:
    decoder = FrameDecoder()
    oversize = (MAX_FRAME_SIZE + 1).to_bytes(2, "little")
    assert decoder.feed(b">" + oversize + b">\x01\x00\x07") == [b"\x07"]
    assert decoder.feed(b">\x00\x00>\x01\x00\x08") == [b"\x08"]


def test_reset_drops_a_stale_partial_frame() -> None:
    decoder = FrameDecoder()
    decoder.feed(b">\x05\x00\x01")
    assert decoder.pending == 4
    decoder.reset()
    assert decoder.pending == 0
    assert decoder.feed(b">\x01\x00\x02") == [b"\x02"]


@pytest.mark.parametrize(
    ("noise", "boot"),
    [
        (ESP32_BOOT, Boot("POWERON_RESET", "SPI_FAST_FLASH_BOOT")),
        (ESP32_DOWNLOAD, Boot("POWERON_RESET", "DOWNLOAD_BOOT")),
        (ESP32_S3_DOWNLOAD, Boot("USB_UART_CHIP_RESET", "DOWNLOAD")),
        (b"debug text\r\nrst:0x1 (POWERON_RESET)\r\n", None),  # no boot mode: not the ROM's
        (b"rst:0x1 (poweron),boot:0x13 (SPI_FAST_FLASH_BOOT)", None),
    ],
)
def test_the_boot_line_of_an_esp32_is_found_in_the_noise(noise: bytes, boot: Boot | None) -> None:
    """#180: after a reset the ROM prints why and how it booted; a download mode waits for a
    firmware upload instead of starting the radio's firmware."""
    decoder = FrameDecoder()
    assert decoder.feed(noise + b">\x01\x00\x05") == [b"\x05"]
    assert decoder.boot() == boot
    assert decoder.boot() is None  # each line once
    assert boot_line(noise) == boot
    assert (boot is not None and boot.download) == (b"DOWNLOAD" in noise)


def test_a_boot_line_split_across_reads_is_found_once_complete() -> None:
    decoder = FrameDecoder()
    decoder.feed(ESP32_BOOT[:40])
    assert decoder.boot() is None
    decoder.feed(ESP32_BOOT[40:])
    assert decoder.boot() == Boot("POWERON_RESET", "SPI_FAST_FLASH_BOOT")


def test_the_noise_kept_is_bounded() -> None:
    decoder = FrameDecoder()
    decoder.feed(b"x" * (NOISE_KEPT * 3) + ESP32_BOOT[:-30])
    decoder.feed(ESP32_BOOT[-30:])
    assert decoder.boot() == Boot("POWERON_RESET", "SPI_FAST_FLASH_BOOT")
    assert decoder.discarded == NOISE_KEPT * 3 + len(ESP32_BOOT)
