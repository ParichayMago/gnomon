"""Playing with the dial in the terminal: its shadow at a moment that the keys
move through the day and through the year, or that runs through them by itself.
"""

from __future__ import annotations

import calendar
import os
import re
import select
import shutil
import sys
import textwrap
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from time import monotonic
from typing import Callable

try:
    import termios
    import tty
except ImportError:  # Windows has neither
    termios = tty = None

from .dial import Dial
from .shadow import Moment, describe, look, shadow_shapes
from .sheet import face_box, face_shapes, format_site
from .terminal import PICTURE_MAX_COLUMNS, PICTURE_MIN_ROWS, preview

STEP = 10  # minutes from one moment the left and right arrows stop at to the next
PACE = {"day": 0.1, "year": 0.05}  # seconds for a step while the day runs, a day while the year does
IDLE = 0.25  # seconds between looks at the size of the window while no key is pressed
KEY_GAP = 0.05  # seconds to wait for the rest of a key whose code has begun to arrive
KEYS = [
    f"←→ {STEP} min",
    "↑↓ day",
    "PgUp PgDn month",
    "space run day",
    "y run year",
    "n now",
    "q quit",
]

_CODE = re.compile(rb"\x1b\[([0-9;]*)([@-~])|\x1bO(.)|(.)", re.DOTALL)
_UNFINISHED = re.compile(rb"\x1b(\[[0-9;]*|O)?$")
_ARROWS = {b"A": "up", b"B": "down", b"C": "right", b"D": "left"}
_PAGES = {b"5": "pgup", b"6": "pgdn"}


def on_watch(day: date, shows: time, clock: tzinfo) -> datetime:
    """The moment a watch keeping `clock` shows a time on a day. If the clocks go
    forward over that time, the moment it shows as much later as they go."""
    return datetime.combine(day, shows, clock).astimezone(timezone.utc).astimezone(clock)


def step_time(watch: datetime, forward: bool) -> datetime:
    """The next moment a watch shows a round ten minutes, or the last one before.

    It is that much later or earlier by the sun, whatever the clocks do between.
    """
    past = watch.minute % STEP
    minutes = STEP - past if forward else -(past or STEP)
    return (watch.astimezone(timezone.utc) + timedelta(minutes=minutes)).astimezone(watch.tzinfo)


def step_date(day: date, days: int = 0, months: int = 0) -> date:
    """The date so many months and days on, or back. A month too short for the
    day of the month gives its last day."""
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last)) + timedelta(days=days)


