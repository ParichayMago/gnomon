"""The dial at one moment: where the sun stands, where the gnomon's shadow falls
and what that reads against a watch.

Nothing here reuses the way the hour lines were laid out. The sun's position
comes straight from the date and time, and the shadow is that of the gnomon as
cut out, cast onto the plate. So a reading that agrees with the watch is a
check on the dial, not a restatement of it.
"""

from __future__ import annotations

import math
import textwrap
from dataclasses import dataclass
from datetime import datetime

from .aim import MIN_SUN_ALTITUDE
from .dial import Dial, sun_coordinates
from .sheet import (
    CX,
    CY,
    R_OUTER,
    Line,
    Polygon,
    Text,
    face_shapes,
    format_offset,
    format_place,
    gnomon_size,
    inner_radius,
    minutes_to_add,
    ring_shifts,
)

COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]
CAPTION_WRAP = 96  # characters per line that fit across the picture


@dataclass(frozen=True)
class Moment:
    watch: datetime  # what a watch in the dial's time zone shows
    altitude: float  # of the sun, degrees above the horizon
    bearing: float  # of the sun, degrees clockwise from true north
    # Where the shadow of the gnomon's top falls, in mm right of and above the dial
    # centre as the face is drawn. None while the sun is down.
    tip: tuple[float, float] | None

    @property
    def angle(self) -> float | None:
        """Direction of the shadow's edge, measured as the dial's marks are."""
        return None if self.tip is None else math.degrees(math.atan2(*self.tip))


def sun_direction(when: datetime, latitude: float, longitude: float) -> tuple[float, float, float]:
    """Unit vector from a place toward the sun: its east, north and upward parts."""
    greenwich_hour_angle, declination = sun_coordinates(when)
    hour_angle = math.radians(greenwich_hour_angle + longitude)
    lat, dec = math.radians(latitude), math.radians(declination)
    return (
        -math.cos(dec) * math.sin(hour_angle),
        math.cos(lat) * math.sin(dec) - math.sin(lat) * math.cos(dec) * math.cos(hour_angle),
        math.sin(lat) * math.sin(dec) + math.cos(lat) * math.cos(dec) * math.cos(hour_angle),
    )


def look(dial: Dial, watch: datetime) -> Moment:
    """The sun and the gnomon's shadow at the moment a watch shows `watch`."""
    east, north, up = sun_direction(watch, dial.latitude, dial.longitude)
    tip = None
    if up > 0:
        base, height = gnomon_size(dial)
        # The face is drawn with the gnomon line upward: north at the top in the
        # northern hemisphere, south at the top in the southern.
        flip = 1 if dial.latitude > 0 else -1
        tip = (-flip * height * east / up, base - flip * height * north / up)
    return Moment(
        watch, math.degrees(math.asin(up)), math.degrees(math.atan2(east, north)) % 360, tip
    )


def _turn(angle: float) -> float:
    return (angle + 180) % 360 - 180


def read_marks(dial: Dial, angle: float) -> float | None:
    """Read a shadow lying at `angle` against the dial's marks, as the eye does.

    Returns the time it shows, as `dial.marks` times them, or None if the
    shadow lies outside the marks.
    """
    by_time = {mark.time: mark for mark in dial.marks}
    for before in dial.marks:
        after = by_time.get((before.time + 0.25) % 24)
        if after is not None:
            part = _turn(angle - before.angle) / _turn(after.angle - before.angle)
            if 0 <= part < 1:
                return before.time + part / 4
    return None


def _clock(minutes: int) -> str:
    hours, minutes = divmod(minutes % (24 * 60), 60)
    return f"{hours:02d}:{minutes:02d}"


def _against_watch(shown: int, watch: datetime) -> str:
    """How a time read off the dial, in minutes of the day, compares with the watch."""
    behind = (watch.hour * 60 + watch.minute - shown + 12 * 60) % (24 * 60) - 12 * 60
    if behind == 0:
        return "the same as your watch"
    return f"{abs(behind)} min {'behind' if behind > 0 else 'ahead of'} your watch"


