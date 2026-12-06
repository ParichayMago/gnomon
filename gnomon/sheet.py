"""The printable sheets: the dial face with its notes, and the gnomon to cut out.

Everything is laid out as simple shapes in millimetres on an A4 page, with y
growing downward. The PDF and SVG files and the terminal preview are all drawn
from these shapes.
"""

from __future__ import annotations

import calendar
import math
import textwrap
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
from xml.sax.saxutils import escape

from .dial import Dial, compass_point, equation_of_time, shortest_shadow

PAGE_WIDTH, PAGE_HEIGHT = 210, 297

CX, CY = 105, 111  # centre of a flat dial
R_OUTER = 87
RING = 11.5  # width of a ring of numerals; the hour lines end at the innermost ring
NUMERAL_SIZE = 6
R_HUB = 6  # hour lines start here so they don't merge into a blot
ARROW = 9

# A wall dial's face is a frame, not a circle: left, top, right and bottom of its outer
# edge. It fills the sheet between the title and the notes, as wide as the round dial.
FRAME = (CX - R_OUTER, 33, CX + R_OUTER, CY + R_OUTER + 1)
FRAME_MARGIN = 10  # the centre of a wall dial stays this far inside the numerals
MIN_LINE = 30  # and so far from them that no hour line is shorter than this
LINE_GAP = 1.5  # a wall dial's half and quarter hour lines start where they are this far apart
# Where a gnomon is too short for its shadow to reach the numerals, the hours are
# numbered again along their lines, where the shortest shadow of the year ends,
# if that is at least this far short of the numerals.
MIN_HOP = 15

# A flat dial's gnomon is cut from the sheet of steps, where it has this much room.
GNOMON_MAX_BASE = 55
GNOMON_MAX_HEIGHT = 64
# A wall dial's has a sheet to itself: below the title, above its label, inside the margins.
GNOMON_TOP = 30
GNOMON_BOTTOM = PAGE_HEIGHT - 18
GNOMON_WIDTH = PAGE_WIDTH - 24
GNOMON_CLEAR = 3  # how far short of the numerals the longest gnomon stops
# The gnomon stands on two feet, one folded out to each side. They are glued onto the
# face, so they are kept narrow: wider, and they would hide the hour lines nearest noon.
FOOT = 5
PROP_WIDTH, PROP_HEIGHT = 50, 25  # the piece that holds the gnomon square while its glue sets
PROP_MAX = 1.8  # times that size is the most there is room for
PAPER_GNOMON = 80  # a gnomon longer than this is too limp in paper
MARGIN = 18  # left edge of what is on a sheet

CHECK = 50  # side of the square that shows whether a sheet was printed true
CHECK_Y = 214  # on the dial's sheet it is in the corner beside the notes
CHECK_WRAP = 38

PARTS_Y = 36  # top of the pieces to cut out, on the gnomon's sheet
PARTS_WRAP = 100  # characters per line across that sheet
STEPS_X = 118  # the steps for putting them together are to the right of the pieces
STEPS_INDENT = 5
STEPS_WRAP = 40

TITLE_X, TITLE_Y = MARGIN, 17  # the corner of the page the round dial leaves free
TITLE_ROOM = 80  # width for the title before it would reach the north arrow

NOTES_X, NOTES_Y = 84, 205
NOTES_WRAP = 59  # characters per line that fit beside the check square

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
    yields: bool = False  # in the terminal preview, makes room rather than touch other text


@dataclass(frozen=True)
class Window:
    """Part of a drawing, enlarged, seen through a rectangle of the page.

    The shapes are drawn `scale` times their size, lines and letters too, with
    their point `corner` at the top left corner of the rectangle, and only what
    falls inside the rectangle shows. Only a PDF can hold one.
    """

    left: float
    top: float
    right: float
    bottom: float
    scale: float
    corner: tuple[float, float]
    shapes: tuple

    def on_page(self, x: float, y: float) -> tuple[float, float]:
        """Where a point of the drawing comes on the page, shown or not."""
        return (
            self.left + (x - self.corner[0]) * self.scale,
            self.top + (y - self.corner[1]) * self.scale,
        )


def format_place(dial: Dial) -> str:
    ns = "N" if dial.latitude >= 0 else "S"
    ew = "E" if dial.longitude >= 0 else "W"
    return f"{abs(dial.latitude):.2f}° {ns}, {abs(dial.longitude):.2f}° {ew}"


def format_wall(dial: Dial) -> str:
    return f"wall facing {dial.wall:g}° ({compass_point(dial.wall)})"


def format_site(dial: Dial) -> str:
    """The place, and the wall if the dial is for one."""
    place = format_place(dial)
    return place if dial.wall is None else f"{place}, {format_wall(dial)}"