class Player:
    """The moment on show, and how the keys and the running of time move it."""

    def __init__(self, watch: datetime, lit: Callable[[datetime], bool]):
        self.lit = lit  # whether the dial has a shadow at a moment
        self.running: str | None = None  # "day" or "year" while one of them runs
        self._show(watch.replace(second=0, microsecond=0))

    def _show(self, watch: datetime) -> None:
        self.watch = watch
        # Kept from day to day, across a day on which no watch shows it.
        self.shows = watch.time().replace(fold=0)

    def _show_day(self, days: int = 0, months: int = 0) -> None:
        day = step_date(self.watch.date(), days, months)
        self.watch = on_watch(day, self.shows, self.watch.tzinfo)

    def press(self, key: str, now: datetime) -> bool:
        """Do what a key asks. False if that is to stop playing."""
        if key in ("q", "\x1b"):
            return False
        if key == " ":
            self.running = None if self.running else "day"
        elif key == "y":
            self.running = None if self.running == "year" else "year"
        elif key == "n":
            self._show(now.replace(second=0, microsecond=0))
        elif key in ("left", "right"):
            self._show(step_time(self.watch, key == "right"))
        elif key in ("up", "down"):
            self._show_day(days=1 if key == "up" else -1)
        elif key in ("pgup", "pgdn"):
            self._show_day(months=1 if key == "pgup" else -1)
        return True

    def tick(self) -> None:
        """Move on by one step of whatever is running."""
        if self.running == "year":
            self._show_day(days=1)
            return
        # The day runs from its first shadow to its last and then begins again,
        # so that the night does not take up half of it.
        day, moment, first = self.watch.date(), self.watch, None
        for _ in range(25 * 60 // STEP):  # the longest day, when the clocks go back
            moment = step_time(moment, forward=True)
            if moment.date() != day:
                moment = on_watch(day, time(), moment.tzinfo)
            first = first or moment
            if self.lit(moment):
                break
        else:
            moment = first  # no shadow all day: every step of it, then
        self._show(moment)


def keys(typed: bytes) -> list[str]:
    """The keys a terminal sent the codes of: arrows and page keys by name, any
    other as the character it types, in lower case."""
    names = []
    for numbers, final, arrow, other in _CODE.findall(typed):
        if final == b"~":
            name = _PAGES.get(numbers.split(b";")[0])
        elif final or arrow:
            name = _ARROWS.get(final or arrow)
        else:
            name = other.decode("latin-1").lower()
        if name:
            names.append(name)
    return names


class Terminal:
    """The terminal while the dial is played with: a screen apart from what was
    in the window, drawn over in place, and keys that arrive as they are pressed."""

    def __enter__(self) -> Terminal:
        self.keyboard = sys.stdin.fileno()
        self.pending: list[str] = []
        self.settings = termios.tcgetattr(self.keyboard)
        tty.setcbreak(self.keyboard)
        # A screen of its own, with no cursor, on which a long line is cut short, not folded.
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l")
        return self

    def __exit__(self, *_) -> None:
        sys.stdout.write("\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        termios.tcsetattr(self.keyboard, termios.TCSADRAIN, self.settings)

    def size(self) -> tuple[int, int]:
        return tuple(shutil.get_terminal_size())

    def show(self, lines: list[str]) -> None:
        """Put lines on the screen in place of what it shows."""
        sys.stdout.write("\x1b[H" + "\x1b[K\n".join(lines) + "\x1b[J")
        sys.stdout.flush()

    def _arrives(self, wait: float) -> bool:
        return bool(select.select([self.keyboard], [], [], wait)[0])

    def key(self, wait: float) -> str | None:
        """The next key pressed, as `keys` names it, or None once `wait` seconds pass without one."""
        until = monotonic() + wait
        while not self.pending:
            if not self._arrives(max(0.0, until - monotonic())):
                return None
            typed = os.read(self.keyboard, 256)
            if not typed:
                return "q"  # the terminal has gone
            while _UNFINISHED.search(typed) and self._arrives(KEY_GAP):
                typed += os.read(self.keyboard, 256)
            self.pending = keys(typed)
        return self.pending.pop(0)


def notes(dial: Dial, name: str | None, moment: Moment, columns: int) -> list[str]:
    """Where the dial is and what it reads at a moment, in lines no longer than `columns`."""
    site = format_site(dial)
    sentences = [f"{name} — {site}" if name else site, *describe(dial, moment)]
    return [line for sentence in sentences for line in textwrap.wrap(sentence, columns)]


def most_notes(dial: Dial, name: str | None, watch: datetime, columns: int) -> int:
    """How many lines `notes` come to at their longest on the day of a moment."""
    day, clock = watch.date(), watch.tzinfo
    moments = (on_watch(day, time(minute // 60, minute % 60), clock) for minute in range(0, 24 * 60, STEP))
    return max(len(notes(dial, name, look(dial, moment), columns)) for moment in moments)


def key_lines(columns: int) -> list[str]:
    """What the keys do, each kept in one piece."""
    lines = textwrap.wrap("  ".join(key.replace(" ", "\xa0") for key in KEYS), columns)
    return [line.replace("\xa0", " ") for line in lines]


def shadow_preview(dial: Dial, moment: Moment, columns: int, rows: int) -> list[str]:
    """The dial with its shadow at a moment, drawn to fit `rows` lines of a terminal `columns` wide."""
    shapes = shadow_shapes(dial, moment) + face_shapes(dial)
    columns, rows = min(columns, PICTURE_MAX_COLUMNS), max(rows, PICTURE_MIN_ROWS)
    return preview(shapes, face_box(dial), columns, rows)


def run(dial: Dial, name: str | None, player: Player, terminal, now=datetime.now) -> None:
    """Show the dial at the player's moment, and again each time a key or the
    running of time moves it, until a key stops the playing.

    `terminal` is a `Terminal`, or something that does as one does.
    """
    shown = None  # the moment and the window the screen was last drawn for
    room = 0  # lines kept for the notes: the most they have come to in a window this wide
    due = 0.0  # when whatever is running is to move on
    while True:
        columns, lines = terminal.size()
        if shown != (player.watch, columns, lines):
            if shown is None or shown[1] != columns:
                room = most_notes(dial, name, player.watch, columns)
            shown = (player.watch, columns, lines)
            moment = look(dial, player.watch)
            said = notes(dial, name, moment, columns)
            # The picture keeps its size while the notes come and go with the sun.
            room = max(room, len(said))
            text = said + [""] * (room - len(said)) + key_lines(columns)
            screen = shadow_preview(dial, moment, columns, lines - len(text)) + text
            terminal.show(screen[-lines:])

        was = player.running
        key = terminal.key(max(0.0, due - monotonic()) if was else IDLE)
        try:
            if key is not None:
                if not player.press(key, now(player.watch.tzinfo)):
                    return
            elif was:
                player.tick()
        except (OverflowError, ValueError):
            player.running = None  # the calendar has no more days that way
        if player.running and (key is None or player.running != was):
            due = monotonic() + PACE[player.running]


def play_problem() -> str | None:
    """Why the dial cannot be played with here, if it cannot."""
    if termios is None:
        return "--play needs a terminal of the kind Linux and macOS have; --at shows a moment anywhere"
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return "--play needs a terminal, to show the dial in and to take the keys from"
    return None


def play(dial: Dial, name: str | None, start: datetime) -> None:
    """Let whoever is at the terminal play with the dial, beginning at the moment
    `start`, and leave the moment they stop at on show."""
    player = Player(start, lambda watch: look(dial, watch).tip is not None)
    with Terminal() as terminal:
        try:
            run(dial, name, player, terminal)
        except KeyboardInterrupt:
            pass
    columns, lines = shutil.get_terminal_size()
    watch, moment = player.watch, look(dial, player.watch)
    at = f"{watch.day} {watch:%B} {watch.year:04d} {watch:%H:%M}"
    text = notes(dial, name, moment, columns)
    text += textwrap.wrap(f"For a PDF of this moment, give --at {at} in place of --play.", columns)
    print("\n".join(shadow_preview(dial, moment, columns, lines - 1 - len(text)) + text))
