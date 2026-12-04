"""Text the gateway did not write: names and texts from the mesh, texts and contact links from the
bus (ADR 0034). Every rule for such text lives here, and sinks take it only through this module.

`canonical_text` and `canonical_name` bound the repertoire where text enters the core (with
`[messages] clean_received`) and where the gateway sends or writes it (always): no control, escape
or direction character, no hidden run of tags, and at most one character that draws as nothing
between two visible ones. Emoji sequences, every script with its marks and right-to-left letters
stay. Neither normalises: a text keeps the code points that came. `shown` is a line for a
terminal, a label or a CSV cell, `csv_cell` adds the formula guard, and `decoded` turns bytes from
the radio into text without a sequence a sender cut at the end.

The tables name the Unicode version they were written from; Python's `unicodedata` is used only
for general categories, which do not change for assigned characters.
"""

from __future__ import annotations

import codecs
import re
import unicodedata
from typing import Final

UNICODE_VERSION: Final = "15.1.0"  # the tables below; Unified_Ideograph from 16.0 (see there)
MARK_CAP: Final = 30  # combining marks after one base: UAX #15's stream-safe bound (§13)


def _chars(*spans: tuple[int, int]) -> frozenset[str]:
    return frozenset(chr(c) for first, last in spans for c in range(first, last + 1))


