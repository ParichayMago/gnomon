"""A dial too big for one sheet: the face enlarged and printed in pieces to join.

Each piece is a sheet of A4 that shows part of the enlarged face through a
window inside its margins. A sheet shows again the last few millimetres of the
sheet before it and of the sheet above, so that, with its margin cut off on
those sides, it is glued over them edge on edge and the lines run on.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, replace

from .dial import Dial
from .sheet import (
    FOOT,
    CHECK_Y,
    FRAME,
    MARGIN,
    PAGE_HEIGHT,
    PAGE_WIDTH,
    Line,
    Text,
    Window,
    check_shapes,
    face_bounds,
    face_shapes,
    gnomon_pages,
    gnomon_size,
    line_numerals,
    line_numerals_note,
    notes_shapes,
    sheet_gnomon,
    small_gnomon_base,
)

MIN_SHEETS, MAX_SHEETS = 2, 30
TILE_MARGIN = 15  # round the window of a sheet; the marks for joining the sheets are in it
OVERLAP = 5  # how much of its neighbour a sheet shows again
WINDOW = (PAGE_WIDTH - 2 * TILE_MARGIN, PAGE_HEIGHT - 2 * TILE_MARGIN)
STEP = (WINDOW[0] - OVERLAP, WINDOW[1] - OVERLAP)  # from one sheet's window to the next
EDGE = 10  # nothing is printed nearer the edge of a sheet than this
# More sheets must make the dial this much bigger to be worth trimming and gluing.
WORTH_IT = 1.02
CAP_HEIGHT = 0.718  # of a numeral, as a part of its size
LINE = 80  # characters across a terminal

STEPS_WRAP = 50
PLAN_X, PLAN_Y = 112, 43  # the plan of the sheets is to the right of the steps for joining them
PLAN_SHEET = 26  # width of a sheet in the plan, where there is room for as much


@dataclass(frozen=True)
class Poster:
    columns: int
    rows: int
    scale: float  # how many times the size it has on one sheet the face is

    @property
    def sheets(self) -> int:
        return self.columns * self.rows

    @property
    def size(self) -> tuple[float, float]:
        """Width and height of what the joined sheets show, in mm."""
        return self.columns * STEP[0] + OVERLAP, self.rows * STEP[1] + OVERLAP

    def sheet_name(self, column: int, row: int) -> str:
        """Rows are lettered from the top and their sheets numbered from the left."""
        return f"{chr(ord('A') + row)}{column + 1}"


def plan(dial: Dial, sheets: int) -> Poster:
    """The biggest dial that so many sheets make, on as few of them as make it."""
    width, height = _extent(dial)
    posters = []
    for columns in range(1, sheets + 1):
        for rows in range(1, sheets // columns + 1):
            room = Poster(columns, rows, 1).size
            posters.append(Poster(columns, rows, min(room[0] / width, room[1] / height)))
    biggest = max(poster.scale for poster in posters)
    good = [poster for poster in posters if poster.scale * WORTH_IT >= biggest]
    return min(good, key=lambda poster: (poster.sheets, -poster.scale))


def _extent(dial: Dial) -> tuple[float, float]:
    left, top, right, bottom = face_bounds(dial)
    return right - left, bottom - top


def face_width(poster: Poster) -> float:
    """How wide the enlarged dial is, across its frame or its outer circle, in mm."""
    return (FRAME[2] - FRAME[0]) * poster.scale


def numeral_height(dial: Dial, poster: Poster) -> float:
    """How tall the hour numbers round the enlarged dial are, in mm."""
    sizes = [s.size for s in face_shapes(dial) if isinstance(s, Text) and s.text.isdigit()]
    # Any that are set along the lines are no larger than those.
    return max(sizes) * CAP_HEIGHT * poster.scale


def with_gnomon(dial: Dial, poster: Poster) -> Dial:
    """The dial with the gnomon it gets when enlarged.

    The gnomon is cut from one sheet whatever the size of the dial. It is the
    modest one that a dial on one sheet could have beside its steps, enlarged
    as the face is; never shorter than the dial has on one sheet, which on a
    wall is a long one; and no longer than one sheet holds. A wall dial's
    stands out from its wall, so it is not made as long as the sheet could
    hold just because it could be.
    """
    full, _ = gnomon_size(replace(dial, gnomon_part=1.0))
    modest = small_gnomon_base(dial) * poster.scale
    holds, _ = sheet_gnomon(dial.gnomon_angle, FOOT * poster.scale)
    length = min(holds, max(full, modest))
    return replace(dial, gnomon_part=min(1.0, length / (full * poster.scale)))


def describe_poster(dial: Dial, poster: Poster, asked: int) -> list[str]:
    """Sentences saying how big the enlarged dial is and what it is printed on."""
    sentences = [
        f"On {poster.sheets} sheets ({poster.columns} across, {poster.rows} down): a dial "
        f"{face_width(poster) / 10:.0f} cm wide with numbers "
        f"{numeral_height(dial, poster):.0f} mm tall."
    ]
    # What else there is to say is kept to one line of a terminal.
    more = []
    if poster.sheets < asked:
        more.append(f"{asked} sheets would be no bigger.")
    if dial.gnomon_part < 1:
        short = f"The gnomon is {dial.gnomon_part:.0%} of full length"
        numbered = f"{short}; hours are numbered along the lines too."
        fits = len(" ".join(more + [numbered])) <= LINE
        more.append(numbered if line_numerals(dial) and fits else f"{short}.")
    return sentences + ([" ".join(more)] if more else [])


def tile_window(dial: Dial, poster: Poster, column: int, row: int) -> Window:
    """What a sheet shows of the enlarged face."""
    left, top, _, _ = face_bounds(dial)
    extent, room = _extent(dial), poster.size
    # The face is in the middle of what the joined sheets show.
    spare = [(room[i] - extent[i] * poster.scale) / 2 for i in (0, 1)]
    corner = (
        left + (column * STEP[0] - spare[0]) / poster.scale,
        top + (row * STEP[1] - spare[1]) / poster.scale,
    )
    return Window(
        TILE_MARGIN,
        TILE_MARGIN,
        PAGE_WIDTH - TILE_MARGIN,
        PAGE_HEIGHT - TILE_MARGIN,
        poster.scale,
        corner,
        tuple(face_shapes(dial)),
    )


def tile_shapes(dial: Dial, name: str | None, poster: Poster, column: int, row: int) -> list:
    """One sheet of the enlarged face, with the marks for joining it to the others."""
    window = tile_window(dial, poster, column, row)
    title = name or ("Wall sundial" if dial.wall is not None else "Horizontal sundial")
    label = f"{title}: sheet {poster.sheet_name(column, row)}"
    shapes: list = [window, Text(TILE_MARGIN, EDGE + 2.4, label, 2.8, anchor="start")]
    low, far = PAGE_HEIGHT - EDGE, PAGE_WIDTH - EDGE
    # Where this sheet is cut, to lie over the sheet before it or the one above.
    if column > 0:
        shapes.append(Line(window.left, EDGE, window.left, low, 0.2))
        shapes.append(Text(EDGE + 2.5, PAGE_HEIGHT / 2, "cut", 2.4))
    if row > 0:
        shapes.append(Line(EDGE, window.top, far, window.top, 0.2))
        shapes.append(Text(window.right - 25, EDGE + 2.4, "cut", 2.4))
    # Where the cut edge of the next sheet, or of the one below, comes on this one.
    if column < poster.columns - 1:
        x = window.right - OVERLAP
        shapes.append(Line(x, EDGE + 0.5, x, window.top - 0.5, 0.2))
        shapes.append(Line(x, window.bottom + 0.5, x, low - 0.5, 0.2))
    if row < poster.rows - 1:
        y = window.bottom - OVERLAP
        shapes.append(Line(EDGE + 0.5, y, window.left - 0.5, y, 0.2))
        shapes.append(Line(window.right + 0.5, y, far - 0.5, y, 0.2))
    return shapes


def key_shapes(dial: Dial, name: str | None, poster: Poster) -> list:
    """The first sheet of an enlarged dial: how to join the others, a plan of
    them, and the notes and table that a dial on one sheet has under its face."""
    shapes = notes_shapes(dial, name, enlarged=True) + check_shapes(MARGIN, CHECK_Y, squares=1)
    across, down = poster.columns > 1, poster.rows > 1
    steps = [
        f"The dial is on the next {poster.sheets} sheets, {poster.columns} across and "
        f"{poster.rows} down, named as in the plan. Joined, they make a dial "
        f"{face_width(poster) / 10:.0f} cm wide."
    ]
    if across:
        steps += [
            "On each sheet with a line down its left side, cut off the left margin along the line.",
            ("Glue each row together from the left" if down else "Glue the sheets together from the left")
            + ": lay each sheet over the one before it, its cut edge on the two short "
            "marks in that sheet's top and bottom margins, so that the lines of the "
            "dial run on from sheet to sheet.",
        ]
    if down:
        steps += [
            ("On each row but the top one" if across else "On each sheet but the top one")
            + ", cut off the top margin along the line across it.",
            ("Glue each row over the one above" if across else "Glue each sheet over the one above")
            + ", its cut edge on the short marks in the side margins there.",
        ]
    steps.append("Make the gnomon from the last two sheets and glue it on.")
    # Before the steps and after them, something to read that is not a step.
    paragraphs = [(0, steps[0])] + list(enumerate(steps[1:], start=1))
    note = line_numerals_note(dial)
    if note:
        paragraphs.append((0, note))
    y = 37.6
    for number, paragraph in paragraphs:
        indent = 5 if number else 0
        if number:
            shapes.append(Text(MARGIN, y, f"{number}.", 3.2, anchor="start"))
        for line in textwrap.wrap(paragraph, STEPS_WRAP + (0 if number else 3)):
            shapes.append(Text(MARGIN + indent, y, line, 3.2, anchor="start"))
            y += 4.4
        y += 2.2

    # The plan: the joined dial in small, ruled where its sheets meet, each with its name.
    small = min(PLAN_SHEET, (PAGE_WIDTH - MARGIN - PLAN_X) / poster.columns) / STEP[0]
    width, height = (side * small for side in poster.size)
    whole = tile_window(dial, poster, 0, 0)
    shapes += [
        Text(PLAN_X, 37.6, "Plan of the sheets:", 3.2, anchor="start"),
        Window(
            PLAN_X, PLAN_Y, PLAN_X + width, PLAN_Y + height, poster.scale * small, whole.corner, whole.shapes
        ),
    ]
    for column in range(poster.columns + 1):
        x = PLAN_X + min(column * STEP[0] * small, width)
        shapes.append(Line(x, PLAN_Y, x, PLAN_Y + height, 0.2))
    for row in range(poster.rows + 1):
        y = PLAN_Y + min(row * STEP[1] * small, height)
        shapes.append(Line(PLAN_X, y, PLAN_X + width, y, 0.2))
    for row in range(poster.rows):
        for column in range(poster.columns):
            corner = (PLAN_X + column * STEP[0] * small + 1, PLAN_Y + row * STEP[1] * small + 2.3)
            shapes.append(Text(*corner, poster.sheet_name(column, row), 2.8, anchor="start", bold=True))
    return shapes


def poster_pages(dial: Dial, name: str | None, poster: Poster) -> list[list]:
    """Everything to print for an enlarged dial: the notes and how to join it, the
    face sheet by sheet along each row, how to make the gnomon, and the gnomon."""
    tiles = [
        tile_shapes(dial, name, poster, column, row)
        for row in range(poster.rows)
        for column in range(poster.columns)
    ]
    return [key_shapes(dial, name, poster)] + tiles + gnomon_pages(dial, name, poster.scale)
