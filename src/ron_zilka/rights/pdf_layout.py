"""Text blocks from the municipality's Hebrew rights PDFs, in reading order.

The PDFs store each Hebrew run in visual (left-to-right) order and draw no space glyphs, so
words are rebuilt from glyph gaps and lines are converted back to logical order here. Every
table cell is a filled rectangle; text outside any rectangle (page headers and notes that
spill onto the next page) becomes an unframed block.
"""

import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import pdfplumber

_HEBREW = re.compile(r"[\u0590-\u05ff]")
# Runs that keep their left-to-right order inside a right-to-left line.
_LTR_RUN = re.compile(r"%?[0-9A-Za-z](?:[0-9A-Za-z./:,\-]*[0-9A-Za-z])?")
_MIRROR = str.maketrans("()[]{}<>", ")(][}{><")
_JUNK_LINES = ("Check Point Threat Extraction",)

WORD_GAP_PT = 1.2
LINE_TOLERANCE_PT = 2.5
LOOSE_BLOCK_GAP_PT = 8.0
MAX_CELL_WIDTH_PT = 560.0
MIN_CELL_HEIGHT_PT = 6.0

Char = dict[str, Any]


@dataclass(frozen=True)
class Block:
    page: int
    top: float
    bottom: float
    x0: float
    x1: float
    lines: tuple[str, ...]
    shaded: bool = False
    framed: bool = True

    @property
    def text(self) -> str:
        return " ".join(line for line in self.lines if line)

    @property
    def paragraph(self) -> str:
        return "\n".join(line for line in self.lines if line)


def visual_to_logical(visual: str) -> str:
    """Reverse a visually ordered line, keeping numbers and Latin words left-to-right."""
    if not _HEBREW.search(visual):
        return visual
    reversed_line = _LTR_RUN.sub(lambda match: match.group(0)[::-1], visual[::-1])
    return reversed_line.translate(_MIRROR)


def _line_text(chars: Iterable[Char]) -> str:
    parts: list[str] = []
    previous: Char | None = None
    for char in sorted(chars, key=lambda c: c["x0"]):
        if previous is not None and char["x0"] - previous["x1"] > WORD_GAP_PT:
            parts.append(" ")
        parts.append(char["text"])
        previous = char
    return re.sub(r"\s+", " ", visual_to_logical("".join(parts))).strip()


def _group_lines(chars: Sequence[Char]) -> list[list[Char]]:
    lines: list[list[Char]] = []
    for char in sorted(chars, key=lambda c: c["top"]):
        if lines and abs(lines[-1][0]["top"] - char["top"]) < LINE_TOLERANCE_PT:
            lines[-1].append(char)
        else:
            lines.append([char])
    return lines


def _is_text(char: Char) -> bool:
    text = char.get("text", "")
    return bool(text.strip()) and not ("\x80" <= text <= "\x9f")


def _is_shaded(rect: dict[str, Any]) -> bool:
    color = rect.get("non_stroking_color")
    return color is not None and tuple(color) != (1.0, 1.0, 1.0) and tuple(color) != (1,)


def _area(rect: dict[str, Any]) -> float:
    return float((rect["x1"] - rect["x0"]) * (rect["bottom"] - rect["top"]))


def _framed_blocks(
    page_number: int, rects: list[dict[str, Any]], chars: list[Char]
) -> tuple[list[Block], list[Char]]:
    buckets: dict[int, list[Char]] = {}
    loose: list[Char] = []
    for char in chars:
        cx = (char["x0"] + char["x1"]) / 2
        cy = (char["top"] + char["bottom"]) / 2
        containing = [
            index
            for index, rect in enumerate(rects)
            if rect["x0"] <= cx <= rect["x1"] and rect["top"] <= cy <= rect["bottom"]
        ]
        if not containing:
            loose.append(char)
            continue
        smallest = min(containing, key=lambda i: _area(rects[i]))
        buckets.setdefault(smallest, []).append(char)
    blocks = []
    for index, cell_chars in buckets.items():
        rect = rects[index]
        lines = tuple(_line_text(line) for line in _group_lines(cell_chars))
        blocks.append(
            Block(
                page=page_number,
                top=rect["top"],
                bottom=rect["bottom"],
                x0=rect["x0"],
                x1=rect["x1"],
                lines=lines,
                shaded=_is_shaded(rect),
            )
        )
    return blocks, loose


def _loose_blocks(page_number: int, chars: list[Char]) -> list[Block]:
    blocks: list[Block] = []
    group: list[tuple[list[Char], str]] = []

    def flush() -> None:
        if not group:
            return
        all_chars = [char for line, _ in group for char in line]
        blocks.append(
            Block(
                page=page_number,
                top=min(c["top"] for c in all_chars),
                bottom=max(c["bottom"] for c in all_chars),
                x0=min(c["x0"] for c in all_chars),
                x1=max(c["x1"] for c in all_chars),
                lines=tuple(text for _, text in group),
                framed=False,
            )
        )
        group.clear()

    for line in _group_lines(chars):
        text = _line_text(line)
        if not text or text.startswith(_JUNK_LINES):
            continue
        top = min(c["top"] for c in line)
        if group and top - max(c["bottom"] for c in group[-1][0]) > LOOSE_BLOCK_GAP_PT:
            flush()
        group.append((line, text))
    flush()
    return blocks


def read_blocks(pdf_bytes: bytes) -> list[Block]:
    """All text blocks of the document, ordered by page, row, then right to left."""
    blocks: list[Block] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page_number, page in enumerate(pdf.pages):
            rects = [
                rect
                for rect in page.rects
                if rect["x1"] - rect["x0"] <= MAX_CELL_WIDTH_PT
                and rect["bottom"] - rect["top"] >= MIN_CELL_HEIGHT_PT
                and rect["top"] >= 0
            ]
            chars = [char for char in page.chars if _is_text(char)]
            framed, loose = _framed_blocks(page_number, rects, chars)
            page_blocks = [block for block in framed if block.text]
            page_blocks.extend(_loose_blocks(page_number, loose))
            page_blocks.sort(key=lambda b: (round(b.top), -b.x1))
            blocks.extend(page_blocks)
    return blocks
