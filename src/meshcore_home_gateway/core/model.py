"""Data model shared by the core, the radio adapter and the bus adapter."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum, StrEnum

from meshcore_home_gateway.core.text import CONTACT_NAME_BYTES, cut_utf8

EARTH_RADIUS_M = 6_371_000.0
MAX_LATITUDE, MAX_LONGITUDE = 90.0, 180.0


class MessageKind(StrEnum):
    CONTACT = "contact"  # direct message from one contact, end-to-end encrypted
    CHANNEL = "channel"  # group message; anyone with the channel secret can write


class TextType(IntEnum):
    """Text types of the companion protocol (docs/protocol.md)."""

    PLAIN = 0
    CLI_DATA = 1
    SIGNED_PLAIN = 2  # room server post: a 4-byte author prefix precedes the text
    CLI_COMMAND = 3  # CLI command from a contact without remote-CLI permission


@dataclass(frozen=True, slots=True)
class Position:
    """WGS 84, degrees."""

    latitude: float
    longitude: float


def on_earth(latitude: float, longitude: float) -> bool:
    """Whether a latitude and a longitude in degrees can be a position: within ±90° and ±180°.
    The one range check of the positions in adverts, contact records and telemetry answers
    (#179): the firmware passes on and stores any pair a node sends."""
    return abs(latitude) <= MAX_LATITUDE and abs(longitude) <= MAX_LONGITUDE


def distance_m(a: Position, b: Position) -> float:
    """Equirectangular distance: exact enough for the tens of metres it decides."""
    mean = math.radians((a.latitude + b.latitude) / 2)
    dlon = (b.longitude - a.longitude + 180.0) % 360.0 - 180.0  # across the antimeridian
    x = math.radians(dlon) * math.cos(mean)
    y = math.radians(b.latitude - a.latitude)
    return EARTH_RADIUS_M * math.hypot(x, y)


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """A message the radio received.

    sender_timestamp: the sender's clock (Unix seconds), set by the sending device.
    received_at: the bridge's wall clock (Unix seconds) when the bridge got the message.
    sender_prefix: first 6 bytes of the sender's public key as 12 hex digits (contact messages).
    hops: repeaters a flooded message passed; None if it arrived by direct route (count unknown).
    """

    kind: MessageKind
    text: str
    sender_timestamp: int
    received_at: float
    text_type: TextType = TextType.PLAIN
    sender_prefix: str | None = None
    channel_index: int | None = None
    snr_db: float | None = None
    hops: int | None = None


class DeliveryState(StrEnum):
    """Lifecycle of an outgoing message, published on the delivery topic."""

    QUEUED = "queued"  # accepted, waiting for airtime or for the radio
    SENT = "sent"  # handed to the radio; final for channel messages (no acknowledgement)
    CONFIRMED = "confirmed"  # the recipient acknowledged a direct message
    FAILED = "failed"  # no acknowledgement after all attempts, or the radio refused
    EXPIRED = "expired"  # waited longer than the queue time limit
    DUPLICATE = "duplicate"  # same target and text within the deduplication window
    REJECTED = "rejected"  # unknown target, empty text, too long, queue full


@dataclass(frozen=True, slots=True)
class Target:
    """A configured destination. Only configured targets can be sent to (ADR 0008)."""

    alias: str
    kind: MessageKind
    public_key: str | None = None  # contact targets: full key, 64 hex digits
    channel_index: int | None = None  # channel targets
    prefix: str = ""  # put before and after every text sent to it, as written (EXT-017)
    suffix: str = ""

    def __post_init__(self) -> None:
        if self.kind is MessageKind.CONTACT and self.public_key is None:
            raise ValueError(f"contact target {self.alias!r} needs a public key")
        if self.kind is MessageKind.CHANNEL and self.channel_index is None:
            raise ValueError(f"channel target {self.alias!r} needs a channel index")


@dataclass(frozen=True, slots=True)
class DeliveryEvent:
    """One step in the life of an outgoing message (MQTT delivery topic)."""

    id: str
    target: str
    state: DeliveryState
    text: str | None = None
    attempt: int = 0
    reason: str | None = None
    rtt_ms: int | None = None
    airtime_ms: int | None = None
    # confirmed: the acknowledgement came sooner than the message's path allows (SEC-001)
    suspect: bool | None = None
    # the wall clock when the gateway accepted the message, for the history; not on the topic
    queued_at: float | None = None
    # the gateway added confirm_nonce's code to the text it sends (#142), for the history; None
    # for an event of a request it did not queue; not on the topic
    nonce: bool | None = None


_NAME_PREFIX_MAX = 32


def split_sender_name(text: str) -> tuple[str | None, str]:
    """Split "Name: text" of a channel message into the claimed name and the text.

    The firmware writes the sender's node name in front of channel texts. It is unauthenticated:
    anyone with the channel secret can write any name. The name is cut to the 31 bytes a radio
    keeps of a name, between whole characters (#199); a name whose first character alone is
    longer is none, and the text stays whole. Otherwise the name stays as it came: the cut may
    leave a character that draws as nothing at its end, which `canonical_name` removes where
    `clean_received` asks for it.
    """
    name, sep, rest = text.partition(": ")
    if sep and 0 < len(name) <= _NAME_PREFIX_MAX and "\n" not in name:
        cut = cut_utf8(name, CONTACT_NAME_BYTES).rstrip()
        if cut:
            return cut, rest
    return None, text
