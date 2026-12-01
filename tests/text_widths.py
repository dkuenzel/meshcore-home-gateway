"""The width of the dashboard's texts in Home Assistant's frontend, for its width checks (#195).

Roboto 2, the frontend's font: the advance widths of Regular and Bold at 10 px, computed from the
fonts' hmtx tables; a letter the tables lack counts as the widest they have. A data table of a
Markdown card is as wide as each column's widest unbreakable word, its cells' padding and its
borders; a line breaks at a space, a zero-width space, a soft hyphen (which then draws a hyphen)
and after a hyphen. Measured in Chromium (docs/platform-notes.md): a text field's label "Add by
key or contact link", 113.6 px (113.8 by this model); four German tables of *Settings*, 323, 318,
323 and 333 px (322.4, 317.0, 322.5 and 332.9 by this model). Standard library only: the Home
Assistant contract tests load this file by its path.
"""

from __future__ import annotations

import html
import re

# each group of _LETTERS has its widths, in px at 10 px, on the lines of _REGULAR and _BOLD with
# the same comment
_LETTERS = (
    " !\"#$%&'()*+,-./"  # space to /
    "0123456789:;<=>?"  # 0 to ?
    "@ABCDEFGHIJKLMNO"  # @ to O
    "PQRSTUVWXYZ"  # P to Z
    "abcdefghijklmnop"  # a to p
    "qrstuvwxyz"  # q to z
    "ÄÖÜäöüß\u2013—…„“”\u2018\u2019·"  # Ä to ·
)
_REGULAR = (
    "2.48 2.57 3.20 6.16 5.62 7.32 6.22 1.74 3.42 3.48 4.31 5.67 1.96 2.76 2.63 4.12 "  # space to /
    "5.62 5.62 5.62 5.62 5.62 5.62 5.62 5.62 5.62 5.62 2.42 2.11 5.08 5.49 5.22 4.72 "  # 0 to ?
    "8.98 6.52 6.23 6.51 6.56 5.68 5.53 6.81 7.13 2.72 5.52 6.27 5.38 8.73 7.13 6.88 "  # @ to O
    "6.31 6.88 6.16 5.93 5.97 6.48 6.36 8.87 6.27 6.01 5.99 "  # P to Z
    "5.44 5.61 5.23 5.64 5.30 3.47 5.61 5.51 2.43 2.39 5.07 2.43 8.76 5.52 5.70 5.61 "  # a to p
    "5.68 3.38 5.16 3.27 5.51 4.84 7.51 4.96 4.73 4.96 "  # q to z
    "6.52 6.88 6.48 5.44 5.70 5.51 5.95 6.56 7.81 6.69 3.44 3.54 3.57 2.00 2.00 2.61"  # Ä to ·
)
_BOLD = (
    "2.49 2.72 3.21 5.96 5.74 7.38 6.56 1.62 3.51 3.53 4.53 5.46 2.44 3.88 2.91 3.74 "  # space to /
    "5.74 5.74 5.74 5.74 5.74 5.74 5.74 5.74 5.74 5.74 2.82 2.62 5.09 5.72 5.17 4.98 "  # 0 to ?
    "8.95 6.73 6.38 6.54 6.50 5.62 5.48 6.81 7.07 2.92 5.59 6.35 5.42 8.76 7.06 6.90 "  # @ to O
    "6.45 6.90 6.38 6.15 6.19 6.58 6.54 8.75 6.35 6.18 6.06 "  # P to Z
    "5.36 5.63 5.21 5.63 5.41 3.58 5.71 5.60 2.65 2.60 5.34 2.65 8.66 5.60 5.65 5.63 "  # a to p
    "5.65 3.65 5.14 3.38 5.60 5.05 7.35 5.09 5.02 5.09 "  # q to z
    "6.73 6.90 6.58 5.36 5.65 5.60 6.31 6.32 7.63 7.40 4.03 4.06 4.09 2.34 2.29 3.01"  # Ä to ·
)
REGULAR = dict(zip(_LETTERS, map(float, _REGULAR.split()), strict=True))
BOLD = dict(zip(_LETTERS, map(float, _BOLD.split()), strict=True))
WIDEST = max(*REGULAR.values(), *BOLD.values())
TEXT = 14  # px, a Markdown card's text; a text field's label is 10 px
CELL_PADDING = 7.0  # px each side of a data table's cell: .5em
CODE_LETTER, CODE_PADDING = 7.2, 9.6  # px: a letter of <code> (12 px, monospace), its padding
TABLE_ROOM = 310  # px, a card's text column on a 360x800 phone
SOFT_HYPHEN = "\u00ad"
_BREAKS = re.compile(r"[ \t\n\u200b]+")
_PARTS = re.compile(r"(<code>.*?</code>|<b>.*?</b>|<strong>.*?</strong>)", re.DOTALL)


def text_px(text: str, size: float = 10, *, bold: bool = False) -> float:
    """The width of a text on one line, in px at `size` px."""
    widths = BOLD if bold else REGULAR
    return sum(widths.get(c, WIDEST) for c in text) * size / 10


def words(cell: str, *, header: bool = False) -> list[float]:
    """The widths of the pieces a cell's text breaks into, in px at 14 px."""
    return [width for _, width in pieces(cell, header=header)]


def pieces(cell: str, *, header: bool = False) -> list[tuple[str, float]]:
    """The pieces a cell's text breaks into, each with its width in px at 14 px."""
    found = []
    for part in _PARTS.split(cell):
        code = part.startswith("<code>")
        bold = header or part.startswith(("<b>", "<strong>"))
        text = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<br\s*/?>", " ", part)))
        for word in _BREAKS.split(text):
            if code:
                found.append((word, len(word) * CODE_LETTER + CODE_PADDING if word else 0.0))
                continue
            split = re.split(rf"{SOFT_HYPHEN}|(?<=-)(?=\w)", word)
            for i, piece in enumerate(split):
                drawn = piece + ("-" if i < len(split) - 1 and not piece.endswith("-") else "")
                found.append((drawn, text_px(drawn, TEXT, bold=bold)))
    return found


def widest(table: str) -> list[tuple[str, float]]:
    """Each column's widest piece of a data table, with its width in px at 14 px."""
    columns: dict[int, tuple[str, float]] = {}
    for row in re.findall(r"<tr>(.*?)</tr>", table, re.DOTALL):
        cells = re.findall(r"<(t[hd])[^>]*>(.*?)</t[hd]>", row, re.DOTALL)
        for i, (kind, cell) in enumerate(cells):
            for piece in pieces(cell, header=kind == "th"):
                if piece[1] > columns.get(i, ("", 0.0))[1]:
                    columns[i] = piece
    return [columns[i] for i in sorted(columns)]


def table_px(table: str) -> float:
    """The narrowest a data table of a Markdown card can be: each column as wide as its widest
    piece and its cells' padding, and the borders between and around them."""
    columns = widest(table)
    return sum(width + 2 * CELL_PADDING for _, width in columns) + len(columns) + 1


def data_tables(output: str) -> list[str]:
    """The data tables of a card's output: not the tables of layout (role="presentation")."""
    return re.findall(r"<table>.*?</table>", output, re.DOTALL)
