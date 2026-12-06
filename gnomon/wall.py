"""Finding which way a wall faces, from a shadow on it.

Before there is a dial, the shadow is that of a box held against the wall. A
box with one face flat on the wall has its outer upright edges a known
distance out from the wall. The shadow of such an edge is an upright line on
the wall, and how far to the side of the box it falls depends only on that
distance and on how far round from the wall's own direction the sun stands,
not on how high the sun is. The watch says where the sun stands, which leaves
the wall's direction.

Once a dial hangs on the wall, the shadow is its gnomon's. A dial laid out for
one bearing and hung on a wall that faces another reads wrong, and by how much
it is wrong at a known moment says which way the wall does face.
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime

from .dial import Dial, compass_point, wall_problem
from .shadow import _clock, _turn, look, mark_angle, read_marks, sun_direction
from .sheet import format_offset, ring_name, ring_shifts

SIDES = ("left", "right")
# Degrees; a reading that puts the wall further than this from the bearing its dial
# was laid out for is more likely a slip in the reading than a wall measured so badly.
FAR_OUT = 15
# Degrees; if a minute's slip in reading the dial moves the wall further than this,
# the reading says too little about the wall to lay a dial out by.
COARSE = 1


def wall_bearing(sun_bearing: float, out: float, across: float, side: str) -> float:
    """Compass bearing a wall faces, in degrees clockwise from true north.

    `out` is how far the box stands out from the wall and `across` how far
    beyond the box its shadow reaches along the wall, in the same unit; `side`
    is the side of the box the shadow is on for someone facing the wall.
    """
    # Someone facing the wall has their back to the way it faces, so compass bearings
    # grow toward their left; and a sun to the left of square-on throws the shadow right.
    sun_to_left = math.degrees(math.atan2(across, out)) * (1 if side == "right" else -1)
    return (sun_bearing - sun_to_left) % 360


def measure_report(
    latitude: float, longitude: float, watch: datetime, out: str, across: str, side: str
) -> list[str]:
    """Sentences giving the bearing of a wall from a shadow measured on it at `watch`.

    The measurements come as typed on the command line.
    """
    try:
        lengths = float(out), float(across)
        if not (0 < lengths[0] < math.inf and 0 <= lengths[1] < math.inf):
            raise ValueError
        side = SIDES[SIDES.index(side.lower())]
    except ValueError:
        raise ValueError(
            "expected how far the box stands out, how far its shadow reaches and "
            f"left or right, such as 120 85 left, not {out} {across} {side}"
        ) from None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError("latitude must be within 90 degrees and longitude within 180")
    east, north, up = sun_direction(watch, latitude, longitude)
    if up <= 0:
        raise ValueError(
            f"the sun was down at {watch:%H:%M} on {watch.day} {watch:%B} {watch.year}, "
            "so no shadow can have been measured then"
        )
    sun_bearing = math.degrees(math.atan2(east, north)) % 360
    wall = round(wall_bearing(sun_bearing, *lengths, side), 1) % 360
    return [
        f"{watch:%A} {watch.day} {watch:%B} {watch.year}, {watch:%H:%M} on your watch "
        f"({format_offset(watch.utcoffset().total_seconds() / 3600)}).",
        f"The sun was {math.degrees(math.asin(up)):.0f}° up in the "
        f"{compass_point(sun_bearing)} (bearing {sun_bearing:.1f}°).",
        f"A shadow reaching {lengths[1]:g} to the {side} of a box that stands {lengths[0]:g} "
        f"out puts the wall facing {wall:g}° ({compass_point(wall)}).",
        f"To lay out its dial, give --wall {wall:g}. It is worth measuring again at "
        "another time of day first: the two answers should agree to within a degree.",
    ]


def walls_showing(dial: Dial, sun: tuple[float, float, float], angle: float) -> list[float]:
    """Bearings of the walls on which a dial's shadow lies at `angle` under a given sun.

    The dial hangs plumb on each, with the gnomon it was laid out with, and
    `angle` is measured as its marks are. There are at most two such walls;
    the one nearest to the bearing the dial was laid out for comes first.
    """
    east, north, up = sun
    level = math.hypot(east, north)
    sun_bearing = math.degrees(math.atan2(east, north))
    right, top, out = dial.style
    across, along = math.sin(math.radians(angle)), math.cos(math.radians(angle))
    # Seen from a wall that faces `turn` clockwise of the sun's bearing, the sun stands
    # level * sin(turn) to the right and level * cos(turn) out. The shadow runs toward
    #     (right * sun_out - sun_right * out, top * sun_out - up * out),
    # and it lies along the marks' direction where p * cos(turn) + q * sin(turn) = k.
    p = level * (right * along - top * across)
    q = -level * out * along
    k = -up * out * across
    reach = math.hypot(p, q)
    if reach < 1e-12 or abs(k) > reach:
        return []
    middle, spread = math.atan2(q, p), math.acos(k / reach)
    found = []
    for turn in {middle - spread, middle + spread}:
        sun_right, sun_out = level * math.sin(turn), level * math.cos(turn)
        toward = (right * sun_out - sun_right * out) * across + (top * sun_out - up * out) * along
        # The other way along the same line is not the shadow, and a sun behind the wall casts none.
        if sun_out > 1e-9 and toward > 0:
            found.append((sun_bearing + math.degrees(turn)) % 360)
    return sorted(found, key=lambda wall: abs(_turn(wall - dial.wall)))


def _spans(dial: Dial) -> list[tuple[float, float]]:
    """First and last time of each unbroken run of the dial's quarter-hour marks."""
    spans: list[tuple[float, float]] = []
    for mark in dial.marks:
        if spans and mark.time - spans[-1][1] == 0.25:
            spans[-1] = (spans[-1][0], mark.time)
        else:
            spans.append((mark.time, mark.time))
    return spans


