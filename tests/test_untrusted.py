"""Text the gateway did not write (ADR 0034, #179, #198, #199): the corpus as examples, and
properties over any text and any bytes."""

from __future__ import annotations

import importlib.util
import json
import unicodedata
from pathlib import Path
from types import ModuleType

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from meshcore_home_gateway.cli.common import _json_text, _safe_text
from meshcore_home_gateway.core import confusables, untrusted
from meshcore_home_gateway.core.contacts import name_key
from meshcore_home_gateway.core.model import split_sender_name
from meshcore_home_gateway.core.text import CONTACT_NAME_BYTES
from meshcore_home_gateway.core.untrusted import (
    BOUNDED,
    DROPPED,
    IDEOGRAPHIC_SELECTORS,
    KEPT_JOINERS,
    LINE_UNSAFE,
    MARK_CAP,
    SPACES,
    VARIATION_SELECTORS,
    canonical_name,
    canonical_text,
    csv_cell,
    decoded,
    shown,
)
from meshcore_home_gateway.protocol import codec, packet
from tests.hostile_corpus import HOSTILE, LEGITIMATE, NEUTRAL, RAW
from tests.test_packet import advert_payload, app_data

PROPERTY = settings(
    database=None,
    deadline=1000,
    max_examples=300,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
# text with the characters the rules are about, often enough to meet each other
TRICKY = st.text(
    st.one_of(
        st.characters(),
        st.sampled_from(
            sorted(
                BOUNDED
                | VARIATION_SELECTORS
                | KEPT_JOINERS
                | {" ", "\n", "\r", "\t", "\u00a0", "\u2800", "\u0301", "\u20e3", "a", "漢"}
                | {"\U0001f3f4", "\U000e0067", "\U000e0062", "\U000e0073", "\U000e0063"}
                | {"\U000e0074", "\U000e007f", "\U000e0100", "\u202e", "\x1b", "\U0001f468"}
            )
        ),
    ),
    max_size=80,
)
MARKS = frozenset({"Mn", "Mc", "Me"})
# a subdivision flag: the black flag, the tags of "gbeng", the cancel tag
ENGLAND = "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f"


def _load_tool() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "tools" / "confusables.py"
    spec = importlib.util.spec_from_file_location("confusables_tool", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load_tool()


@pytest.mark.parametrize("text", NEUTRAL + LEGITIMATE)
def test_legitimate_text_stays_as_it_came(text: str) -> None:
    assert canonical_text(text) == text
    assert canonical_name(text) == text


@pytest.mark.parametrize(
    ("text", "canonical"),
    [
        ("\x1b[2J\x1b[31mred", "[2J[31mred"),
        ("Al\x01ice", "Alice"),
        ("\u202eecilA", "ecilA"),
        ("\u2066evil\u2069", "evil"),
        ("x" + "\u0301" * 60, "x" + "\u0301" * MARK_CAP),
        ("a\u200b\u200b\u200b\u200bb", "a\u200bb"),
        ("\u200d\u200d\u200d", ""),
        (" \ufe0f\ufe0f", ""),
        ("a\ufe0f\ufe0f\ufe0f", "a\ufe0f"),
        ("a\ufe0f\u0301\ufe0f", "a\ufe0f\u0301"),  # one per base, a mark between
        (ENGLAND + "\ufe0f", ENGLAND),  # none after a tag
        ("a\U000e0100", "a"),
        ("\u3164", ""),
        ("\u2800\u2800\u2800", ""),  # the braille blank counts as a space
        ("a\u00a0\u00a0\u3000\u2002b", "a\u00a0b"),  # #198: a run of other spaces is one
        (
            "\U0001f3f4\U000e0069\U000e0067\U000e006e\U000e006f\U000e0072\U000e0065\U000e007f",
            "\U0001f3f4",
        ),
        ("hi\U000e0049\U000e0047\U000e004e\U000e004f\U000e0052\U000e0045 there", "hi there"),
        ("\ufeffbom", "bom"),
        ("line\u2028break\u2029para\x85nel", "line\nbreak\npara\nnel"),
        ("tab\there", "tab here"),
        ("\x00nul", "nul"),
        ("\x7f\x80\x9f", ""),
        ("\ufff9annot\ufffb", "annot"),
        ("\u2065\ufff0\U000e0002", ""),
        ("\u200e\u200fab", "\u200eab"),  # one direction mark in a row
        ("ab \u200e\u200e cd", "ab \u200e cd"),
        ("ab\u200e\u200fcd", "ab\u200fcd"),
        ("a \u200b b", "a b"),
        ("  a  \r\n  b  ", "a\nb"),
    ],
)
def test_hostile_text_loses_what_hides_or_steers(text: str, canonical: str) -> None:
    assert canonical_text(text) == canonical


@pytest.mark.parametrize("text", HOSTILE)
def test_no_dropped_character_reaches_a_sink(text: str) -> None:
    for out in (canonical_text(text), canonical_name(text), shown(text), csv_cell(text)):
        assert not set(out) & DROPPED, (text, out)


def test_a_name_is_one_line() -> None:
    assert canonical_name("Ali\n\nce") == "Ali ce"
    assert canonical_name(" line\u2028break ") == "line break"


def test_a_line_keeps_emoji_sequences_and_flags_whole() -> None:
    """`shown` (the command line, labels, CSV): format characters are spaces, except a joiner
    inside a sequence and the tags of a subdivision flag (#179)."""
    for text in LEGITIMATE:
        if "\u200e" in text:
            continue  # a direction mark is a format character: a space, then gone at the edge
        assert shown(text) == text, text
    assert shown("\u200eשלום!") == "שלום!"  # noqa: RUF001 - Hebrew
    assert shown("a\u200bb") == "a b"
    assert shown("x\u00a0\u00a0y  z") == "x y z"


@pytest.mark.parametrize(
    ("text", "cell"),
    [
        ("=1+1", "'=1+1"),
        ("+1", "'+1"),
        ("-1", "'-1"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("\uff1d1+1", "'\uff1d1+1"),  # fullwidth: NFKC makes it =
        ("\t=cmd", "'=cmd"),  # a leading tab or space does not hide it
        ("\r\n@x", "'@x"),
        ("a=1", "a=1"),
        ("hi\x1b[2J", "hi[2J"),
    ],
)
def test_a_csv_cell_that_reads_as_a_formula_is_text(text: str, cell: str) -> None:
    """#179: the guard decides on the first character after leading spaces and NFKC."""
    assert csv_cell(text) == cell


@pytest.mark.parametrize("data", RAW)
def test_bytes_from_the_radio_decode_without_a_cut_sequence(data: bytes) -> None:
    text = decoded(data)
    assert not any(0xD800 <= ord(c) <= 0xDFFF for c in text)
    assert decoded(data + b"!").endswith("!")


def test_a_sequence_cut_at_the_end_is_left_out_not_replaced() -> None:
    """ADR 0034: a sender that cuts a name to its bytes may cut inside a character."""
    assert decoded("Grüß".encode()[:-1]) == "Grü"
    assert decoded(b"ok\xf0\x9f\x98") == "ok"
    assert decoded(b"a\xffb") == "a\ufffdb"  # inside: what is not UTF-8 stays visible


def test_names_from_the_radio_are_cut_to_its_bound() -> None:
    """#199: the radio's own name, a contact's and a claimed sender's, at most 31 bytes."""
    long = "Ä" * 40
    assert len(codec._name(long.encode())) == CONTACT_NAME_BYTES // 2
    assert codec._name(b"Bob\x00stale") == "Bob"
    assert codec._name(
        "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466 Family".encode()
    ) == ("\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466 Famil")  # 25 + 6 bytes
    name, rest = split_sender_name("x" * 32 + ": hello")
    assert (name, rest) == ("x" * CONTACT_NAME_BYTES, "hello")
    assert split_sender_name("Bob: hi") == ("Bob", "hi")
    raw = bytes([0x11, 0x00]) + advert_payload(app_data(name=("W" * 40).encode() + b"\xc3"))
    parsed = packet.parse_packet(raw)
    assert parsed is not None
    advert = packet.parse_advert(parsed)
    assert advert is not None
    assert advert.name == "W" * CONTACT_NAME_BYTES  # a heard node's name: the same bound


# a claimed name that a channel text may give (32 characters), but no whole character of it fits
# into 31 bytes: a family of 16 joined by 15 zero-width joiners (109 bytes), and a letter with 31
# marks (63 bytes)
WHOLE_BEYOND_THE_BOUND = ["\U0001f468\u200d" * 15 + "\U0001f468", "a" + "\u0301" * 31]


@pytest.mark.parametrize("name", WHOLE_BEYOND_THE_BOUND, ids=["family", "marks"])
def test_a_claim_with_no_whole_character_in_the_bound_is_no_claim(name: str) -> None:
    """#199: a claimed name is at most 31 bytes; one whose first character is longer claims no
    name, and the text stays whole."""
    text = f"{name}: hi"
    assert split_sender_name(text) == (None, text)


def test_a_claimed_name_is_cut_as_it_came() -> None:
    """The cut may leave a character that draws as nothing at the end: the name stays as it
    came, cut, for `clean_received = false`; the received event makes it canonical with it."""
    name, rest = split_sender_name("abcdefghijklmnopqrstuvwxyz12\u200bX: yo")
    assert (name, rest) == ("abcdefghijklmnopqrstuvwxyz12\u200b", "yo")


@PROPERTY
@given(TRICKY)
def test_canonical_text_is_idempotent_and_never_longer(text: str) -> None:
    once = canonical_text(text)
    assert canonical_text(once) == once
    assert len(once) <= len(text)
    assert len(once.encode("utf-8", "surrogatepass")) <= len(text.encode("utf-8", "surrogatepass"))
    name = canonical_name(text)
    assert canonical_name(name) == name
    assert "\n" not in name
    assert canonical_name(once) == name


@PROPERTY
@given(TRICKY)
@example("a\ufe0f\u0301\ufe0f")  # a second selector after a mark
@example(ENGLAND + "\ufe0f")  # a selector after a flag's tags
def test_canonical_text_keeps_the_bounds(text: str) -> None:
    out = canonical_text(text)
    assert not set(out) & DROPPED
    assert out == out.strip("".join(SPACES) + "\n")
    marks, selectors, before = 0, 0, ""
    in_flags = untrusted.kept_in_line(out)  # with the tags of each valid subdivision flag
    for i, ch in enumerate(out):
        if "\U000e0000" <= ch <= "\U000e007f":
            assert i in in_flags, (text, out)  # tags only in a valid subdivision flag
        if ch in BOUNDED:
            assert before not in BOUNDED, (text, out)  # one in a row
        if ch in VARIATION_SELECTORS or ch in IDEOGRAPHIC_SELECTORS:
            selectors += 1
            assert selectors == 1, (text, out)  # one per base
            assert before, (text, out)
            assert before not in SPACES | BOUNDED | {"\n"}, (text, out)
            assert not "\U000e0000" <= before <= "\U000e007f", (text, out)  # nor a tag
        elif unicodedata.category(ch) in MARKS and ch not in BOUNDED:
            marks += 1
            assert marks <= MARK_CAP
        elif ch not in BOUNDED:
            marks, selectors = 0, 0
        if ch in KEPT_JOINERS:
            assert 0 < i < len(out) - 1, (text, out)
            assert out[i - 1] not in SPACES, (text, out)
            assert out[i + 1] not in SPACES, (text, out)
        before = ch


@PROPERTY
@given(TRICKY)
def test_a_line_holds_no_character_a_terminal_obeys(text: str) -> None:
    line = shown(text)
    kept = untrusted.kept_in_line(line)
    for i, ch in enumerate(line):
        if unicodedata.category(ch) in LINE_UNSAFE:
            assert i in kept, (text, line)
    assert "  " not in line
    assert line == line.strip(" ")


@PROPERTY
@given(TRICKY, st.sampled_from([None, 2]))
def test_the_command_line_writes_no_character_a_terminal_obeys(
    text: str, indent: int | None
) -> None:
    """ADR 0034: the command line's JSON keeps every value exact and writes each `LINE_UNSAFE`
    character as a \\u escape; its lines show one as a space and keep every other character,
    spaces too, for the columns. Both keep a joiner inside a sequence and a flag's tags."""
    value = {"name": text, "texts": [text, "Alice"]}
    written = _json_text(value, indent)
    assert json.loads(written) == value
    line = _safe_text(text)
    assert len(line) == len(text)
    assert all(shown in (came, " ") for shown, came in zip(line, text, strict=True))
    for out in (written.replace("\n", " "), line):  # a line feed of JSON's indentation
        kept = untrusted.kept_in_line(out)
        for i, ch in enumerate(out):
            if unicodedata.category(ch) in LINE_UNSAFE:
                assert i in kept, (text, out)


@PROPERTY
@given(st.binary(max_size=64))
def test_any_bytes_decode_to_text(data: bytes) -> None:
    text = decoded(data)
    assert not any(0xD800 <= ord(c) <= 0xDFFF for c in text)
    assert len(codec._name(data).encode()) <= CONTACT_NAME_BYTES
    assert canonical_name(canonical_name(text)) == canonical_name(text)


@PROPERTY
@given(TRICKY)
def test_a_name_compares_as_canonical_text_shows_it(name: str) -> None:
    """ADR 0034: `name_key` starts with `canonical_name`, whatever `clean_received` says."""
    assert name_key(canonical_name(name)) == name_key(name)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Alice", "AIice"),
        ("Alice", "A1ice"),
        ("Alice", "ALICE"),
        ("Bob", "B0b"),
        ("Home", "Horne"),
        ("J\u00f6rg", "J\u04e7rg"),  # Cyrillic o with diaeresis, composed
        ("J\u00f6rg", "J\u043e\u0308rg"),  # Cyrillic o, then the diaeresis
        ("Ren\u00e9", "Ren\u0435\u0301"),  # Cyrillic e, then the acute
        ("Ren\u00e9", "Rene\u0301"),  # Latin e, then the acute
        ("K\u00e4the", "K\u04d3the"),  # Cyrillic a with diaeresis
        ("J\u00fcrgen", "J\u03cbrgen"),  # Greek upsilon with dialytika
        ("Christian", "\u03f9hristian"),  # Greek capital lunate sigma
        ("Lucas", "Lu\u03f2as"),  # Greek lunate sigma
        ("Rolf", "Rol\u017f"),  # long s
        ("Alice", "\uff21\uff4c\uff49\uff43\uff45"),  # fullwidth
        ("Alice", "\U0001d400\U0001d425\U0001d422\U0001d41c\U0001d41e"),  # mathematical bold
    ],
)
def test_names_that_read_alike_compare_equal(one: str, other: str) -> None:
    """ADR 0034: Unicode's skeleton (UTS #39) as it defines it, on the decomposed name, so that a
    letter with its marks compares as the Latin letter with the same marks, and before NFKC can
    turn a look-alike into another letter (the lunate sigma, the long s)."""
    assert name_key(one) == name_key(other)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Alice", "Alicia"),
        ("Bob", "Rob"),
        ("Ana", "Anna"),
        ("Bob", "Bob\u0301"),  # a mark that shows
        ("J\u00f6rg", "Jorg"),
        ("Oarl", "\u03f9arl"),  # the lunate sigma reads as C, not as o
        ("Alice 2", "Alice"),
    ],
)
def test_names_that_differ_stay_apart(one: str, other: str) -> None:
    assert name_key(one) != name_key(other)