def format_offset(hours: float) -> str:
    h, m = divmod(round(abs(hours) * 60), 60)
    return f"UTC{'+' if hours >= 0 else '−'}{h}" + (f":{m:02d}" if m else "")


def format_signed(value: int) -> str:
    return "0" if value == 0 else f"{'+' if value > 0 else '−'}{abs(value)}"


def ring_shifts(dial: Dial) -> list[float]:
    """Hours each ring of numerals adds to the dial's clock, innermost ring first.

    A zone with summer time gets a second ring for it. On a flat dial it is the
    inner one, because the summer sun is high and its shadows are short. On a
    wall it is the outer one: there the high summer sun rakes down the wall and
    its shadows are the long ones.
    """
    summer = dial.summer_hours
    # Numerals can only sit on the quarter-hour marks.
    if dial.utc_offset is not None and summer and summer * 4 % 1 == 0:
        return [summer, 0] if dial.wall is None else [0, summer]
    return [0]


def ring_name(dial: Dial, shift: float) -> str:
    """What to call the ring that adds `shift` hours, on a dial with two rings of numerals."""
    place = "outer" if ring_shifts(dial).index(shift) else "inner"
    return f"bold {place}" if shift else place


def reading_note(dial: Dial) -> str:
    """Say what time the dial shows."""
    if dial.utc_offset is None:
        return "Reads local solar time, not clock time."
    winter = format_offset(dial.utc_offset)
    rings = ring_shifts(dial)
    if len(rings) > 1:
        summer = format_offset(dial.utc_offset + dial.summer_hours)
        inner, outer = (
            f"summer time ({summer})" if shift else f"winter time ({winter})" for shift in rings
        )
        return f"Inner numbers show {inner}, outer numbers {outer}."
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


def small_gnomon_base(dial: Dial) -> float:
    """Base length of a gnomon that fits beside the steps for making it."""
    slope = math.tan(math.radians(dial.gnomon_angle))
    return min(GNOMON_MAX_BASE, GNOMON_MAX_HEIGHT / slope)


def gnomon_size(dial: Dial) -> tuple[float, float]:
    """Base length and height of the gnomon triangle, for a dial on one sheet.

    A flat dial's is sized to fit the sheet of steps. A wall dial's shadows
    are short in winter and its numerals far from its centre, so its gnomon is
    as long as the face has room for, or as one sheet can hold.
    """
    if dial.wall is None:
        base = small_gnomon_base(dial)
    else:
        base = _wall_gnomon_base(replace(dial, gnomon_part=1.0))
    base *= dial.gnomon_part
    return base, base * math.tan(math.radians(dial.gnomon_angle))


def _gnomon_corners(angle: float, base: float, foot: float) -> list[tuple[float, float]]:
    """The corners of a gnomon as cut out, both halves, in mm from the dot with
    the fold running to the right: one rising `angle` degrees, on feet `foot` wide."""
    along, away = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    corner = (base * along, base * away)
    half = [
        (base / along, 0),
        corner,
        (corner[0] - foot * away, corner[1] + foot * along),
        (-foot * away, foot * along),
    ]
    return half + [(x, -y) for x, y in half]


@lru_cache(maxsize=64)
def sheet_gnomon(angle: float, foot: float) -> tuple[float, int]:
    """Base length of the longest gnomon that can be cut in one piece from a sheet
    of its own, and how many degrees it is turned on the sheet to be so."""
    best = (0.0, 0)
    # Turned half way round it takes the same room, so half a turn covers every way.
    for turn in range(180):
        right, down = math.cos(math.radians(turn)), math.sin(math.radians(turn))
        fits, too_long = 0.0, 2.0 * PAGE_HEIGHT
        for _ in range(24):
            base = (fits + too_long) / 2
            corners = _gnomon_corners(angle, base, foot)
            across = [x * right - y * down for x, y in corners]
            along = [x * down + y * right for x, y in corners]
            if (
                max(across) - min(across) <= GNOMON_WIDTH
                and max(along) - min(along) <= GNOMON_BOTTOM - GNOMON_TOP
            ):
                fits = base
            else:
                too_long = base
        best = max(best, (fits, turn))
    return best


@lru_cache(maxsize=8)
def _wall_gnomon_base(dial: Dial) -> float:
    """Base length of the gnomon of a wall dial on one sheet.

    It is long enough for its shadow to reach the numerals along every line on
    every day of the year, if the face has room for one so long and one sheet
    can hold it. Longer would only stand further out from the wall.
    """
    inset = RING * len(ring_shifts(dial))
    centre = _wall_centre(dial)
    reaches = [
        (_to_frame(centre, mark.angle, inset), shortest_shadow(dial, dial.hour_angle(mark.time)))
        for mark in dial.marks
    ]
    enough = max(reach / shortest for reach, shortest in reaches if shortest)
    room = _to_frame(centre, dial.gnomon_line, inset) - GNOMON_CLEAR
    return min(max(enough, small_gnomon_base(dial)), room, sheet_gnomon(dial.gnomon_angle, FOOT)[0])


