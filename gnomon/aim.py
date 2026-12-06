"""Aiming the dial: watch times at which the shadow should lie on a printed mark.

A flat dial is turned until it does. A wall dial cannot be turned, so there the
same times check that it hangs true and that the wall faces the way it was laid
out for.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .dial import Dial, equation_of_time, solar_declination, sun_altitude, sun_vector
from .sheet import ring_name, ring_shifts

# Degrees; with the sun lower than this, or this close to grazing a wall, the
# shadow is too faint and long to use.
MIN_SUN_ALTITUDE = 5
MAX_TIMES = 12


@dataclass(frozen=True)
class Sighting:
    watch: datetime  # what a watch in the dial's time zone shows
    mark_time: float  # the hour or half-hour mark the shadow lies on, as dial.marks times it
    ring_shift: float  # hours the ring to read then adds to that time


def sightings(dial: Dial, zone: ZoneInfo, day: date) -> list[Sighting]:
    """Every moment of a day when the shadow lies on an hour or half-hour mark."""
    fast = equation_of_time(day, dial.longitude)  # minutes the dial runs ahead of the clock
    declination = solar_declination(day.timetuple().tm_yday)
    standard_time = timezone(timedelta(hours=dial.utc_offset))
    midnight = datetime(day.year, day.month, day.day, tzinfo=standard_time)
    found = []
    for mark in dial.marks:
        if mark.time * 2 % 1:
            continue
        hour_angle = dial.hour_angle(mark.time)
        if sun_altitude(dial.latitude, declination, hour_angle) < MIN_SUN_ALTITUDE:
            continue
        # On a wall the sun must also stand clear of the wall's own plane.
        _, _, out = dial.on_plate(sun_vector(dial.latitude, declination, hour_angle))
        if math.degrees(math.asin(out)) < MIN_SUN_ALTITUDE:
            continue
        watch = (midnight + timedelta(minutes=round(mark.time * 60 - fast))).astimezone(zone)
        shift = watch.utcoffset().total_seconds() / 3600 - dial.utc_offset
        found.append(Sighting(watch, mark.time, shift if shift in ring_shifts(dial) else 0))
    return found


def describe_mark(sighting: Sighting) -> str:
    """Name the mark by the numerals of the ring in use."""
    on_hour_line = sighting.mark_time == int(sighting.mark_time)
    reading = sighting.mark_time + sighting.ring_shift
    if reading == int(reading):
        return f"the {int(reading) % 24} {'line' if on_hour_line else 'mark'}"
    before = math.floor(reading)
    kind = "line" if on_hour_line else "half-hour mark"
    return f"the {kind} between {before % 24} and {(before + 1) % 24}"


def aim_report(dial: Dial, zone: ZoneInfo, now: datetime) -> list[str]:
    """Lines telling someone with a watch how to turn the dial to face the right way."""
    lines = [f"It is {now:%H:%M} on {now:%A} {now.day} {now:%B} in {zone.key}."]
    days = (now.date(), now.date() + timedelta(days=1))
    times = sorted(
        (s for day in days for s in sightings(dial, zone, day) if s.watch > now + timedelta(minutes=1)),
        key=lambda sighting: sighting.watch,
    )[:MAX_TIMES]
    on_wall = dial.wall is not None
    if not times:
        if on_wall:
            return lines + ["The sun does not shine on the wall well enough today or tomorrow."]
        return lines + ["The sun stays too low to aim the dial today or tomorrow."]

    def ring_note(sighting: Sighting) -> str:
        season = "summer" if sighting.ring_shift else "winter"
        return f"on {season} time, so use the {ring_name(dial, sighting.ring_shift)} numbers"

    two_rings = len(ring_shifts(dial)) > 1
    if two_rings:
        lines.append(f"Your watch is {ring_note(times[0])}.")
    lines += ["", "  Watch   Shadow lies on"]
    for previous, sighting in zip([None] + times, times):
        today = sighting.watch.date() == now.date()
        if not today and (previous is None or previous.watch.date() == now.date()):
            lines.append("  Tomorrow:")
        if two_rings and previous and previous.ring_shift != sighting.ring_shift:
            lines.append(f"  By now your watch is {ring_note(sighting)}:")
        lines.append(f"  {sighting.watch:%H:%M}   {describe_mark(sighting)}")
    if on_wall:
        lines += [
            "",
            "A wall cannot be turned, so this is a check. With the dial hung on the wall,",
            "at each of these times the edge of the shadow that runs out from the centre",
            "should lie along that mark. If it does not, and the arrow is straight up, the",
            f"wall does not face {dial.wall:g}°: --showed finds what it does face from the reading.",
        ]
    else:
        lines += [
            "",
            "Stand the dial level in the sun. When your watch shows one of these times,",
            "turn the dial until the edge of the shadow that runs out from the centre",
            "lies along that mark.",
        ]
    return lines