def test_a_name_that_reorders_is_marked() -> None:
    """A direction embedding, override or isolate kept in a name (with `clean_received = false`)
    makes it count as taken; canonical text never holds one."""
    assert untrusted.reorders("\u202eecilA")
    assert untrusted.reorders("a\u2066b")
    assert not untrusted.reorders("\u200eשלום")  # noqa: RUF001 - a mark, not an override
    assert not any(untrusted.reorders(canonical_name(t)) for t in HOSTILE)


def test_each_entry_of_the_skeleton_table_reads_as_its_prototype() -> None:
    """ADR 0034: `name_key` compares every look-alike of the shipped table as what it reads as,
    between two letters, so that a mark has its base and no edge drops it. The digest below keeps
    the table as the tool wrote it; this keeps `name_key` to the table: a step before it that
    turns a look-alike into another letter (NFKC turned the long s into s) fails here."""
    differ = [
        f"U+{ord(source):04X}"
        for source, prototype in confusables.SKELETON.items()
        if name_key(f"a{source}a") != name_key(f"a{prototype}a")
    ]
    assert differ == []


# what tools/confusables.py printed when it wrote the table from confusables.txt 15.1.0, checked
# by its SHA-256: the digest of its entries, kept here so that an edited entry fails
SKELETON_DIGEST = "ded6e3bf9e9a7629f5762b9655045dd26b110da579ae77f780a64c2cae755e83"


