"""The printable sheet: dial face, gnomon template and notes.

Everything is laid out as simple shapes in millimetres on an A4 page, with y
growing downward. The SVG file and the terminal preview are both drawn from
these shapes.
"""

from __future__ import annotations

import calendar
import math
import textwrap
from dataclasses import dataclass
from datetime import date
from xml.sax.saxutils import escape

from .dial import Dial, equation_of_time

PAGE_WIDTH, PAGE_HEIGHT = 210, 297

CX, CY = 105, 111  # dial centre
R_OUTER = 87
RING = 11.5  # width of a ring of numerals; the hour lines end at the innermost ring
NUMERAL_SIZE = 6
R_HUB = 6  # hour lines start here so they don't merge into a blot
ARROW = 9

GNOMON_MAX_BASE = 55
GNOMON_MAX_HEIGHT = 64
GNOMON_X, GNOMON_Y = 18, 274  # the gnomon template's corner that goes on the dial centre
TAB = 8

TITLE_X, TITLE_Y = 18, 17  # the corner of the page the round dial leaves free
TITLE_ROOM = 80  # width for the title before it would reach the north arrow

NOTES_X, NOTES_Y = 84, 205
NOTES_WRAP = 59  # characters per line that fit beside the gnomon template

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
# The table of minutes to add: a row for each month, cut where the number changes.
# Four years in a row even out how leap years shift the calendar against the sun.
TABLE_YEARS = (2025, 2026, 2027, 2028)
TABLE_LABELS = 8.5  # width of the month names
TABLE_DAY = 3.26  # width of a day
TABLE_CAP = 2.6  # extra width at each end of a row, so a number fits a one-day cell there
TABLE_ROW = 3.5
TABLE_SCALE = 3.6  # height of the day scales above and below the rows


@dataclass(frozen=True)
class Line:
    x1: float
    y1: float
    x2: float
    y2: float
    width: float = 0.3
    dashed: bool = False
    fine: bool = False  # detail the terminal preview leaves out to stay legible


@dataclass(frozen=True)
class Circle:
    x: float
    y: float
    r: float
    width: float = 0.3
    filled: bool = False
    fine: bool = False


@dataclass(frozen=True)
class Polygon:
    points: tuple[tuple[float, float], ...]
    shade: bool = False  # a grey shadow lying under the rest, instead of solid black


@dataclass(frozen=True)
class Text:
    x: float
    y: float  # vertical middle of the text
    text: str
    size: float
    anchor: str = "middle"  # or "start"
    bold: bool = False


def format_place(dial: Dial) -> str:
    ns = "N" if dial.latitude >= 0 else "S"
    ew = "E" if dial.longitude >= 0 else "W"
    return f"{abs(dial.latitude):.2f}° {ns}, {abs(dial.longitude):.2f}° {ew}"


def format_offset(hours: float) -> str:
    h, m = divmod(round(abs(hours) * 60), 60)
    return f"UTC{'+' if hours >= 0 else '−'}{h}" + (f":{m:02d}" if m else "")


def format_signed(value: int) -> str:
    return "0" if value == 0 else f"{'+' if value > 0 else '−'}{abs(value)}"


def ring_shifts(dial: Dial) -> list[float]:
    """Hours each ring of numerals adds to the dial's clock, innermost ring first.

    A zone with summer time gets a second ring for it. It is the inner one
    because the summer sun is high and its shadows are short.
    """
    summer = dial.summer_hours
    # Numerals can only sit on the quarter-hour marks.
    if dial.utc_offset is not None and summer and summer * 4 % 1 == 0:
        return [summer, 0]
    return [0]


def reading_note(dial: Dial) -> str:
    """Say what time the dial shows."""
    if dial.utc_offset is None:
        return "Reads local solar time, not clock time."
    winter = format_offset(dial.utc_offset)
    if len(ring_shifts(dial)) > 1:
        summer = format_offset(dial.utc_offset + dial.summer_hours)
        return f"Inner numbers show summer time ({summer}), outer numbers winter time ({winter})."
    note = f"Reads clock time for {winter}."
    if dial.summer_hours is None:
        note += " Add the extra hour when summer time is in force."
    elif dial.summer_hours:
        note += f" Add {dial.summer_hours:g} h in summer time."
    return note


def minutes_to_add(dial: Dial, day: date) -> int:
    """Minutes the sheet's table gives for a date, to add to the dial's reading.

    They allow for the sun running fast or slow (the equation of time), which
    is the same to within a quarter of a minute on that date every year.
    """
    fast = [
        equation_of_time(date(year, day.month, day.day), dial.longitude)
        for year in TABLE_YEARS
        if (day.month, day.day) != (2, 29) or calendar.isleap(year)
    ]
    return round(-sum(fast) / len(fast))


def gnomon_size(dial: Dial) -> tuple[float, float]:
    """Base length and height of the gnomon triangle, sized to fit the sheet."""
    slope = math.tan(math.radians(dial.gnomon_angle))
    base = min(GNOMON_MAX_BASE, GNOMON_MAX_HEIGHT / slope)
    return base, base * slope


