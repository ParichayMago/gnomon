"""Geometry of a horizontal sundial.

Angles on the dial plate are in degrees, measured clockwise (seen from above)
from the gnomon line. That line runs from the dial centre toward the elevated
celestial pole: true north in the northern hemisphere, true south in the
southern.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

OBLIQUITY = 23.44  # tilt of the Earth's axis, degrees
MIN_LATITUDE = 15.0  # closer to the equator the midday lines crowd together
MAX_LATITUDE = 85.0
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
    marks: tuple[Mark, ...]  # one per quarter hour the sun can be up

    @property
    def gnomon_angle(self) -> float:
        """Angle between the plate and the shadow-casting edge of the gnomon."""
        return abs(self.latitude)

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


def make_dial(
    latitude: float,
    longitude: float,
    utc_offset: float | None = None,
    summer_hours: float | None = None,
) -> Dial:
    """Compute the dial for a place.

    With `utc_offset` (the zone's standard time, in hours) the hour lines are
    shifted so the dial reads that zone's clock instead of local solar time.
    `summer_hours` says how far summer time then moves that clock, if known.
    """
    if not MIN_LATITUDE <= abs(latitude) <= MAX_LATITUDE:
        raise ValueError(
            f"latitude must be between {MIN_LATITUDE:g} and {MAX_LATITUDE:g} degrees "
            "north or south; a flat dial does not work well outside that range"
        )
    if not -180 <= longitude <= 180:
        raise ValueError("longitude must be between -180 and 180 degrees")
    if utc_offset is not None and not -12 <= utc_offset <= 14:
        raise ValueError("UTC offset must be between -12 and +14 hours")

    dial = Dial(latitude, longitude, utc_offset, summer_hours, ())
    limit = max_hour_angle(latitude)
    marks = []
    for quarter in range(24 * 4):
        time = quarter / 4
        hour_angle = dial.hour_angle(time)
        if abs(hour_angle) <= limit:
            marks.append(Mark(time, shadow_angle(latitude, hour_angle)))
    return replace(dial, marks=tuple(marks))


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
    lat, dec, h = (math.radians(v) for v in (latitude, declination, hour_angle))
    return math.degrees(
        math.asin(math.sin(lat) * math.sin(dec) + math.cos(lat) * math.cos(dec) * math.cos(h))
    )
