"""Command line: python3 -m gnomon LATITUDE LONGITUDE [options]."""

from __future__ import annotations

import argparse
import math
import re
import shutil
import sys
import textwrap
from datetime import date, datetime
from itertools import zip_longest
from pathlib import Path
from zoneinfo import ZoneInfo

from .aim import aim_report
from .dial import Dial, make_dial
from .sheet import (
    correction_minutes,
    face_box,
    face_shapes,
    format_place,
    reading_note,
    ring_shifts,
    sheet_shapes,
    to_svg,
)
from .terminal import preview

PICTURE_MAX_COLUMNS = 72
PICTURE_MIN_COLUMNS = 40  # narrower than this, the hour table goes below the picture
PICTURE_MIN_ROWS = 12  # smaller than this the numerals collide; let a tiny window scroll
GAP = 3


def coordinate(positive: str, negative: str):
    """Make a parser for degrees given as a signed number or with a compass letter."""

    def parse(text: str) -> float:
        match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*°?\s*([A-Za-z]?)", text.strip())
        letter = match.group(2).upper() if match else None
        if match is None or letter not in ("", positive, negative):
            raise argparse.ArgumentTypeError(
                f"expected degrees such as 38.72, -9.14 or 9.14{negative}, not {text!r}"
            )
        value = float(match.group(1))
        if letter and value < 0:
            raise argparse.ArgumentTypeError(f"give either a sign or a letter, not both: {text!r}")
        return -value if letter == negative else value

    return parse


def zone_offsets(name: str) -> tuple[float, float]:
    """Standard-time UTC offset of a time zone and how far summer time moves it, in hours."""
    try:
        zone = ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        raise ValueError(
            f"unknown time zone {name!r}; use a name like Europe/Lisbon, or give --utc-offset"
        ) from None
    year = date.today().year
    offsets = [
        datetime(year, month, 1, 12, tzinfo=zone).utcoffset().total_seconds() / 3600
        for month in (1, 7)
    ]
    return min(offsets), max(offsets) - min(offsets)


def correction_note(day: date) -> str:
    minutes = correction_minutes(day)
    when = f"Today ({day.day} {day:%b})"
    if minutes == 0:
        note = f"{when} the reading needs no adjustment."
    elif minutes > 0:
        note = f"{when} add {minutes} min to the reading."
    else:
        note = f"{when} subtract {-minutes} min from the reading."
    return note + " To aim the dial, add --aim."


def in_columns(entries: list[str], height: int) -> list[str]:
    """Lay entries out top to bottom in as many columns as keep them within `height` lines."""
    height = max(1, min(height, len(entries)))
    return [(" " * GAP).join(entries[row::height]) for row in range(height)]


def report(
    dial: Dial,
    name: str | None,
    output: Path,
    columns: int,
    lines: int,
) -> list[str]:
    """Lines to print: the dial picture, its hour-line angles and a summary.

    Together they fit a terminal of `columns` by `lines`, with a line to spare
    for the shell prompt, so the whole dial is on screen when the command ends.
    """
    place = format_place(dial)
    summary = [
        f"{name} — {place}" if name else place,
        reading_note(dial),
        f"The gnomon rises {dial.gnomon_angle:.1f}° from the plate and points true {dial.pole}.",
        correction_note(date.today()),
        f"Wrote {output} (A4 sheet with the dial, the gnomon to cut out, and notes).",
    ]
    summary = [part for line in summary for part in textwrap.wrap(line, columns)]
    room = max(lines - 1 - len(summary), PICTURE_MIN_ROWS)

    heading = ["Hour lines, in degrees", f"clockwise from {dial.pole}:"]
    if len(ring_shifts(dial)) > 1:
        heading = ["Hour lines by winter", "time, in degrees", f"clockwise from {dial.pole}:"]
    angles = [f"{int(m.time):2d}h {m.angle:+7.1f}" for m in dial.hour_marks]
    shapes, box = face_shapes(dial), face_box(dial)

    beside = heading + in_columns(angles, room - len(heading))
    picture_columns = min(columns - GAP - max(map(len, beside)), PICTURE_MAX_COLUMNS)
    if picture_columns >= PICTURE_MIN_COLUMNS:
        picture = preview(shapes, box, picture_columns, room)
        indent = max(map(len, picture)) + GAP
        body = [
            f"{left:<{indent}}{right}".rstrip()
            for left, right in zip_longest(picture, beside, fillvalue="")
        ]
    else:
        per_line = max(1, (columns + GAP) // (len(angles[0]) + GAP))
        below = textwrap.wrap(" ".join(heading), columns)
        below += in_columns(angles, math.ceil(len(angles) / per_line))
        picture_rows = max(room - len(below), PICTURE_MIN_ROWS)
        body = preview(shapes, box, min(columns, PICTURE_MAX_COLUMNS), picture_rows) + below
    return body + summary


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="gnomon",
        description="Lay out a horizontal sundial for a place: a preview in the "
        "terminal and a printable A4 SVG sheet with the dial and its gnomon. "
        "With --aim, help to point the finished dial the right way.",
    )
    parser.add_argument("latitude", type=coordinate("N", "S"), help="degrees, e.g. 38.72 or 38.72N")
    parser.add_argument("longitude", type=coordinate("E", "W"), help="degrees, e.g. -9.14 or 9.14W")
    zone = parser.add_mutually_exclusive_group()
    zone.add_argument("--tz", metavar="ZONE", help="read this zone's clock time, e.g. Europe/Lisbon")
    zone.add_argument(
        "--utc-offset",
        type=float,
        metavar="HOURS",
        help="read clock time for this standard-time offset from UTC, e.g. 0 or 5.5",
    )
    parser.add_argument(
        "--aim",
        action="store_true",
        help="instead of drawing the dial, list watch times for today and the mark "
        "the shadow should lie on at each; needs --tz",
    )
    parser.add_argument("--name", help="title for the sheet, e.g. the place name")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("sundial.svg"),
        help="SVG file to write (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    try:
        utc_offset, summer_hours = args.utc_offset, None
        if args.tz:
            utc_offset, summer_hours = zone_offsets(args.tz)
        dial = make_dial(args.latitude, args.longitude, utc_offset, summer_hours)
    except ValueError as error:
        parser.error(str(error))

    if args.aim:
        if not args.tz:
            parser.error("--aim needs --tz, to know what your watch says")
        zone = ZoneInfo(args.tz)
        print("\n".join(aim_report(dial, zone, datetime.now(zone))))
        return

    svg = to_svg(sheet_shapes(dial, args.name))
    try:
        args.output.write_text(svg, encoding="utf-8")
    except OSError as error:
        sys.exit(f"gnomon: cannot write {args.output}: {error.strerror}")

    if hasattr(sys.stdout, "reconfigure"):
        # The preview uses braille characters, which some locales cannot encode.
        sys.stdout.reconfigure(errors="replace")
    size = shutil.get_terminal_size()
    print("\n".join(report(dial, args.name, args.output, size.columns, size.lines)))


if __name__ == "__main__":
    main()