def _polar(r: float, angle: float) -> tuple[float, float]:
    a = math.radians(angle)
    return CX + r * math.sin(a), CY - r * math.cos(a)


def inner_radius(dial: Dial) -> float:
    """Radius of the innermost ring of numerals, where the hour lines end."""
    return R_OUTER - RING * len(ring_shifts(dial))


def _numerals(dial: Dial) -> list[Text]:
    inner = inner_radius(dial)
    angles = sorted(mark.angle for mark in dial.hour_marks)
    gap = math.radians(min(b - a for a, b in zip(angles, angles[1:])))
    # A two-digit numeral is about 1.1 em wide; shrink them where the midday lines are close.
    size = round(min(NUMERAL_SIZE, gap * (inner + RING / 2) / 1.3), 1)
    numerals = []
    for ring, shift in enumerate(ring_shifts(dial)):
        for mark in dial.marks:
            hour = mark.time + shift
            if hour == int(hour):
                x, y = _polar(inner + (ring + 0.5) * RING, mark.angle)
                numerals.append(Text(x, y, str(int(hour) % 24), size, bold=shift != 0))
    return numerals


def face_box(dial: Dial) -> tuple[float, float, float, float]:
    """Region of the page the dial face uses: left, top, right, bottom.

    It stops just below the lowest numeral, leaving out the empty part of the rings.
    """
    lowest = max(numeral.y for numeral in _numerals(dial))
    bottom = max(lowest, CY) + RING / 2 + 2  # down to the edge of that numeral's ring
    return CX - R_OUTER - 2, CY - R_OUTER - ARROW - 2, CX + R_OUTER + 2, bottom


def face_shapes(dial: Dial) -> list:
    rings = len(ring_shifts(dial))
    inner = inner_radius(dial)
    shapes: list = [Circle(CX, CY, R_OUTER, 0.5), Circle(CX, CY, 0.8, filled=True)]
    shapes += [Circle(CX, CY, inner + ring * RING, fine=ring > 0) for ring in range(rings)]
    for mark in dial.marks:
        quarter = round(mark.time * 4) % 4
        length = {0: inner - R_HUB, 2: 12}.get(quarter, 5)
        start, end = _polar(inner - length, mark.angle), _polar(inner, mark.angle)
        shapes.append(Line(*start, *end, 0.35 if quarter == 0 else 0.2, fine=quarter != 0))
    shapes += _numerals(dial)
    # Name the rings at the foot of the dial, unless the hour marks run all the way round.
    if rings > 1 and max(abs(mark.angle) for mark in dial.marks) < 160:
        for ring, label in enumerate(("summer time", "winter time")):
            shapes.append(Text(CX, CY + inner + (ring + 0.5) * RING, label, 3.2))

    base, _ = gnomon_size(dial)
    shapes += [
        Line(CX, CY, CX, CY - base, 1.2),
        Line(CX, CY - base, CX, CY - inner, 0.2, dashed=True),
        Polygon(
            (
                (CX, CY - R_OUTER - ARROW),
                (CX - 3, CY - R_OUTER - 2),
                (CX + 3, CY - R_OUTER - 2),
            )
        ),
        Text(CX + 5, CY - R_OUTER - 5, f"true {dial.pole}", 4, anchor="start"),
    ]
    return shapes


def gnomon_shapes(dial: Dial) -> list:
    base, height = gnomon_size(dial)
    x, y = GNOMON_X, GNOMON_Y
    return [
        Line(x, y, x + base, y - height, 0.4),
        Line(x + base, y - height, x + base, y + TAB, 0.4),
        Line(x + base, y + TAB, x, y + TAB, 0.4),
        Line(x, y + TAB, x, y, 0.4),
        Line(x, y, x + base, y, 0.2, dashed=True),
        Circle(x, y, 0.8, filled=True),
        Text(x, y + TAB + 4.5, f"Gnomon: {dial.gnomon_angle:.1f}° at the dot", 3, anchor="start"),
    ]


def table_cells(dial: Dial, month: int) -> list[tuple[int, int, int]]:
    """A month's row of the table: (first day, last day, minutes to add) for each cell."""
    leap_year = next(year for year in TABLE_YEARS if calendar.isleap(year))
    cells: list[tuple[int, int, int]] = []
    for day in range(1, calendar.monthrange(leap_year, month)[1] + 1):
        minutes = minutes_to_add(dial, date(leap_year, month, day))
        if cells and cells[-1][2] == minutes:
            cells[-1] = (cells[-1][0], day, minutes)
        else:
            cells.append((day, day, minutes))
    return cells