def describe(dial: Dial, moment: Moment) -> list[str]:
    """Sentences saying where the sun is, what the dial reads and how that suits the watch."""
    watch = moment.watch
    rings = ring_shifts(dial)
    watch_shift = watch.utcoffset().total_seconds() / 3600 - dial.utc_offset
    shift = watch_shift if watch_shift in rings else 0
    kept = format_offset(dial.utc_offset + watch_shift)
    if len(rings) > 1 and watch_shift in rings:
        kept = f"{'summer' if shift else 'winter'} time, {kept}"
    sentences = [
        f"{watch:%A} {watch.day} {watch:%B} {watch.year}, {watch:%H:%M} on your watch ({kept})."
    ]

    if moment.tip is None:
        below = max(1, round(-moment.altitude))
        return sentences + [
            f"The sun is down then, {below}° below the horizon, so there is no shadow to read."
        ]
    where = COMPASS[round(moment.bearing / 45) % 8]
    sun = f"The sun is {moment.altitude:.0f}° up in the {where} (bearing {moment.bearing:.0f}°)."
    if moment.altitude < MIN_SUN_ALTITUDE:
        sun += " That is low, so the shadow is long and faint."
    sentences.append(sun)

    time = read_marks(dial, moment.angle)
    if time is None:
        return sentences + [
            "The shadow's edge falls outside the hours marked, so there is nothing to read."
        ]
    shown = round((time + shift) * 60)
    reading = f"The shadow's edge reads {_clock(shown)}"
    if len(rings) > 1:
        ring = "bold inner" if shift else "outer"
        reading = f"On the {ring} ring the shadow's edge reads {_clock(shown)}"
    if watch_shift == shift:
        sentences.append(f"{reading}, {_against_watch(shown, watch)}.")
    else:
        # No ring of numerals is for the time the watch keeps at this moment.
        hours = watch_shift - shift
        shown += round(hours * 60)
        sentences.append(
            f"{reading}. The dial has no numbers for {kept}, so "
            f"{'add' if hours > 0 else 'subtract'} {abs(hours):g} h: {_clock(shown)}, "
            f"{_against_watch(shown, watch)}."
        )
    add = minutes_to_add(dial, watch.date())
    if add == 0:
        sentences.append("The sheet's table has nothing to add that day.")
    else:
        sentences.append(
            f"The sheet's table says to {'add' if add > 0 else 'subtract'} {abs(add)} min: "
            f"{_clock(shown + add)}, {_against_watch(shown + add, watch)}."
        )
    return sentences


def _clip_to_circle(points: list[tuple[float, float]], radius: float) -> list[tuple[float, float]]:
    """The part of a polygon within `radius` of the origin (a circle of many short sides)."""
    sides = 180
    for side in range(sides):
        a = 2 * math.pi * side / sides
        inside = [radius - (x * math.cos(a) + y * math.sin(a)) for x, y in points]
        kept = []
        for i, (x, y) in enumerate(points):
            j = (i + 1) % len(points)
            if inside[i] >= 0:
                kept.append((x, y))
            if (inside[i] >= 0) != (inside[j] >= 0):
                t = inside[i] / (inside[i] - inside[j])
                kept.append((x + (points[j][0] - x) * t, y + (points[j][1] - y) * t))
        points = kept
    return points


def shadow_shapes(dial: Dial, moment: Moment) -> list:
    """The gnomon's shadow on the dial face, to draw underneath `face_shapes`."""
    if moment.tip is None:
        return []
    base, _ = gnomon_size(dial)
    # The gnomon stands on the line from the centre to (0, base); its shadow is the
    # triangle from that line out to where the shadow of its top falls.
    outline = _clip_to_circle([(0, 0), (0, base), moment.tip], R_OUTER)
    shapes: list = [Polygon(tuple((CX + x, CY - y) for x, y in outline), shade=True)]
    reach, inner = math.hypot(*moment.tip), inner_radius(dial)
    if reach < inner:
        # Carry the edge on to the numerals, as the eye does when the shadow is short.
        x, y = moment.tip
        end = (CX + x * inner / reach, CY - y * inner / reach)
        shapes.append(Line(CX + x, CY - y, *end, 0.25, dashed=True))
    return shapes


def picture(dial: Dial, moment: Moment, name: str | None) -> tuple[list, float]:
    """Shapes of the dial face with the shadow on it and a caption, and the height they need."""
    shapes = shadow_shapes(dial, moment) + face_shapes(dial)
    x, y = CX - R_OUTER, CY + R_OUTER + 10
    place = format_place(dial)
    title = f"{name} — {place}" if name else place
    shapes.append(Text(x, y, title, 4, anchor="start", bold=True))
    y += 6.5
    for sentence in describe(dial, moment):
        for line in textwrap.wrap(sentence, CAPTION_WRAP):
            shapes.append(Text(x, y, line, 3.2, anchor="start"))
            y += 4.4
    return shapes, y + 4