def test_the_skeleton_table_is_the_one_the_tool_makes() -> None:
    """tools/confusables.py wrote it from confusables.txt 15.1.0, checked by its SHA-256: every
    entry whose prototype is ASCII letters and digits, also one whose source NFKC changes. Their
    digest is the one the tool printed, so an entry edited since fails, not only a malformed
    table."""
    assert confusables.UNICODE_VERSION == tool.VERSION == "15.1.0"
    assert confusables.SOURCE_SHA256 == tool.SHA256
    assert len(confusables.SKELETON) == 1454
    assert tool.digest(confusables.SKELETON) == SKELETON_DIGEST
    for source, prototype in confusables.SKELETON.items():
        assert prototype.isascii(), source
        assert prototype.isalnum(), source
        assert len(source) == 1, source
    assert confusables.SKELETON["I"] == confusables.SKELETON["1"] == "l"
    assert confusables.SKELETON["0"] == "O"
    assert confusables.SKELETON["m"] == "rn"
    assert confusables.SKELETON["\u017f"] == "f"  # the long s, which NFKC makes an s
    assert confusables.SKELETON["\u03f9"] == "C"  # the lunate sigma, which NFKC makes a sigma
    sample = (
        "0041 ;\t0391 ;\tMA\t# not a row of this direction\n0049 ;\t006C ;\tMA\t# I to l\n"
        "017F ;\t0066 ;\tMA\t# long s to f\n00BD ;\t0031 2044 0032 ;\tMA\t# not letters\n"
    )
    assert tool.table(sample) == {"I": "l", "\u017f": "f"}
    assert tool.module(confusables.SKELETON) == Path(confusables.__file__).read_text("utf-8")
