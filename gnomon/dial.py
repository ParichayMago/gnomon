"""Geometry of a sundial on a level plate or on a wall.

Angles on the dial plate are in degrees, measured clockwise from the top of the
face as it is drawn. On a level plate, seen from above, the top is the gnomon
line, which runs from the dial centre toward the elevated celestial pole: true
north in the northern hemisphere, true south in the southern. On a wall, seen
by someone facing it, the top is straight up.

Directions in the sky and on the ground are unit vectors, given as their east,
north and upward parts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

OBLIQUITY = 23.44  # tilt of the Earth's axis, degrees
MIN_LATITUDE = 15.0  # closer to the equator the midday lines crowd together
MAX_LATITUDE = 85.0
# A wall dial's gnomon must rise as far from its plate as a flat dial's does at those latitudes.
MIN_GNOMON_ANGLE, MAX_GNOMON_ANGLE = MIN_LATITUDE, MAX_LATITUDE
COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]
J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Mark:
    time: float  # hours on the dial's clock, 0 <= time < 24
    angle: float


@dataclass(frozen=True)
class Dial:
    latitude: float  # degrees, north positive
    longitude: float  # degrees, east positive
    utc_offset: float | None  # hours; None means the dial reads local solar time
    summer_hours: float | None  # how far summer time moves the zone's clock; None if unknown
    marks: tuple[Mark, ...]  # one per quarter hour the sun can shine on the plate
    # Compass bearing a wall dial faces, in degrees clockwise from true north;
    # None for a dial on a level plate.
    wall: float | None = None
    # How much of its full size, beside the face, the gnomon is. Less than 1 on a
    # dial enlarged over several sheets whose gnomon, as much enlarged, could not
    # be cut from one. The dial reads the same; its shadows are that much shorter.
    gnomon_part: float = 1.0

    def on_plate(self, direction: tuple[float, float, float]) -> tuple[float, float, float]:
        """How far a direction runs to the right on the face as drawn, toward its top
        and out of the plate, toward whoever is reading the dial."""
        east, north, up = direction
        if self.wall is None:
            flip = 1 if self.latitude > 0 else -1
            return flip * east, flip * north, up
        facing = math.radians(self.wall)
        out = east * math.sin(facing) + north * math.cos(facing)
        return north * math.sin(facing) - east * math.cos(facing), up, out

    @property
    def style(self) -> tuple[float, float, float]:
        """Direction of the gnomon's shadow-casting edge from the dial centre, as
        `on_plate` gives it. The edge is parallel to the Earth's axis, and of the
        two ways along the axis this is the one that comes out of the plate."""
        lat = math.radians(self.latitude)
        right, top, out = self.on_plate((0.0, math.cos(lat), math.sin(lat)))
        return (right, top, out) if out > 0 else (-right, -top, -out)

    @property
    def gnomon_angle(self) -> float:
        """Angle between the plate and the shadow-casting edge of the gnomon."""
        if self.wall is None:
            return abs(self.latitude)
        return math.degrees(math.asin(self.style[2]))

    @property
    def gnomon_line(self) -> float:
        """Direction of the line the gnomon stands on, measured as the marks are."""
        right, top, _ = self.style
        return math.degrees(math.atan2(right, top))

    @property
    def pole(self) -> str:
        return "north" if self.latitude > 0 else "south"

    @property
    def hour_marks(self) -> tuple[Mark, ...]:
        return tuple(m for m in self.marks if m.time == int(m.time))

    def hour_angle(self, time: float) -> float:
        """Hour angle of the sun, in -180..180, when the shadow shows `time` on the dial."""
        clock_to_solar = 0.0 if self.utc_offset is None else self.longitude / 15 - self.utc_offset
        return ((time + clock_to_solar - 12) * 15 + 180) % 360 - 180


def shadow_angle(latitude: float, hour_angle: float) -> float:
    """Direction of the gnomon's shadow when the sun is at `hour_angle`.

    The hour angle is 0 at local solar noon and grows 15 degrees an hour.
    """
    lat = math.radians(latitude)
    h = math.radians(hour_angle)
    return math.degrees(math.atan2(math.sin(lat) * math.sin(h), math.cos(h)))


def max_hour_angle(latitude: float) -> float:
    """Largest hour angle at which the sun is up on some day of the year."""
    x = math.tan(math.radians(abs(latitude))) * math.tan(math.radians(OBLIQUITY))
    return 180.0 if x >= 1 else math.degrees(math.acos(-x))


def sun_vector(latitude: float, declination: float, hour_angle: float) -> tuple[float, float, float]:
    """Direction of the sun as seen from a latitude, from how far north of the
    celestial equator it stands and its hour angle."""
    lat, dec, h = (math.radians(v) for v in (latitude, declination, hour_angle))
    return (
        -math.cos(dec) * math.sin(h),
        math.cos(lat) * math.sin(dec) - math.sin(lat) * math.cos(dec) * math.cos(h),
        math.sin(lat) * math.sin(dec) + math.cos(lat) * math.cos(dec) * math.cos(h),
    )


def wall_shadow_angle(dial: Dial, hour_angle: float) -> float:
    """Direction of the gnomon's shadow on a wall dial when the sun is at `hour_angle`.

    The shadow lies where the plane through the gnomon's edge and the sun meets
    the wall. That plane turns about the edge with the hour angle alone, so the
    sun of the equinoxes stands for the sun of every day.
    """
    right, top, out = dial.style
    sun_right, sun_top, sun_out = dial.on_plate(sun_vector(dial.latitude, 0, hour_angle))
    # Taken this way round, the direction is on the shadow's side of the centre for any
    # sun in front of the wall, even at an hour when the equinox sun itself is behind it.
    across, along = right * sun_out - sun_right * out, top * sun_out - sun_top * out
    return math.degrees(math.atan2(across, along))


def wall_can_be_lit(dial: Dial, hour_angle: float) -> bool:
    """Whether on some day of the year the sun at `hour_angle` is up and in front of the wall."""
    steps = 60  # through the year's declinations, far finer than a quarter hour of sun
    for step in range(-steps, steps + 1):
        sun = sun_vector(dial.latitude, OBLIQUITY * step / steps, hour_angle)
        # A sun exactly on the horizon and in the plane of the wall lights nothing.
        if min(sun[2], dial.on_plate(sun)[2]) > 1e-9:
            return True
    return False


def shortest_shadow(dial: Dial, hour_angle: float) -> float | None:
    """How far from the dial centre the shadow of the gnomon's top ends with the sun
    at `hour_angle`, on the day of the year it is shortest there, as a multiple of
    the length of the gnomon's base. None if no sun at that hour angle lights the plate.

    On a wall that faces the midday sun that day is in midwinter, when the low
    sun meets the wall most squarely.
    """
    line = math.radians(dial.gnomon_line)
    rise = math.tan(math.radians(dial.gnomon_angle))
    shortest = None
    steps = 60  # through the year's declinations, as for `wall_can_be_lit`
    for step in range(-steps, steps + 1):
        sun = sun_vector(dial.latitude, OBLIQUITY * step / steps, hour_angle)
        right, top, out = dial.on_plate(sun)
        if min(sun[2], out) > 1e-9:
            # The top stands over the far end of the base, as high as the gnomon rises there.
            reach = math.hypot(math.sin(line) - rise * right / out, math.cos(line) - rise * top / out)
            shortest = reach if shortest is None else min(shortest, reach)
    return shortest


def wall_limit(latitude: float, gnomon_angle: float) -> float:
    """How far from due north or south a wall faces when its dial's gnomon rises
    `gnomon_angle` from it, in degrees; 0 if no wall at that latitude gives as much."""
    x = math.sin(math.radians(gnomon_angle)) / max(math.cos(math.radians(latitude)), 1e-12)
    return 0.0 if x >= 1 else math.degrees(math.acos(x))


def make_dial(
    latitude: float,
    longitude: float,
    utc_offset: float | None = None,
    summer_hours: float | None = None,
    wall: float | None = None,
) -> Dial:
    """Compute the dial for a place.

    With `utc_offset` (the zone's standard time, in hours) the hour lines are
    shifted so the dial reads that zone's clock instead of local solar time.
    `summer_hours` says how far summer time then moves that clock, if known.
    With `wall`, the compass bearing a wall faces, the dial is one to hang flat
    on that wall instead of one to lie level.
    """
    if wall is None and not MIN_LATITUDE <= abs(latitude) <= MAX_LATITUDE:
        raise ValueError(
            f"latitude must be between {MIN_LATITUDE:g} and {MAX_LATITUDE:g} degrees "
            "north or south; a flat dial does not work well outside that range"
        )
    if not -90 <= latitude <= 90:
        raise ValueError("latitude must be between -90 and 90 degrees")
    if not -180 <= longitude <= 180:
        raise ValueError("longitude must be between -180 and 180 degrees")
    if utc_offset is not None and not -12 <= utc_offset <= 14:
        raise ValueError("UTC offset must be between -12 and +14 hours")

    if wall is None:
        dial = Dial(latitude, longitude, utc_offset, summer_hours, ())
        limit = max_hour_angle(latitude)
    else:
        dial = Dial(latitude, longitude, utc_offset, summer_hours, (), wall % 360)
        problem = wall_problem(dial)
        if problem:
            raise ValueError(problem)
    marks = []
    for quarter in range(24 * 4):
        time = quarter / 4
        hour_angle = dial.hour_angle(time)
        if wall is None:
            lit, angle = abs(hour_angle) <= limit, shadow_angle(latitude, hour_angle)
        else:
            lit, angle = wall_can_be_lit(dial, hour_angle), wall_shadow_angle(dial, hour_angle)
        if lit:
            marks.append(Mark(time, angle))
    return replace(dial, marks=tuple(marks))


def wall_problem(dial: Dial) -> str | None:
    """Why a wall will not take a dial and which walls at that latitude would, or
    None if it will take one."""
    if MIN_GNOMON_ANGLE <= dial.gnomon_angle <= MAX_GNOMON_ANGLE:
        return None
    flat = dial.gnomon_angle < MIN_GNOMON_ANGLE
    problem = (
        f"a dial on a wall facing {dial.wall:g} degrees at this latitude would have its "
        f"gnomon {dial.gnomon_angle:.0f} degrees from the wall, too "
        f"{'flat against it' if flat else 'nearly square to it'} to lay out well"
    )
    if flat:
        limit = math.floor(wall_limit(dial.latitude, MIN_GNOMON_ANGLE))
        if limit < 1:
            return f"{problem}; no wall this near the pole does better"
        return f"{problem}; the wall must face within {limit} degrees of due north or south"
    limit = math.ceil(wall_limit(dial.latitude, MAX_GNOMON_ANGLE))
    return f"{problem}; the wall must face at least {limit} degrees away from due north and south"


def sun_coordinates(when: datetime) -> tuple[float, float]:
    """Where the sun stands at a moment, in degrees: how far west of the Greenwich
    meridian (its Greenwich hour angle) and how far north of the celestial equator.

    The Astronomical Almanac's low-precision formulas, good to about 0.01
    degrees (a few seconds of time) between 1950 and 2050.
    """
    days = (when - J2000).total_seconds() / 86400
    anomaly = math.radians(357.528 + 0.9856003 * days)
    ecliptic_longitude = math.radians(
        280.460 + 0.9856474 * days + 1.915 * math.sin(anomaly) + 0.020 * math.sin(2 * anomaly)
    )
    tilt = math.radians(23.439 - 0.0000004 * days)
    right_ascension = math.atan2(
        math.cos(tilt) * math.sin(ecliptic_longitude), math.cos(ecliptic_longitude)
    )
    declination = math.asin(math.sin(tilt) * math.sin(ecliptic_longitude))
    greenwich_sidereal = 280.46061837 + 360.98564736629 * days
    return (greenwich_sidereal - math.degrees(right_ascension)) % 360, math.degrees(declination)


def equation_of_time(day: date, longitude: float = 0.0) -> float:
    """Minutes by which a sundial runs ahead of mean time at midday on a date.

    It changes by up to half a minute a day, so the midday is that of the
    place: give its longitude.
    """
    midday = datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)
    hour_angle, _ = sun_coordinates(midday - timedelta(hours=longitude / 15))
    return ((hour_angle + longitude + 180) % 360 - 180) * 4


def solar_declination(day_of_year: int) -> float:
    """Degrees the sun stands north of the celestial equator on a day of the year.

    Spencer's series, good to about a tenth of a degree.
    """
    g = 2 * math.pi * (day_of_year - 1) / 365
    return math.degrees(
        0.006918
        - 0.399912 * math.cos(g)
        + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g)
        + 0.00148 * math.sin(3 * g)
    )


def sun_altitude(latitude: float, declination: float, hour_angle: float) -> float:
    """Degrees the sun stands above the horizon; negative when it is down."""
    return math.degrees(math.asin(sun_vector(latitude, declination, hour_angle)[2]))


def compass_point(bearing: float) -> str:
    """The nearest of the eight compass points to a bearing in degrees."""
    return COMPASS[round(bearing / 45) % 8]