def table_shapes(dial: Dial, x: float, y: float) -> list:
    """The table of minutes to add, with its top left corner at (x, y)."""
    left = x + TABLE_LABELS
    first_day = left + TABLE_CAP

    def edge(day: int, last: int) -> float:
        """Where the cell of `day` ends, in a month of `last` days."""
        return first_day + day * TABLE_DAY + (TABLE_CAP if day == last else 0)

    shapes: list = []
    rows_top, rows_bottom = y + TABLE_SCALE, y + TABLE_SCALE + 12 * TABLE_ROW
    for day in range(1, 32):
        centre = first_day + (day - 0.5) * TABLE_DAY
        numbered = day == 1 or day % 5 == 0
        tick = 1.0 if numbered else 0.5
        shapes.append(Line(centre, rows_top - tick, centre, rows_top, 0.15))
        shapes.append(Line(centre, rows_bottom, centre, rows_bottom + tick, 0.15))
        if numbered:
            shapes.append(Text(centre, y + 1.3, str(day), 2.4))
            shapes.append(Text(centre, rows_bottom + TABLE_SCALE - 1.3, str(day), 2.4))
    for row, month in enumerate(MONTHS):
        top = rows_top + row * TABLE_ROW
        cells = table_cells(dial, row + 1)
        last = cells[-1][1]
        shapes.append(Text(x, top + TABLE_ROW / 2, month, 2.8, anchor="start"))
        for across in (top, top + TABLE_ROW):
            shapes.append(Line(left, across, edge(last, last), across, 0.15))
        shapes.append(Line(left, top, left, top + TABLE_ROW, 0.15))
        start = left
        for _, until, minutes in cells:
            end = edge(until, last)
            shapes.append(Line(end, top, end, top + TABLE_ROW, 0.15))
            shapes.append(Text((start + end) / 2, top + TABLE_ROW / 2, format_signed(minutes), 2.5))
            start = end
    return shapes


def notes_shapes(dial: Dial, name: str | None) -> list:
    title = name or "Horizontal sundial"
    # Bold capitals and lower case average about 0.6 em; a long title shrinks to stay clear.
    size = min(5, round(TITLE_ROOM / (0.6 * len(title)), 1))
    shapes: list = [
        Text(TITLE_X, TITLE_Y, title, size, anchor="start", bold=True),
        Text(TITLE_X, TITLE_Y + 6.5, format_place(dial), 3.2, anchor="start"),
    ]
    x, y = NOTES_X, NOTES_Y
    paragraphs = [
        reading_note(dial),
        f"Set the dial level with the arrow pointing true {dial.pole}. "
        "To aim it with your watch, run gnomon again with --aim.",
        "Back the gnomon with stiff card, cut it out, fold the tab and "
        "glue it upright on the thick line, dot on the centre.",
        "Minutes to add to the reading, by month and day:",
    ]
    for paragraph in paragraphs:
        for line in textwrap.wrap(paragraph, NOTES_WRAP):
            shapes.append(Text(x, y, line, 3.2, anchor="start"))
            y += 4.4
        y += 1.6
    return shapes + table_shapes(dial, x, y - 3)


def sheet_shapes(dial: Dial, name: str | None = None) -> list:
    return face_shapes(dial) + gnomon_shapes(dial) + notes_shapes(dial, name)


def to_svg(shapes: list, height: float = PAGE_HEIGHT) -> str:
    """Draw the shapes on a page as wide as the sheet and `height` mm tall."""
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{PAGE_WIDTH}mm" height="{height:g}mm" '
        f'viewBox="0 0 {PAGE_WIDTH} {height:g}">',
        f'<rect width="{PAGE_WIDTH}" height="{height:g}" fill="white"/>',
        '<g fill="none" stroke="black" stroke-linecap="round" stroke-linejoin="round" '
        'font-family="Helvetica, Arial, sans-serif">',
    ]
    for s in shapes:
        if isinstance(s, Line):
            dash = f' stroke-dasharray="{s.width * 6:.2f} {s.width * 6:.2f}"' if s.dashed else ""
            out.append(
                f'<line x1="{s.x1:.2f}" y1="{s.y1:.2f}" x2="{s.x2:.2f}" y2="{s.y2:.2f}" '
                f'stroke-width="{s.width}"{dash}/>'
            )
        elif isinstance(s, Circle):
            paint = 'fill="black" stroke="none"' if s.filled else f'stroke-width="{s.width}"'
            out.append(f'<circle cx="{s.x:.2f}" cy="{s.y:.2f}" r="{s.r:.2f}" {paint}/>')
        elif isinstance(s, Polygon):
            points = " ".join(f"{px:.2f},{py:.2f}" for px, py in s.points)
            fill = "#c4c4c4" if s.shade else "black"
            out.append(f'<polygon points="{points}" fill="{fill}" stroke="none"/>')
        elif isinstance(s, Text):
            weight = ' font-weight="bold"' if s.bold else ""
            # Shift from the text's middle to its baseline; viewers disagree on baseline attributes.
            out.append(
                f'<text x="{s.x:.2f}" y="{s.y + 0.35 * s.size:.2f}" font-size="{s.size}" '
                f'text-anchor="{s.anchor}"{weight} fill="black" stroke="none">{escape(s.text)}</text>'
            )
    out += ["</g>", "</svg>", ""]
    return "\n".join(out)