# vertical tab, form feed, next line, line and paragraph separator: a line feed (a space in a name)
LINE_BREAKS: Final = frozenset("\x0b\x0c\x85\u2028\u2029")
# the zero-width non-joiner and joiner: kept between two characters that are not spaces
KEPT_JOINERS: Final = frozenset("\u200c\u200d")
# left-to-right, right-to-left and Arabic letter mark: one may stand at an edge (#198)
DIRECTION_MARKS: Final = frozenset("\u200e\u200f\u061c")
# the nine explicit direction formatting characters (UAX #9): embeddings, overrides, isolates
DIRECTION_FORMATTING: Final = _chars((0x202A, 0x202E), (0x2066, 0x2069))
# what canonical text never holds: C0 controls but the line feed, DEL, C1 controls, the line breaks
# above (made line feeds), the nine explicit direction formatting characters (UAX #9; Trojan
# Source, CVE-2021-42574), the byte order mark, the interlinear annotation characters, and the
# default-ignorable code points that are unassigned in 15.1.0 (DerivedCoreProperties.txt)
DROPPED: Final = (
    _chars((0x00, 0x09), (0x0B, 0x1F), (0x7F, 0x9F))
    | _chars((0x202A, 0x202E), (0x2066, 0x2069), (0xFEFF, 0xFEFF), (0xFFF9, 0xFFFB))
    | _chars((0x2065, 0x2065), (0xFFF0, 0xFFF8), (0xE0000, 0xE0000), (0xE0002, 0xE001F))
    | _chars((0xE0080, 0xE00FF), (0xE01F0, 0xE0FFF))
)
# the spaces (Zs) and the braille pattern blank, which draws as one: a run of them is one
SPACES: Final = _chars(
    (0x0020, 0x0020),
    (0x00A0, 0x00A0),
    (0x1680, 0x1680),
    (0x2000, 0x200A),
    (0x202F, 0x202F),
    (0x205F, 0x205F),
    (0x2800, 0x2800),
    (0x3000, 0x3000),
)
# the general categories a terminal may obey: controls (escapes, line feeds, tabs), format
# characters (direction overrides, tags) and the line and paragraph separators. A line of the
# command line shows each as a space, its JSON writes each as a \u escape (`cli.common`); both
# keep those of `kept_in_line`
LINE_UNSAFE: Final = frozenset({"Cc", "Cf", "Zl", "Zp"})
# variation selectors 1 to 16 and the Mongolian free variation selectors: one after a visible base
VARIATION_SELECTORS: Final = _chars((0xFE00, 0xFE0F), (0x180B, 0x180D), (0x180F, 0x180F))
# variation selectors 17 to 256: one, only right after a unified ideograph
IDEOGRAPHIC_SELECTORS: Final = _chars((0xE0100, 0xE01EF))
# Unified_Ideograph=Yes, Unicode 16.0 (PropList.txt), written out
_IDEOGRAPHS: Final = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xFA0E, 0xFA0F),
    (0xFA11, 0xFA11),
    (0xFA13, 0xFA14),
    (0xFA1F, 0xFA1F),
    (0xFA21, 0xFA21),
    (0xFA23, 0xFA24),
    (0xFA27, 0xFA29),
    (0x20000, 0x2A6DF),
    (0x2A700, 0x2B739),
    (0x2B740, 0x2B81D),
    (0x2B820, 0x2CEA1),
    (0x2CEB0, 0x2EBE0),
    (0x2EBF0, 0x2EE5D),
    (0x30000, 0x3134A),
    (0x31350, 0x323AF),
)
# what draws as nothing and canonical text keeps only between two visible characters, one in a
# row: the default-ignorable format characters (soft hyphen, Arabic letter mark, Mongolian vowel
# separator, zero-width space, joiners, direction marks, word joiner, invisible operators, the
# deprecated format characters, the shorthand format controls, the musical beam, tie, slur and
# phrase controls), the grapheme joiner, the Khmer inherent vowels and the Hangul fillers
BOUNDED: Final = _chars(
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180E, 0x180E),
    (0x200B, 0x200F),
    (0x2060, 0x2064),
    (0x206A, 0x206F),
    (0x3164, 0x3164),
    (0xFFA0, 0xFFA0),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
)
# Unicode's Default_Ignorable_Code_Point (DerivedCoreProperties.txt, 15.1.0): drawn as nothing,
# whatever their category. Names compare without them (`core.contacts.name_key`, SEC-007, #89).
INVISIBLE: Final = _chars(
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
# what a copied key, link or card may carry and none holds (`protocol.links`, the dashboard's
# macro m()): the soft hyphen, the Arabic letter mark, the zero-width space (the dashboard's breaks
# in long words), the direction marks, embeddings, overrides and isolates, the word joiner and the
# invisible operators, the byte order mark
COPY_INVISIBLE: Final = "".join(
    sorted(
        _chars(
            (0x00AD, 0x00AD),
            (0x061C, 0x061C),
            (0x200B, 0x200B),
            (0x200E, 0x200F),
            (0x202A, 0x202E),
            (0x2060, 0x2064),
            (0x2066, 0x2069),
            (0xFEFF, 0xFEFF),
        )
    )
)
_TAG = "\U000e0000-\U000e007f"
# the three subdivision flags of RGI emoji (emoji-sequences.txt 15.1): England, Scotland, Wales.
# Any other run of tags is dropped with its cancel tag: a free run hides text from people.
_FLAG = re.compile(
    "\U0001f3f4\U000e0067\U000e0062"
    "(?:\U000e0065\U000e006e\U000e0067|\U000e0073\U000e0063\U000e0074|\U000e0077\U000e006c\U000e0073)"
    "\U000e007f"
)
_TAGS = re.compile(f"[{_TAG}]+")
_LINE_BREAKS = str.maketrans(dict.fromkeys(LINE_BREAKS, "\n"))
_DROP = str.maketrans(dict.fromkeys(DROPPED))
_SPACE_CLASS = "".join(sorted(SPACES))
_SPACE_RUN = re.compile(f"([{_SPACE_CLASS}])[{_SPACE_CLASS}]+")
_SPACE_RUN_PLAIN = re.compile(" {2,}")
_AROUND_LINE_FEED = re.compile(f"[{_SPACE_CLASS}]*\n[{_SPACE_CLASS}]*")
_EDGES = _SPACE_CLASS + "\n"
_MARKS = frozenset({"Mn", "Mc", "Me"})
_SHOWN_AS_SPACE = LINE_UNSAFE | {"Zs"}  # `shown` makes single spaces of the spaces too


def canonical_text(text: str) -> str:
    """A text as the gateway publishes, keeps and sends it: line breaks as line feeds, without
    `DROPPED`, tags only in a valid subdivision flag, a run of spaces as its first, none at an
    edge of a line, at most `MARK_CAP` marks after a base, one variation selector after a visible
    base, and a character of `BOUNDED` only alone between two visible characters, or a direction
    mark alone at an edge or beside a space. Idempotent, never longer."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = _flags_only(text.translate(_LINE_BREAKS).translate(_DROP))
    return _spaced(_bounded(_spaced(text)))


def canonical_name(name: str) -> str:
    """`canonical_text` on one line: line breaks as spaces, a run of spaces as one, none at
    either end. Possibly empty."""
    return _spaced(canonical_text(name).replace("\n", " "))


def shown(text: str) -> str:
    """A line for a terminal, a label or a CSV cell: `canonical_name`, then each control, format
    or separator character left a space, except a joiner inside a sequence and the tags of a
    valid subdivision flag; single spaces."""
    line = canonical_name(text)
    kept = kept_in_line(line)
    plain = "".join(
        ch if i in kept or unicodedata.category(ch) not in _SHOWN_AS_SPACE else " "
        for i, ch in enumerate(line)
    )
    return _SPACE_RUN_PLAIN.sub(" ", plain).strip(" ")


def kept_in_line(text: str) -> frozenset[int]:
    """The places of the format characters a line shows as they are: a joiner between two
    characters that are not spaces or format characters, and the tags of a valid subdivision
    flag."""
    kept = {i for match in _FLAG.finditer(text) for i in range(match.start() + 1, match.end())}
    for i, ch in enumerate(text):
        if ch in KEPT_JOINERS and 0 < i < len(text) - 1:
            before, after = text[i - 1], text[i + 1]
            if not _blank(before) and not _blank(after):
                kept.add(i)
    return frozenset(kept)


def csv_cell(text: str) -> str:
    """`shown`, behind a ' when a spreadsheet would take it for a formula: its first character,
    after NFKC, is =, +, - or @ (CSV injection; a fullwidth equals sign, U+FF1D, counts)."""
    cell = shown(text)
    first = unicodedata.normalize("NFKC", cell[:1])[:1]
    return f"'{cell}" if first and first in "=+-@" else cell


def reorders(name: str) -> bool:
    """Whether a name holds a direction embedding, override or isolate, so that a screen may show
    its letters in another order than they are stored and compared: such a name counts as taken,
    whatever its letters (ADR 0034). Only a name kept as it came holds one."""
    return not DIRECTION_FORMATTING.isdisjoint(name)


def decoded(data: bytes) -> str:
    """Bytes from the radio as text: U+FFFD for what is not UTF-8, but nothing for a sequence that
    a sender cut at the end, as one that cuts a name to its bytes does."""
    return codecs.getincrementaldecoder("utf-8")(errors="replace").decode(data, final=False)


def _flags_only(text: str) -> str:
    """The text with tags only in a valid subdivision flag: any other run is dropped whole,
    with its cancel tag; the black flag before it stays."""
    if not _TAGS.search(text):
        return text
    parts, start = [], 0
    for match in _FLAG.finditer(text):
        parts += [_TAGS.sub("", text[start : match.start()]), match.group()]
        start = match.end()
    return "".join([*parts, _TAGS.sub("", text[start:])])


def _spaced(text: str) -> str:
    """A run of spaces as its first, none around a line feed or at either end."""
    return _AROUND_LINE_FEED.sub("\n", _SPACE_RUN.sub(r"\1", text)).strip(_EDGES)


def _bounded(text: str) -> str:
    """The characters that draw as nothing, bounded: see `canonical_text`."""
    kept: list[str] = []
    before = (
        "edge"  # what the last kept character is: edge, space, base, mark, selector, tag, bounded
    )
    marks, selected = 0, False
    for i, ch in enumerate(text):
        if ch == "\n" or ch in SPACES:
            kept.append(ch)
            before, marks, selected = ("edge" if ch == "\n" else "space"), 0, False
        elif "\U000e0000" <= ch <= "\U000e007f":  # left only in a valid flag
            kept.append(ch)
            before = "tag"
        elif ch in VARIATION_SELECTORS or ch in IDEOGRAPHIC_SELECTORS:
            fits = before in ("base", "mark") if ch in VARIATION_SELECTORS else _ideograph(kept)
            if fits and not selected:
                kept.append(ch)
                before, selected = "selector", True
        elif ch in BOUNDED:
            visible = before in ("base", "mark", "selector", "tag")
            after = text[i + 1] if i + 1 < len(text) else "\n"
            between = visible and _visible(after)
            # #198: a direction mark may stand alone at an edge of a line or beside a space
            edge = before in ("edge", "space") or after == "\n" or after in SPACES
            if before != "bounded" and (between or (ch in DIRECTION_MARKS and edge)):
                kept.append(ch)
                before = "bounded"
        elif unicodedata.category(ch) in _MARKS:
            if marks < MARK_CAP:
                kept.append(ch)
                before, marks = "mark", marks + 1
        else:
            kept.append(ch)
            before, marks, selected = "base", 0, False
    return "".join(kept)


def _visible(ch: str) -> bool:
    """Whether a character after one that draws as nothing is a visible base."""
    return not (
        ch == "\n"
        or ch in SPACES
        or ch in BOUNDED
        or ch in VARIATION_SELECTORS
        or ch in IDEOGRAPHIC_SELECTORS
        or "\U000e0000" <= ch <= "\U000e007f"
        or unicodedata.category(ch) in _MARKS
    )


def _ideograph(kept: list[str]) -> bool:
    if not kept:
        return False
    code = ord(kept[-1])
    return any(first <= code <= last for first, last in _IDEOGRAPHS)


def _blank(ch: str) -> bool:
    return ch in SPACES or unicodedata.category(ch) in LINE_UNSAFE
