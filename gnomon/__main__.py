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
from .pdf import to_pdf
from .play import play, play_problem
from .poster import MAX_SHEETS, MIN_SHEETS, Poster, describe_poster, plan, poster_pages, with_gnomon
from .shadow import Moment, describe, look, picture, shadow_shapes
from .sheet import (
    PAGE_HEIGHT,
    face_box,
    face_shapes,
    format_site,
    gnomon_apart,
    minutes_to_add,
    reading_note,
    ring_shifts,
    sheet_pages,
    to_svg,
)
from .terminal import PICTURE_MAX_COLUMNS, PICTURE_MIN_ROWS, preview
from .wall import measure_report, reading_report

PICTURE_MIN_COLUMNS = 40  # narrower than this, the hour table goes below the picture
GAP = 3

COMPASS_POINTS = "N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split()
WALL_NOTE = "Each degree that bearing is out costs a few minutes; --measure-wall finds it."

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


def bearing(text: str) -> float:
    """Parse a compass bearing: degrees clockwise from true north, or a compass point."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*°?", text.strip())
    if match and float(match.group(1)) <= 360:
        return float(match.group(1)) % 360
    point = re.sub(r"[\s-]", "", text.upper())
    for word in ("NORTH", "EAST", "SOUTH", "WEST"):
        point = point.replace(word, word[0])
    if point not in COMPASS_POINTS:
        raise argparse.ArgumentTypeError(
            "expected a bearing in degrees clockwise from true north, such as 225, "
            f"or a compass point such as SW or south-west, not {text!r}"
        )
    return COMPASS_POINTS.index(point) * 22.5


def dial_time(text: str) -> int:
    """Parse a time read off a dial's numbers, such as 15:23, as minutes of the day."""
    match = re.fullmatch(r"(\d{1,2})(?:[:.h](\d{2}))?", text.strip().lower())
    if match is None or int(match.group(1)) > 23 or int(match.group(2) or 0) > 59:
        raise argparse.ArgumentTypeError(
            f"expected a time read off the dial, such as 15:23, not {text!r}"
        )
    return int(match.group(1)) * 60 + int(match.group(2) or 0)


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
    if dial.wall is not None:
        return note + " To check the dial, add --aim."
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
    poster: Poster | None = None,
    sheets: int = 0,
) -> list[str]:
    """Lines to print: the dial picture, its hour-line angles and a summary.

    Together they fit a terminal of `columns` by `lines`, with a line to spare
    for the shell prompt, so the whole dial is on screen when the command ends.
    With `poster`, the dial is enlarged that way, `sheets` having been asked for.
    """
    site = format_site(dial)
    if dial.wall is None:
        top = dial.pole
        gnomon = f"The gnomon rises {dial.gnomon_angle:.1f}° from the plate and points true {top}."
    else:
        top = "the top"
        # Straight up and straight down are neither way round.
        turn = "anticlockwise" if -179.95 < dial.gnomon_line <= -0.05 else "clockwise"
        gnomon = (
            f"The gnomon rises {dial.gnomon_angle:.1f}° from the wall on the line "
            f"{abs(dial.gnomon_line):.1f}° {turn} from {top}."
        )
    notes = [
        f"{name} — {site}" if name else site,
        *([WALL_NOTE] if dial.wall is not None else []),
        reading_note(dial),
        gnomon,
        *(describe_poster(dial, poster, sheets) if poster else []),
        correction_note(dial, date.today()),
    ]
    if poster:
        what = f"{poster.sheets + 3} A4 pages: notes, the dial in {poster.sheets} pieces, and the gnomon"
    elif is_pdf(output):
        pages = "three" if gnomon_apart(dial) else "two"
        what = f"{pages} A4 pages to print: the dial, then the gnomon to cut out"
    else:
        files = " and ".join(file.name for file in gnomon_files(dial, output))
        what = f"the dial, on A4; the gnomon to cut out is in {files}"
    summary, rows = under_picture(notes, output, what, columns)
    room = max(lines - 1 - rows, PICTURE_MIN_ROWS)

    heading = ["Hour lines, in degrees", f"clockwise from {top}:"]
    if len(ring_shifts(dial)) > 1:
        heading = ["Hour lines by winter", "time, in degrees", f"clockwise from {top}:"]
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
    site = format_site(dial)
    notes = [f"{name} — {site}" if name else site, *describe(dial, moment)]
    what = "a picture of that moment; not for printing"
    summary, rows = under_picture(notes, output, what, columns)
    room = max(lines - 1 - rows, PICTURE_MIN_ROWS)
    shapes = shadow_shapes(dial, moment) + face_shapes(dial)
    return preview(shapes, face_box(dial), min(columns, PICTURE_MAX_COLUMNS), room) + summary


