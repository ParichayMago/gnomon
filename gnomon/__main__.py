"""Command line: python3 -m gnomon LATITUDE LONGITUDE [options]."""

from __future__ import annotations

import argparse
import math
import re
import shutil
import sys
import textwrap
from datetime import date, datetime, timedelta, timezone, tzinfo
from itertools import zip_longest
from pathlib import Path
from zoneinfo import ZoneInfo

from .aim import aim_report
from .dial import Dial, make_dial
from .shadow import Moment, describe, look, picture, shadow_shapes
from .sheet import (
    face_box,
    face_shapes,
    format_place,
    minutes_to_add,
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

MONTH_NAMES = (
    "january february march april may june july august september october november december"
).split()
WHEN = re.compile(
    r"(?:(?P<iso_year>\d{4})-(?P<iso_month>\d{1,2})-(?P<iso_day>\d{1,2})"
    r"|(?:(?P<day>\d{1,2})\s+(?P<month>[a-z]+)|(?P<month_first>[a-z]+)\s+(?P<day_after>\d{1,2}))"
    r"(?:,?\s+(?P<year>\d{4}))?)"
    r"(?:\s*t\s*|,?\s+)"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>am|pm)?",
    re.IGNORECASE,
)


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


def watch_time(text: str, clock: tzinfo) -> datetime:
    """The moment a watch keeping `clock` shows a date and time written like '21 June 17:00'.

    The year may follow the month and defaults to this year; the time may be
    12-hour with am or pm; '2027-06-21T17:00' works too.
    """
    problem = ValueError(
        f"expected a date and time such as '21 June 17:00' or 2027-06-21T17:00, not {text!r}"
    )
    match = WHEN.fullmatch(text.strip())
    if match is None or not (match["minute"] or match["half"]):
        raise problem
    if match["iso_year"]:
        year, month, day = (int(match[part]) for part in ("iso_year", "iso_month", "iso_day"))
    else:
        word = (match["month"] or match["month_first"]).lower()
        months = [name.startswith(word) for name in MONTH_NAMES]
        if len(word) < 3 or True not in months:
            raise problem
        year = int(match["year"] or date.today().year)
        month, day = months.index(True) + 1, int(match["day"] or match["day_after"])
    hour, minute = int(match["hour"]), int(match["minute"] or 0)
    if match["half"]:
        if not 1 <= hour <= 12:
            raise problem
        hour = hour % 12 + (12 if match["half"].lower() == "pm" else 0)
    try:
        naive = datetime(year, month, day, hour, minute)
    except ValueError:
        raise problem from None
    watch = naive.replace(tzinfo=clock)
    if watch.astimezone(timezone.utc).astimezone(clock).replace(tzinfo=None) != naive:
        raise ValueError(
            f"no watch shows {naive:%H:%M} on {naive.day} {naive:%B} {naive.year}: "
            "the clocks go forward over it"
        )
    return watch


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


def correction_note(dial: Dial, day: date) -> str:
    minutes = minutes_to_add(dial, day)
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


def under_picture(notes: list[str], output: Path, what: str, columns: int) -> tuple[list[str], int]:
    """The lines below the picture, ending with the file written, and the rows they take.

    The notes are wrapped to the terminal. The file's path is kept in one piece
    however long it is, so that it can be copied; a terminal narrower than the
    path folds that line itself, which is why the rows are counted here.
    """
    wrote = f"Wrote {output}"
    stand_in = "\0" * len(wrote)  # one unbreakable word, whatever spaces and hyphens the path has
    last = textwrap.wrap(
        f"{stand_in} ({what}).", columns, break_long_words=False, break_on_hyphens=False
    )
    lines = [part for note in notes for part in textwrap.wrap(note, columns)]
    lines += [part.replace(stand_in, wrote) for part in last]
    return lines, sum(math.ceil(len(line) / columns) for line in lines)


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
    notes = [
        f"{name} — {place}" if name else place,
        reading_note(dial),
        f"The gnomon rises {dial.gnomon_angle:.1f}° from the plate and points true {dial.pole}.",
        correction_note(dial, date.today()),
    ]
    what = "A4 sheet with the dial, the gnomon to cut out, and notes"
    summary, rows = under_picture(notes, output, what, columns)
    room = max(lines - 1 - rows, PICTURE_MIN_ROWS)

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


def moment_report(
    dial: Dial, name: str | None, moment: Moment, output: Path, columns: int, lines: int
) -> list[str]:
    """Lines to print for --at: the dial with its shadow, then what it reads.

    Like `report`, they fit a terminal of `columns` by `lines`.
    """
    place = format_place(dial)
    notes = [f"{name} — {place}" if name else place, *describe(dial, moment)]
    what = "a picture of that moment; not for printing"
    summary, rows = under_picture(notes, output, what, columns)
    room = max(lines - 1 - rows, PICTURE_MIN_ROWS)
    shapes = shadow_shapes(dial, moment) + face_shapes(dial)
    return preview(shapes, face_box(dial), min(columns, PICTURE_MAX_COLUMNS), room) + summary


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="gnomon",
        description="Lay out a horizontal sundial for a place: a preview in the "
        "terminal and a printable A4 SVG sheet with the dial and its gnomon. "
        "With --at, the dial as it will look at some moment, to check it. "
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--at",
        nargs="+",
        metavar=("DATE", "TIME"),
        help="instead of the sheet, draw the dial with the gnomon's shadow on it at "
        "that time on your watch, e.g. --at 21 June 17:00, and say what it reads; "
        "needs --tz or --utc-offset",
    )
    mode.add_argument(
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
        help="SVG file to write (default: %(default)s); --at leaves it alone and "
        "writes its picture beside it, with -shadow added to the name",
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

    output, moment = args.output, None
    if args.at:
        if utc_offset is None:
            parser.error("--at needs --tz or --utc-offset, to know what your watch says")
        clock = ZoneInfo(args.tz) if args.tz else timezone(timedelta(hours=utc_offset))
        try:
            moment = look(dial, watch_time(" ".join(args.at), clock))
        except ValueError as error:
            parser.error(str(error))
        # Never over the sheet itself: a printed shadow would spoil the dial.
        output = output.with_name(f"{output.stem}-shadow{output.suffix}")
        svg = to_svg(*picture(dial, moment, args.name))
    else:
        svg = to_svg(sheet_shapes(dial, args.name))
    try:
        output.write_text(svg, encoding="utf-8")
    except OSError as error:
        sys.exit(f"gnomon: cannot write {output}: {error.strerror}")

    if hasattr(sys.stdout, "reconfigure"):
        # The preview uses braille characters, which some locales cannot encode.
        sys.stdout.reconfigure(errors="replace")
    size = shutil.get_terminal_size()
    if moment:
        lines = moment_report(dial, args.name, moment, output, size.columns, size.lines)
    else:
        lines = report(dial, args.name, output, size.columns, size.lines)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
