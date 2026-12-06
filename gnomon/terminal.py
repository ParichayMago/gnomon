"""Draw sheet shapes in the terminal with braille characters."""

from __future__ import annotations

import math

from .sheet import Circle, Line, Polygon, Text

PICTURE_MAX_COLUMNS = 72
PICTURE_MIN_ROWS = 12  # smaller than this the numerals collide; let a tiny window scroll

# Bit for each dot of a braille cell, indexed [row][column].
_DOT_BITS = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))


class _Canvas:
    """A grid of character cells, each 2 dots wide and 4 dots tall."""

    def __init__(self, columns: int, rows: int):
        self.columns, self.rows = columns, rows
        self.cells = [[0] * columns for _ in range(rows)]
        self.text: dict[tuple[int, int], str] = {}

    def dot(self, x: float, y: float) -> None:
        px, py = math.floor(x), math.floor(y)
        if 0 <= px < self.columns * 2 and 0 <= py < self.rows * 4:
            self.cells[py // 4][px // 2] |= _DOT_BITS[py % 4][px % 2]

    def line(self, x1: float, y1: float, x2: float, y2: float, dashed: bool = False) -> None:
        steps = max(1, math.ceil(max(abs(x2 - x1), abs(y2 - y1))))
        for i in range(steps + 1):
            if not dashed or i // 2 % 2 == 0:
                self.dot(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps)

    def circle(self, x: float, y: float, r: float) -> None:
        steps = max(1, math.ceil(2 * math.pi * r * 1.5))
        for i in range(steps):
            a = 2 * math.pi * i / steps
            self.dot(x + r * math.cos(a), y + r * math.sin(a))

    def shade(self, points: list[tuple[float, float]]) -> None:
        """Stipple the inside of a polygon, thinly enough that lines still show through."""
        edges = list(zip(points, points[1:] + points[:1]))
        for py in range(0, self.rows * 4, 2):
            y = py + 0.5
            crossings = sorted(
                x1 + (x2 - x1) * (y - y1) / (y2 - y1)
                for (x1, y1), (x2, y2) in edges
                if (y1 <= y) != (y2 <= y)
            )
            for start, end in zip(crossings[::2], crossings[1::2]):
                first = max(0, math.ceil(start - 0.5))
                for px in range(first, min(self.columns * 2, math.ceil(end - 0.5))):
                    if (px + py // 2) % 2 == 0:
                        self.dot(px, py)

    def write(self, x: float, y: float, text: str, centred: bool, yields: bool = False) -> None:
        row = math.floor(y) // 4
        column = math.floor(x) // 2 - (len(text) // 2 if centred else 0)
        # Right up against other text two numerals would read as one. Text that yields
        # steps a cell away from it, where that leaves it clear on both sides.
        before, after = (row, column - 1) in self.text, (row, column + len(text)) in self.text
        if yields and before != after:
            moved = column + (1 if before else -1)
            beyond = moved + len(text) if before else moved - 1
            if (row, beyond) not in self.text and 0 <= moved <= self.columns - len(text):
                column = moved
        for i, char in enumerate(text):
            if 0 <= row < self.rows and 0 <= column + i < self.columns:
                self.text[row, column + i] = char

    def render(self) -> list[str]:
        lines = []
        for r, row in enumerate(self.cells):
            chars = (
                self.text.get((r, c)) or (chr(0x2800 + bits) if bits else " ")
                for c, bits in enumerate(row)
            )
            lines.append("".join(chars).rstrip())
        return lines


def preview(
    shapes: list, box: tuple[float, float, float, float], max_columns: int, max_rows: int
) -> list[str]:
    """Render the part of the sheet inside `box` (left, top, right, bottom in mm).

    The picture is as large as fits in `max_columns` by `max_rows` characters.
    """
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    scale = min(2 * max_columns / width, 4 * max_rows / height)  # dots per millimetre
    canvas = _Canvas(
        min(max_columns, math.ceil(width * scale / 2)), min(max_rows, math.ceil(height * scale / 4))
    )

    def at(x: float, y: float) -> tuple[float, float]:
        return (x - left) * scale, (y - top) * scale

    for s in shapes:
        if getattr(s, "fine", False):
            continue
        if isinstance(s, Line):
            canvas.line(*at(s.x1, s.y1), *at(s.x2, s.y2), s.dashed)
        elif isinstance(s, Circle):
            canvas.circle(*at(s.x, s.y), s.r * scale)
        elif isinstance(s, Polygon):
            corners = [at(x, y) for x, y in s.points]
            if s.shade:
                canvas.shade(corners)
            for (x1, y1), (x2, y2) in zip(corners, corners[1:] + corners[:1]):
                canvas.line(x1, y1, x2, y2)
        elif isinstance(s, Text):
            canvas.write(*at(s.x, s.y), s.text, s.anchor == "middle", s.yields)
    return canvas.render()