def reading_report(dial: Dial, watch: datetime, shown: int) -> list[str]:
    """Sentences giving the bearing of the wall a dial hangs on, from what it showed at `watch`.

    `shown` is the time the shadow's edge read on the dial's numbers, in minutes
    of the day, before the minutes of the sheet's table were added.
    """
    rings = ring_shifts(dial)
    watch_shift = watch.utcoffset().total_seconds() / 3600 - dial.utc_offset
    shift = watch_shift if watch_shift in rings else 0
    ring = f" on its {ring_name(dial, shift)} ring" if len(rings) > 1 else ""
    when = f"{watch:%H:%M} on {watch.day} {watch:%B} {watch.year}"
    sun = sun_direction(watch, dial.latitude, dial.longitude)
    east, north, up = sun
    if up <= 0:
        raise ValueError(f"the sun was down at {when}, so the dial cannot have shown a time then")

    def walls(minutes: int) -> list[float]:
        angle = mark_angle(dial, (minutes / 60 - shift) % 24)
        return [] if angle is None else walls_showing(dial, sun, angle)

    if mark_angle(dial, (shown / 60 - shift) % 24) is None:
        spans = " and ".join(
            f"from {_clock(round((first + shift) * 60))} to {_clock(round((last + shift) * 60))}"
            for first, last in _spans(dial)
        )
        raise ValueError(
            f"the dial for a wall facing {dial.wall:g} degrees has no mark for {_clock(shown)}"
            f"{ring}: its marks there run {spans}"
        )
    candidates = walls(shown)
    if not candidates:
        raise ValueError(
            f"on no wall would this dial have shown {_clock(shown)}{ring} at {when}: "
            "check the reading and the time, or read the dial at another time of day"
        )
    exact = candidates[0]
    found = round(exact, 1) % 360
    sun_bearing = math.degrees(math.atan2(east, north)) % 360
    sentences = [
        f"{watch:%A} {watch.day} {watch:%B} {watch.year}, {watch:%H:%M} on your watch "
        f"({format_offset(watch.utcoffset().total_seconds() / 3600)}).",
        f"The sun was {math.degrees(math.asin(up)):.0f}° up in the "
        f"{compass_point(sun_bearing)} (bearing {sun_bearing:.1f}°).",
    ]

    moment = look(dial, watch)
    due = None if moment.tip is None else read_marks(dial, moment.angle)
    if due is None:
        sentences.append(f"The dial showed {_clock(shown)}{ring}.")
    else:
        due = round((due + shift) * 60)
        fast = (shown - due + 12 * 60) % (24 * 60) - 12 * 60
        how = f"{abs(fast)} min {'fast' if fast > 0 else 'slow'}" if fast else "as it should"
        sentences.append(
            f"On a wall facing {dial.wall:g}° the dial would have shown {_clock(due)}{ring}. "
            f"It showed {_clock(shown)}, {how}."
        )

    # How far the answer moves if the shadow was read a minute out.
    near = [
        min(abs(_turn(wall - exact)) for wall in walls(shown + step))
        for step in (-1, 1)
        if walls(shown + step)
    ]
    answer = f"That puts the wall facing {found:g}° ({compass_point(found)})."
    if near:
        move = f"{max(near):.1f}°" if max(near) >= 0.05 else "less than 0.1°"
        answer += f" A minute either way in the reading moves that by {move}"
        if max(near) > COARSE:
            return sentences + [
                f"{answer}, too much to lay a dial out by: read the dial again at another "
                "time of day."
            ]
        answer += "."
    sentences.append(answer)
    if abs(_turn(found - dial.wall)) > FAR_OUT:
        sentences.append(
            f"That is a long way from {dial.wall:g}°. Check that {_clock(shown)} is what the "
            f"shadow's edge read{ring.replace(' its ', ' the ')}, before the minutes of the "
            "sheet's table were added."
        )
    problem = wall_problem(replace(dial, wall=found))
    if problem:
        return sentences + [f"No dial can be laid out for that: {problem}."]
    # The reading and what the dial should have shown are each rounded to the minute.
    if abs(_turn(exact - dial.wall)) <= (1.5 * max(near) if near else 0.05):
        sentences.append(
            f"That is as near to the {dial.wall:g}° the dial was laid out for as a reading "
            "to the minute can tell, so the dial is right for its wall."
        )
    else:
        sentences.append(
            f"To lay out the next dial, give --wall {found:g}. This takes the dial to hang "
            "plumb with its gnomon square to it, so check both, and read it again at another "
            "time of day first: the answers should agree to within a degree."
        )
    return sentences