def is_pdf(output: Path) -> bool:
    return output.suffix.lower() == ".pdf"


def gnomon_files(dial: Dial, output: Path) -> list[Path]:
    """Where the gnomon's sheets go when the dial's is an SVG, which holds one page."""
    first = output.with_name(f"{output.stem}-gnomon{output.suffix}")
    if not gnomon_apart(dial):
        return [first]
    return [first, output.with_name(f"{output.stem}-gnomon-2{output.suffix}")]


def write(path: Path, content: str | bytes) -> None:
    try:
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    except OSError as error:
        sys.exit(f"gnomon: cannot write {path}: {error.strerror}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="gnomon",
        description="Lay out a sundial for a place, to lie level or, with --wall, to "
        "hang on a wall: a preview in the terminal and a PDF to print on A4, the "
        "dial on one page and its gnomon to cut out on the next. "
        "With --at, the dial as it will look at some moment, to check it. "
        "With --play, the same in the terminal, at a moment the keys move through "
        "the day and the year. "
        "With --aim, help to point the finished dial the right way. "
        "With --measure-wall, which way a wall faces, worked out from a shadow on it; "
        "with --showed, the same from what a dial already hanging on it showed.",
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
    wall = parser.add_mutually_exclusive_group()
    wall.add_argument(
        "--wall",
        type=bearing,
        metavar="BEARING",
        help="lay out a dial to hang flat on a wall, instead of one to lie level: "
        "the way the wall faces, in degrees clockwise from true north or as a "
        "compass point, e.g. 225 or SW",
    )
    wall.add_argument(
        "--measure-wall",
        nargs=3,
        metavar=("OUT", "ACROSS", "SIDE"),
        help="instead of drawing a dial, work out the bearing to give --wall from "
        "the shadow of a box held flat against the wall: how far the box stands "
        "out, how far beyond the box its shadow reaches along the wall, and to "
        "which side as you face the wall, e.g. --measure-wall 120 85 left; give "
        "the time on your watch with --at",
    )
    parser.add_argument(
        "--showed",
        type=dial_time,
        metavar="TIME",
        help="instead of drawing a dial, work out which way the wall really faces "
        "from a dial that hangs on it: the bearing that dial was laid out for with "
        "--wall, the time its shadow read on the numbers, before the minutes of "
        "the sheet's table are added, and the time on your watch just then with "
        "--at, e.g. --wall 225 --showed 15:32 --at 6 December 15:30",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--at",
        nargs="+",
        metavar=("DATE", "TIME"),
        help="instead of the sheet, draw the dial with the gnomon's shadow on it at "
        "that time on your watch, e.g. --at 21 June 17:00, and say what it reads; "
        "with --measure-wall or --showed, the time the shadow was measured or read; "
        "needs --tz or --utc-offset",
    )
    mode.add_argument(
        "--play",
        nargs="*",
        metavar=("DATE", "TIME"),
        help="instead of the sheet, show the dial in the terminal with the gnomon's "
        "shadow on it, and move the moment with the keys to watch the shadow go "
        "through the day and the year: it starts at the time given as for --at, "
        "e.g. --play 21 June 17:00, or now if none is given; it writes no file; "
        "needs --tz or --utc-offset",
    )
    mode.add_argument(
        "--aim",
        action="store_true",
        help="instead of drawing the dial, list watch times for today and the mark "
        "the shadow should lie on at each, to turn a flat dial the right way or "
        "to check a wall dial; needs --tz",
    )
    parser.add_argument(
        "--sheets",
        type=int,
        metavar="N",
        help="enlarge the dial, to be read from across a room: the biggest that N "
        "sheets of A4 make when their margins are trimmed and they are glued "
        "together, e.g. 6 for one about 50 cm wide; it is written as a PDF",
    )
    parser.add_argument("--name", help="title for the sheet, e.g. the place name")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("sundial.pdf"),
        help="file to write (default: %(default)s): a PDF of every page, or with a "
        "name ending .svg an SVG of the dial, with the gnomon's pages in others "
        "beside it; --at leaves it alone and writes its picture beside it, with "
        "-shadow added to the name",
    )
    args = parser.parse_args(argv)
    if args.output.suffix.lower() not in (".pdf", ".svg"):
        parser.error(f"-o needs a name ending .pdf or .svg, not {args.output.name!r}")
    if args.sheets is not None and not MIN_SHEETS <= args.sheets <= MAX_SHEETS:
        parser.error(f"--sheets needs a number of sheets from {MIN_SHEETS} to {MAX_SHEETS}")

    if hasattr(sys.stdout, "reconfigure"):
        # The preview uses braille characters and the notes degree signs, which
        # some locales cannot encode.
        sys.stdout.reconfigure(errors="replace")
    size = shutil.get_terminal_size()
    try:
        utc_offset, summer_hours = args.utc_offset, None
        if args.tz:
            utc_offset, summer_hours = zone_offsets(args.tz)
        watch = start = None
        if args.at or args.play is not None:
            if utc_offset is None:
                option = "--at" if args.at else "--play"
                parser.error(f"{option} needs --tz or --utc-offset, to know what your watch says")
            clock = ZoneInfo(args.tz) if args.tz else timezone(timedelta(hours=utc_offset))
            if args.at:
                watch = watch_time(" ".join(args.at), clock)
            else:
                start = watch_time(" ".join(args.play), clock) if args.play else datetime.now(clock)
        found = None
        if args.showed is not None and args.wall is None:
            parser.error("--showed needs --wall, the bearing its dial was laid out for")
        if args.showed is not None and watch is None:
            parser.error("--showed needs --at, to know when the dial showed that")
        if args.measure_wall:
            if watch is None:
                parser.error("--measure-wall needs --at, to know when the shadow was measured")
            found = measure_report(args.latitude, args.longitude, watch, *args.measure_wall)
        else:
            dial = make_dial(args.latitude, args.longitude, utc_offset, summer_hours, args.wall)
            if args.showed is not None:
                found = reading_report(dial, watch, args.showed)
    except ValueError as error:
        parser.error(str(error))

    if found:
        wrapped = [part for sentence in found for part in textwrap.wrap(sentence, size.columns)]
        print("\n".join(wrapped))
        return
    if args.aim:
        if not args.tz:
            parser.error("--aim needs --tz, to know what your watch says")
        zone = ZoneInfo(args.tz)
        print("\n".join(aim_report(dial, zone, datetime.now(zone))))
        return

    output, moment, poster = args.output, None, None
    if args.sheets:
        poster = plan(dial, args.sheets)
        dial = with_gnomon(dial, poster)
        if not watch and not start and not is_pdf(output):
            parser.error("a dial on several sheets is written as a PDF: give -o a name ending .pdf")
    if start:
        problem = play_problem()
        if problem:
            parser.error(problem)
        play(dial, args.name, start)
        return
    if watch:
        moment = look(dial, watch)
        # Never over the sheet itself: a printed shadow would spoil the dial.
        output = output.with_name(f"{output.stem}-shadow{output.suffix}")
        shapes, height = picture(dial, moment, args.name)
        pages = [shapes]
    elif poster:
        pages, height = poster_pages(dial, args.name, poster), PAGE_HEIGHT
    else:
        pages, height = sheet_pages(dial, args.name), PAGE_HEIGHT
    if is_pdf(output):
        try:
            files = {output: to_pdf(pages, height, args.name or format_site(dial))}
        except ValueError as error:
            parser.error(str(error))
    else:
        names = [output, *gnomon_files(dial, output)]
        files = {name: to_svg(shapes, height) for name, shapes in zip(names, pages)}
    for path, content in files.items():
        write(path, content)

    if moment:
        lines = moment_report(dial, args.name, moment, output, size.columns, size.lines)
    else:
        lines = report(dial, args.name, output, size.columns, size.lines, poster, args.sheets or 0)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