def _polar(r: float, angle: float) -> tuple[float, float]:
    a = math.radians(angle)
    return CX + r * math.sin(a), CY - r * math.cos(a)


def gnomon_foot(dial: Dial) -> tuple[float, float]:
    """Where the gnomon's upright side meets the plate, in mm right of and above the dial centre."""
    base, _ = gnomon_size(dial)
    line = math.radians(dial.gnomon_line)
    return base * math.sin(line), base * math.cos(line)


def inner_radius(dial: Dial) -> float:
    """Radius of the innermost ring of numerals, where the hour lines end."""
    return R_OUTER - RING * len(ring_shifts(dial))


def _numerals(dial: Dial) -> list[Text]:
    if dial.wall is not None:
        return _wall_numerals(dial)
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

    A flat dial's stops just below the lowest numeral, leaving out the empty
    part of the rings. A wall dial's is its frame and the arrow above it.
    """
    if dial.wall is not None:
        left, top, right, bottom = FRAME
        return left - 2, top - ARROW - 2, right + 2, bottom + 2
    lowest = max(numeral.y for numeral in _numerals(dial))
    bottom = max(lowest, CY) + RING / 2 + 2  # down to the edge of that numeral's ring
    return CX - R_OUTER - 2, CY - R_OUTER - ARROW - 2, CX + R_OUTER + 2, bottom


def face_bounds(dial: Dial) -> tuple[float, float, float, float]:
    """Region of the page the whole dial face takes up: left, top, right, bottom."""
    if dial.wall is not None:
        return face_box(dial)
    return CX - R_OUTER - 2, CY - R_OUTER - ARROW - 2, CX + R_OUTER + 2, CY + R_OUTER + 2


def face_shapes(dial: Dial) -> list:
    if dial.wall is not None:
        return _wall_face_shapes(dial)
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
        _arrow(CY - R_OUTER),
        Text(CX + 5, CY - R_OUTER - 5, f"true {dial.pole}", 4, anchor="start"),
    ]
    return shapes


def _arrow(top: float) -> Polygon:
    """The arrow that stands on top of a dial face."""
    return Polygon(((CX, top - ARROW), (CX - 3, top - 2), (CX + 3, top - 2)))


@lru_cache(maxsize=512)
def _heading(angle: float) -> tuple[float, float]:
    """How far to the right and how far down the page a step goes, in a direction
    measured as the marks are."""
    return math.sin(math.radians(angle)), -math.cos(math.radians(angle))


def _from(centre: tuple[float, float], r: float, angle: float) -> tuple[float, float]:
    """The point `r` mm from `centre`, in a direction measured as the marks are."""
    across, down = _heading(angle)
    return centre[0] + r * across, centre[1] + r * down


def _reach(x: float, y: float, across: float, down: float, inset: float) -> float:
    """How far it is from a point inside the frame of a wall dial, by steps of
    `across` and `down`, to the frame drawn `inset` mm further in."""
    left, top, right, bottom = FRAME
    sideways = upright = math.inf
    if across:
        sideways = ((right - inset if across > 0 else left + inset) - x) / across
    if down:
        upright = ((bottom - inset if down > 0 else top + inset) - y) / down
    return min(sideways, upright)


def _to_frame(centre: tuple[float, float], angle: float, inset: float) -> float:
    return _reach(*centre, *_heading(angle), inset)


def _numeral_spots(dial: Dial, centre: tuple[float, float]) -> list[dict[float, tuple[float, float]]]:
    """Where the numerals of a wall dial go when its centre is at `centre`: for each
    band of the frame, innermost first, the place of each hour by the hour it shows.

    Each is in the middle of its band, where its hour line would cross if it ran on.
    """
    rings = ring_shifts(dial)
    spots = []
    for ring, shift in enumerate(rings):
        inset = RING * (len(rings) - ring - 0.5)
        spots.append({})
        for mark in dial.marks:
            if (mark.time + shift) % 1 == 0:
                reach = _to_frame(centre, mark.angle, inset)
                spots[ring][(mark.time + shift) % 24] = _from(centre, reach, mark.angle)
    return spots


def _numeral_gaps(spots: list[dict[float, tuple[float, float]]]) -> list[float]:
    """The distances between the numerals of hours that follow one another, least first."""
    return sorted(
        math.dist(band[hour], band[(hour + 1) % 24])
        for band in spots
        for hour in band
        if (hour + 1) % 24 in band
    )


@lru_cache(maxsize=8)
def _wall_centre(dial: Dial) -> tuple[float, float]:
    """Where on the sheet the centre of a wall dial goes.

    The hour lines fan out from it to the frame. They are closest together
    about the gnomon, and their numerals are furthest apart where the lines
    are longest. So the centre goes where the two closest numerals are as far
    apart as they can be, and then the next closest, and so on: toward the
    side the gnomon leans away from.
    """
    left, top, right, bottom = FRAME
    inset = RING * len(ring_shifts(dial))
    # The gnomon is then as long as the place chosen has room for. This much is
    # sure to be kept for it.
    base = small_gnomon_base(dial)
    headings = [_heading(mark.angle) for mark in dial.marks]
    gnomon = _heading(dial.gnomon_line)
    middle = ((left + right) / 2, (top + bottom) / 2)
    # Places about 3 mm apart, out to the margin the centre keeps inside the numerals.
    rooms = [side / 2 - inset - FRAME_MARGIN for side in (right - left, bottom - top)]
    counts = [math.ceil(room / 3) for room in rooms]
    best, best_score = middle, None
    for x in (middle[0] + rooms[0] * i / counts[0] for i in range(-counts[0], counts[0] + 1)):
        for y in (middle[1] + rooms[1] * j / counts[1] for j in range(-counts[1], counts[1] + 1)):
            # The gnomon must stand inside the numerals, and no line be a stub.
            if _reach(x, y, *gnomon, inset) < base + GNOMON_CLEAR:
                continue
            if any(_reach(x, y, *heading, inset) < MIN_LINE for heading in headings):
                continue
            # Gaps are compared to a tenth of a millimetre, or rounding errors would
            # choose between places that are equally good. Then the longest lines win.
            score = (
                [round(gap, 1) for gap in _numeral_gaps(_numeral_spots(dial, (x, y)))],
                round(sum(_reach(x, y, *heading, inset) for heading in headings), 1),
            )
            if best_score is None or score > best_score:
                best, best_score = (x, y), score
    return best


def face_centre(dial: Dial) -> tuple[float, float]:
    """Where on the sheet the centre of the dial is."""
    return (CX, CY) if dial.wall is None else _wall_centre(dial)


def line_reach(dial: Dial, angle: float) -> float:
    """How far from the centre the hour lines run, in a direction measured as the marks are."""
    if dial.wall is None:
        return inner_radius(dial)
    return _to_frame(_wall_centre(dial), angle, RING * len(ring_shifts(dial)))


def face_outline(dial: Dial) -> list[tuple[float, float, float]]:
    """The straight sides that bound the dial face, a circle being one of many short
    sides: for each, the direction that points out across it, as its parts to the
    right and upward, and how far from the dial centre the side is that way."""
    if dial.wall is None:
        turns = [2 * math.pi * side / 180 for side in range(180)]
        return [(math.cos(a), math.sin(a), R_OUTER) for a in turns]
    x, y = _wall_centre(dial)
    left, top, right, bottom = FRAME
    return [(1, 0, right - x), (-1, 0, x - left), (0, 1, y - top), (0, -1, bottom - y)]


def _wall_numerals(dial: Dial) -> list[Text]:
    spots = _numeral_spots(dial, _wall_centre(dial))
    # Two numerals may sit corner to corner, so they keep further apart than the
    # 1.1 em of their width.
    closest = min(_numeral_gaps(spots), default=math.inf)
    size = round(min(NUMERAL_SIZE, closest / 1.6), 1)
    shifts = ring_shifts(dial)
    # Along the sides of the frame the two bands' numerals are side by side, and in a
    # small terminal they would touch. The outer band goes first so that the inner
    # one, which has the room, is the one to give way.
    return [
        Text(x, y, str(int(hour)), size, bold=shifts[ring] != 0, yields=True)
        for ring, band in reversed(list(enumerate(spots)))
        for hour, (x, y) in band.items()
    ]


def line_numerals(dial: Dial) -> list[Text]:
    """The hours numbered again along their lines, on a wall dial whose gnomon is
    shorter than the face has room for: each just beyond where the shadow of
    the gnomon's top ends on the day of the year it is shortest on that line.

    They show the time the innermost band of numerals shows.
    """
    if dial.wall is None or dial.gnomon_part >= 1:
        return []
    centre = _wall_centre(dial)
    base, _ = gnomon_size(dial)
    shift = ring_shifts(dial)[0]
    tips = []
    for mark in dial.marks:
        shortest = shortest_shadow(dial, dial.hour_angle(mark.time))
        if (mark.time + shift) % 1 == 0 and shortest is not None:
            tips.append((int(mark.time + shift) % 24, mark.angle, base * shortest))

    def placed(size: float) -> list[Text]:
        room = _numeral_room(size)
        numerals = []
        for hour, angle, tip in tips:
            out = tip + 1 + room
            short = out + room + MIN_HOP <= line_reach(dial, angle)
            # Not under the gnomon or its feet, which lie either side of its line.
            away = math.radians(angle - dial.gnomon_line)
            along, beside = out * math.cos(away), abs(out * math.sin(away))
            clear = along > base + room + 1 or beside > FOOT + room + 1
            if short and clear:
                numerals.append(Text(*_from(centre, out, angle), str(hour), size, yields=True))
        return numerals

    # Numerals for hours that follow one another shrink until they keep apart, as
    # those round the frame do.
    size = NUMERAL_SIZE
    while True:
        numerals = placed(size)
        gaps = [
            math.dist((a.x, a.y), (b.x, b.y))
            for a, b in zip(numerals, numerals[1:])
            if (int(b.text) - int(a.text)) % 24 == 1
        ]
        fits = min([size] + [round(gap / 1.6, 1) for gap in gaps])
        if fits >= size:
            return numerals
        size = fits


def line_numerals_note(dial: Dial) -> str | None:
    """What to say of the hours numbered along their lines, if any are."""
    if not line_numerals(dial):
        return None
    band = "inner numbers" if len(ring_shifts(dial)) > 1 else "numbers"
    return (
        "The gnomon is shorter than a dial this big has room for, so that it can be "
        "cut from one sheet, and its shadow often ends well short of the frame. So "
        "the hours are numbered again along their lines, where the shortest shadow "
        f"of the year ends. Those numbers show the same time as the {band} of the frame."
    )


def _numeral_room(size: float) -> float:
    """How far from its middle a numeral of two digits keeps the lines of the dial."""
    return 0.66 * size + 0.8


def _broken(line: Line, numerals: list[Text]) -> list[Line]:
    """A line of the dial left out where it would run through a numeral set on the face."""
    length = math.dist((line.x1, line.y1), (line.x2, line.y2))
    across, down = (line.x2 - line.x1) / length, (line.y2 - line.y1) / length
    kept = [(0.0, length)]
    for numeral in numerals:
        room = _numeral_room(numeral.size)
        # How far along the line it is nearest the numeral, and how near.
        nearest = (numeral.x - line.x1) * across + (numeral.y - line.y1) * down
        off = abs((numeral.x - line.x1) * down - (numeral.y - line.y1) * across)
        if off >= room:
            continue
        half = math.sqrt(room**2 - off**2)
        kept = [
            piece
            for start, end in kept
            for piece in ((start, min(end, nearest - half)), (max(start, nearest + half), end))
            if piece[1] - piece[0] > 0.5
        ]
    return [
        replace(
            line,
            x1=line.x1 + start * across,
            y1=line.y1 + start * down,
            x2=line.x1 + end * across,
            y2=line.y1 + end * down,
        )
        for start, end in kept
    ]


def _line_start(dial: Dial, per_hour: int) -> float:
    """How far from the centre of a wall dial the lines for every `per_hour`th part of
    an hour can start without running into one another."""
    angles = sorted(mark.angle for mark in dial.marks if mark.time * per_hour % 1 == 0)
    gaps = [b - a for a, b in zip(angles, angles[1:] + [angles[0] + 360])]
    return LINE_GAP / math.radians(min(gaps))


def _wall_face_shapes(dial: Dial) -> list:
    left, top, right, bottom = FRAME
    centre = _wall_centre(dial)
    shifts = ring_shifts(dial)
    rings = len(shifts)
    shapes: list = [Circle(*centre, 0.8, filled=True)]
    for band in range(rings + 1):
        inset = band * RING
        corners = [(left + inset, top + inset), (right - inset, top + inset)]
        corners += [(right - inset, bottom - inset), (left + inset, bottom - inset)]
        for start, end in zip(corners, corners[1:] + corners[:1]):
            shapes.append(Line(*start, *end, 0.5 if band == 0 else 0.3, fine=0 < band < rings))

    # A winter shadow is far shorter than the hour lines, so the half and quarter hours
    # are whole lines too, not ticks at the frame: the shadow is read where it ends.
    starts = {0: R_HUB, 2: _line_start(dial, 2), 1: _line_start(dial, 4), 3: _line_start(dial, 4)}
    shortest = {0: 0, 2: 12, 1: 5, 3: 5}
    along_lines = line_numerals(dial)
    for mark in dial.marks:
        quarter = round(mark.time * 4) % 4
        reach = _to_frame(centre, mark.angle, rings * RING)
        start = max(R_HUB, min(starts[quarter], reach - shortest[quarter]))
        ends = (*_from(centre, start, mark.angle), *_from(centre, reach, mark.angle))
        line = Line(*ends, {0: 0.45, 2: 0.25}.get(quarter, 0.15), fine=quarter != 0)
        shapes += _broken(line, along_lines)
    numerals = _wall_numerals(dial)
    shapes += numerals + along_lines

    # Name the bands along the top or the foot of the frame, where the numerals leave room.
    if rings > 1:
        places = [
            (left + part * (right - left), level)
            for level in (top, bottom)
            for part in (0.5, 0.25, 0.75)
        ]
        for x, level in places:
            heights = [
                level + (1 if level == top else -1) * (rings - ring - 0.5) * RING
                for ring in range(rings)
            ]
            if all(abs(n.x - x) > 16 or min(abs(n.y - y) for y in heights) > 6 for n in numerals):
                for shift, y in zip(shifts, heights):
                    shapes.append(Text(x, y, "summer time" if shift else "winter time", 3.2))
                break

    foot_x, foot_y = gnomon_foot(dial)
    foot = (centre[0] + foot_x, centre[1] - foot_y)
    end = _from(centre, _to_frame(centre, dial.gnomon_line, rings * RING), dial.gnomon_line)
    shapes += [
        Line(*centre, *foot, 1.2),
        *_broken(Line(*foot, *end, 0.2, dashed=True), along_lines),
        _arrow(top),
        Text(CX + 5, top - 5, "up", 4, anchor="start"),
    ]
    return shapes


def gnomon_half(dial: Dial) -> tuple[tuple[float, float], ...]:
    """One half of the gnomon as it is cut out: a triangle and the foot it stands on.

    The gnomon is cut as two such halves, mirror images joined along the edge
    that casts the shadow. Folded along that edge and glued back to back they
    make one stiff triangle whose shadow edge is the fold, with a foot to
    fold out to each side.

    Returns the top of the gnomon, the square corner at the bottom of its
    upright side, and the outer corners of the foot below that corner and
    below the dot, in mm from the dot: along the fold, and away from it.
    They are for a dial on one sheet; on a larger dial all are as much larger.
    """
    return tuple(_gnomon_corners(dial.gnomon_angle, gnomon_size(dial)[0], FOOT)[:4])


def gnomon_shapes(dial: Dial, x: float, y: float, scale: float = 1, turn: float = 0) -> list:
    """The gnomon to cut out, with the corner that goes on the dial centre at (x, y)
    and the fold running to the right of it, or turned `turn` degrees clockwise
    from there.

    With `scale` it is for a dial enlarged that many times.
    """
    right, down = math.cos(math.radians(turn)), math.sin(math.radians(turn))

    def place(point: tuple[float, float], side: int = 1) -> tuple[float, float]:
        along, away = point[0] * scale, point[1] * scale * side
        return x + along * right - away * down, y + along * down + away * right

    top, corner, foot_corner, foot_end = gnomon_half(dial)
    shapes: list = [Line(x, y, *place(top), 0.2, dashed=True)]
    for side in (-1, 1):
        outline = [place(point, side) for point in (top, corner, foot_corner, foot_end, (0, 0))]
        shapes += [Line(*start, *end, 0.4) for start, end in zip(outline, outline[1:])]
        shapes.append(Line(x, y, *outline[1], 0.2, dashed=True))
    label = f"Gnomon: {dial.gnomon_angle:.1f}° at the dot"
    lowest = max(max(s.y1, s.y2) for s in shapes)
    leftmost = min(min(s.x1, s.x2) for s in shapes)
    shapes += [
        Circle(x, y, 0.8 * scale, filled=True),
        Text(leftmost, lowest + 4.5, label, 3, anchor="start"),
    ]
    return shapes


def prop_shapes(dial: Dial, x: float, y: float, scale: float = 1) -> list:
    """The piece that holds the gnomon while its glue sets, with its top left corner at (x, y).

    Folded to a right angle it stands by itself, both halves square to the dial.
    """
    right, bottom, fold = x + PROP_WIDTH * scale, y + PROP_HEIGHT * scale, x + PROP_WIDTH * scale / 2
    standing = "upright" if dial.wall is None else "square"
    label = f"Prop: holds the gnomon {standing} while the glue sets"
    return [
        Line(x, y, right, y, 0.4),
        Line(right, y, right, bottom, 0.4),
        Line(right, bottom, x, bottom, 0.4),
        Line(x, bottom, x, y, 0.4),
        Line(fold, y, fold, bottom, 0.2, dashed=True),
        Text(x, bottom + 4.5, label, 3, anchor="start"),
    ]


def check_shapes(x: float, y: float, squares: int = 2) -> list:
    """A square to measure, with its top left corner at (x, y), and what it should measure.

    A sheet printed a little small still makes a true dial, because the gnomon
    shrinks with it. One that is stretched does not, and nor do two sheets
    printed at different sizes. `squares` says what the caption is to compare it
    with: 1 if no other sheet has a square, 2 if the only other sheet has one,
    3 if one of two others has.
    """
    right, bottom = x + CHECK, y + CHECK
    shapes: list = [
        Line(x, y, right, y, 0.2),
        Line(right, y, right, bottom, 0.2),
        Line(right, bottom, x, bottom, 0.2),
        Line(x, bottom, x, y, 0.2),
    ]
    caption = f"Print check: this square should be as wide as it is tall ({CHECK} mm at full size)"
    caption += {1: ".", 2: " and the same size on both sheets."}.get(
        squares, " and the same size on the two sheets that have one."
    )
    for row, line in enumerate(textwrap.wrap(caption, CHECK_WRAP)):
        shapes.append(Text(x, bottom + 5.5 + 4.4 * row, line, 3.2, anchor="start"))
    return shapes


def end_view_shapes(x: float, y: float) -> list:
    """A sketch of the gnomon standing on the dial, seen from its upright end, with
    its top left corner at (x, y)."""
    middle, ground = x + 20, y + 32
    shapes: list = [Text(x, y, "Seen from its upright end:", 3.2, anchor="start")]
    for side in (-1, 1):
        layer = middle + side * 0.5
        shapes += [
            Line(middle, ground - 23, layer, ground - 22, 0.4),
            Line(layer, ground - 22, layer, ground - 0.7, 0.4),
            Line(layer, ground - 0.7, layer + side * FOOT, ground - 0.7, 0.4),
            Text(layer + side * (FOOT / 2 + 2.5), ground - 4, "foot", 2.8),
        ]
    shapes += [
        Line(x, ground, x + 40, ground, 0.5),
        Text(x + 42, ground, "dial", 2.8, anchor="start"),
        Text(middle + 3, ground - 14, "two layers, glued", 2.8, anchor="start"),
        Text(middle, ground - 26, "fold", 2.8),
    ]
    return shapes


def gnomon_apart(dial: Dial, scale: float = 1) -> bool:
    """Whether the gnomon has a sheet to itself, being too big to share the sheet of steps."""
    return dial.wall is not None or scale != 1


def parts_shapes(dial: Dial, name: str | None = None, scale: float = 1) -> list:
    """The sheet of steps for making the gnomon, with its prop to cut out, and the
    gnomon too unless it has the sheet after this one to itself.

    With `scale`, it is for a dial enlarged that many times.
    """
    apart = gnomon_apart(dial, scale)
    length = gnomon_size(dial)[0] * scale
    site = format_site(dial)
    shapes: list = [Text(TITLE_X, TITLE_Y, "Gnomon", 5, anchor="start", bold=True)]
    under = f"For {name}: {site}" if name else f"For the dial at {site}"
    for row, line in enumerate(textwrap.wrap(under, PARTS_WRAP)):
        shapes.append(Text(TITLE_X, TITLE_Y + 6.5 + 4.5 * row, line, 3.2, anchor="start"))

    # The pieces go down the left of the sheet, each as far down as the last one needs.
    y = PARTS_Y
    if not apart:
        _, _, foot_corner, foot_end = gnomon_half(dial)
        y += foot_corner[1]
        shapes += gnomon_shapes(dial, MARGIN - foot_end[0], y)
        y += foot_corner[1] + 4.5 + 10
    # A larger gnomon gets a larger prop, as far as the room beside the steps allows.
    prop = min(PROP_MAX, max(1, length / GNOMON_MAX_BASE))
    shapes += prop_shapes(dial, MARGIN, y, prop)
    # An enlarged dial has its square on the sheet of notes alone.
    if scale == 1:
        shapes += check_shapes(MARGIN, y + PROP_HEIGHT * prop + 4.5 + 10, 3 if apart else 2)

    on_wall = dial.wall is not None
    steps = [
        "Cut along the solid lines and fold along the dashed ones. "
        + (
            "Plain paper will do and thin card is better, but nothing thicker"
            if length <= PAPER_GNOMON
            else "A gnomon this size wants thin card, not paper, but nothing thicker"
        )
        + ": the gnomon has to fold to a sharp edge, because that edge casts the "
        "shadow you read.",
        "Cut out the gnomon, which has the next sheet to itself, and the prop."
        if apart
        else "Cut out the gnomon and the prop.",
        "Fold the gnomon in half along its long dashed line, with the printing on "
        "the outside, and glue the two triangles together. Keep the glue off the "
        "two feet.",
        "Fold the feet outward, one to each side, so that the gnomon stands on them.",
        "Glue the feet to the dial with the gnomon standing along the thick line, "
        "the corner with the dot on the centre of the dial.",
        ("With the dial lying flat, fold" if on_wall else "Fold")
        + " the prop to a right angle and stand it on the dial with one half flat "
        f"against the gnomon. It holds the gnomon {'square to the dial' if on_wall else 'upright'} "
        "while the glue sets.",
    ]
    y = PARTS_Y + 1.6
    for number, step in enumerate(steps):
        indent = STEPS_INDENT if number else 0
        if number:
            shapes.append(Text(STEPS_X, y, f"{number}.", 3.2, anchor="start"))
        for line in textwrap.wrap(step, STEPS_WRAP + (0 if number else 3)):
            shapes.append(Text(STEPS_X + indent, y, line, 3.2, anchor="start"))
            y += 4.4
        y += 2.2
    return shapes + end_view_shapes(STEPS_X + STEPS_INDENT, y + 4)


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


def gnomon_sheet_shapes(dial: Dial, name: str | None = None, scale: float = 1) -> list:
    """The sheet a gnomon has to itself: the gnomon to cut out, for a dial enlarged
    `scale` times, turned the way that leaves it most room."""
    site = format_site(dial)
    under = f"For {name}: {site}" if name else f"For the dial at {site}"
    shapes: list = [
        Text(TITLE_X, TITLE_Y, "Gnomon", 5, anchor="start", bold=True),
        Text(TITLE_X, TITLE_Y + 6.5, textwrap.shorten(under, PARTS_WRAP, placeholder="..."), 3.2, anchor="start"),
    ]
    _, turn = sheet_gnomon(dial.gnomon_angle, FOOT * scale)
    lines = [s for s in gnomon_shapes(dial, 0, 0, scale, turn) if isinstance(s, Line)]
    left = min(min(s.x1, s.x2) for s in lines)
    right = max(max(s.x1, s.x2) for s in lines)
    top = min(min(s.y1, s.y2) for s in lines)
    # In the middle of the sheet, below the title.
    return shapes + gnomon_shapes(dial, PAGE_WIDTH / 2 - (left + right) / 2, GNOMON_TOP - top, scale, turn)


def gnomon_pages(dial: Dial, name: str | None = None, scale: float = 1) -> list[list]:
    """The sheets for making the gnomon of a dial enlarged `scale` times."""
    pages = [parts_shapes(dial, name, scale)]
    if gnomon_apart(dial, scale):
        pages.append(gnomon_sheet_shapes(dial, name, scale))
    return pages


def notes_shapes(dial: Dial, name: str | None, enlarged: bool = False) -> list:
    """The title and the notes for reading the dial, with the table of minutes.

    With `enlarged` they are for a dial on several sheets, and have one to themselves.
    """
    on_wall = dial.wall is not None
    title = name or ("Wall sundial" if on_wall else "Horizontal sundial")
    # Bold capitals and lower case average about 0.6 em; a long title shrinks to stay clear.
    size = min(5, round(TITLE_ROOM / (0.6 * len(title)), 1))
    # Under the title, the longer line comes first: lower down, the dial leaves less room.
    under = [format_place(dial)]
    if on_wall:
        under.insert(0, format_wall(dial).capitalize())
    shapes: list = [Text(TITLE_X, TITLE_Y, title, size, anchor="start", bold=True)]
    for row, line in enumerate(under):
        shapes.append(Text(TITLE_X, TITLE_Y + 6.5 + 4.5 * row, line, 3.2, anchor="start"))
    if on_wall:
        setting = (
            "Hang the dial flat on the wall with its arrow at the top and "
            "the sides of its frame along a plumb line."
        )
        standing = "square"
    else:
        setting = (
            f"Set the dial level with the arrow pointing true {dial.pole}. "
            "To aim it with your watch, run gnomon again with --aim."
        )
        standing = "upright"
    x, y = NOTES_X, NOTES_Y
    paragraphs = [
        reading_note(dial),
        setting,
        (
            "The gnomon is on the last two sheets. It "
            if gnomon_apart(dial, 2 if enlarged else 1)
            else "The gnomon is on the second sheet, with how to make it. It "
        )
        + f"stands {standing} on the thick line, its dot on the centre.",
        "Minutes to add to the reading, by month and day:",
    ]
    for paragraph in paragraphs:
        for line in textwrap.wrap(paragraph, NOTES_WRAP):
            shapes.append(Text(x, y, line, 3.2, anchor="start"))
            y += 4.4
        y += 1.6
    return shapes + table_shapes(dial, x, y - 3)


def sheet_shapes(dial: Dial, name: str | None = None) -> list:
    """The first sheet: the dial face, the notes for reading it and the table of minutes."""
    squares = 3 if gnomon_apart(dial) else 2
    return face_shapes(dial) + check_shapes(MARGIN, CHECK_Y, squares) + notes_shapes(dial, name)


def sheet_pages(dial: Dial, name: str | None = None) -> list[list]:
    """Everything to print: the dial's sheet, then the gnomon's."""
    return [sheet_shapes(dial, name)] + gnomon_pages(dial, name)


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
