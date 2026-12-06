"""Aiming the dial: watch times at which the shadow should lie on a printed mark."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .dial import Dial, equation_of_time, solar_declination, sun_altitude
from .sheet import ring_shifts

MIN_SUN_ALTITUDE = 5  # degrees; lower than this the shadow is too faint and long to use
MAX_TIMES = 12


@dataclass(frozen=True)
class Sighting:
    watch: datetime  # what a watch in the dial's time zone shows
    mark_time: float  # the hour or half-hour mark the shadow lies on, as dial.marks times it
    ring_shift: float  # hours the ring to read then adds to that time


def sightings(dial: Dial, zone: ZoneInfo, day: date) -> list[Sighting]:
    """Every moment of a day when the shadow lies on an hour or half-hour mark."""
    day_of_year = day.timetuple().tm_yday
    fast = equation_of_time(day_of_year)  # minutes the dial runs ahead of the clock
    declination = solar_declination(day_of_year)
    standard_time = timezone(timedelta(hours=dial.utc_offset))
    midnight = datetime(day.year, day.month, day.day, tzinfo=standard_time)
    found = []
    for mark in dial.marks:
        if mark.time * 2 % 1:
            continue
        if sun_altitude(dial.latitude, declination, dial.hour_angle(mark.time)) < MIN_SUN_ALTITUDE:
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
    if not times:
        return lines + ["The sun stays too low to aim the dial today or tomorrow."]

    def ring_note(sighting: Sighting) -> str:
        if sighting.ring_shift:
            return "on summer time, so use the bold inner numbers"
        return "on winter time, so use the outer numbers"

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
    lines += [
        "",
        "Stand the dial level in the sun. When your watch shows one of these times,",
        "turn the dial until the edge of the shadow that runs out from the centre",
        "lies along that mark.",
    ]
    return lines
