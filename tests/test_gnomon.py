import contextlib
import io
import math
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from bundle import bundle
from gnomon.__main__ import (
    coordinate,
    correction_note,
    main,
    moment_report,
    report,
    watch_time,
    zone_offsets,
)
from gnomon.aim import aim_report, describe_mark, sightings
from gnomon.dial import (
    equation_of_time,
    make_dial,
    max_hour_angle,
    shadow_angle,
    solar_declination,
    sun_altitude,
    sun_coordinates,
)
from gnomon.shadow import describe, look, picture, read_marks, shadow_shapes, sun_direction
from gnomon.sheet import (
    ARROW,
    CX,
    CY,
    MONTHS,
    R_OUTER,
    Line,
    Polygon,
    Text,
    face_box,
    face_shapes,
    gnomon_size,
    minutes_to_add,
    notes_shapes,
    reading_note,
    sheet_shapes,
    table_cells,
    to_svg,
)
from gnomon.terminal import preview


def angles(dial):
    return {int(m.time): m.angle for m in dial.hour_marks}


class DialTest(unittest.TestCase):
    def test_hour_lines_match_published_table_for_40_north(self):
        # Standard horizontal-dial table for latitude 40 degrees.
        for hours_after_noon, expected in [(1, 9.77), (2, 20.36), (3, 32.73), (4, 48.07), (5, 67.37)]:
            self.assertAlmostEqual(shadow_angle(40, 15 * hours_after_noon), expected, places=2)
            self.assertAlmostEqual(shadow_angle(40, -15 * hours_after_noon), -expected, places=2)
        self.assertAlmostEqual(shadow_angle(40, 90), 90)
        self.assertAlmostEqual(shadow_angle(40, 105), 180 - 67.37, places=2)

    def test_solar_time_dial_is_symmetric_about_noon(self):
        lines = angles(make_dial(40, -75))
        self.assertAlmostEqual(lines[12], 0)
        self.assertAlmostEqual(lines[9], -lines[15])

    def test_longitude_shifts_lines_to_clock_time(self):
        # Lisbon is 9.14 degrees west of its zone meridian, so the sun is due
        # south about 37 minutes after the clock says 12.
        lines = angles(make_dial(38.72, -9.14, utc_offset=0))
        self.assertAlmostEqual(lines[12], shadow_angle(38.72, -9.14))
        self.assertLess(lines[12], 0)
        self.assertGreater(lines[13], 0)

    def test_only_hours_with_possible_sun_are_marked(self):
        self.assertAlmostEqual(max_hour_angle(38.72), 110.3, places=1)
        self.assertEqual(sorted(angles(make_dial(38.72, -9.14, utc_offset=0))), list(range(6, 20)))
        self.assertEqual(sorted(angles(make_dial(69.65, 18.96, utc_offset=1))), list(range(24)))

    def test_southern_dial_mirrors_northern(self):
        north, south = make_dial(35, 0), make_dial(-35, 0)
        self.assertEqual(south.pole, "south")
        self.assertEqual(south.gnomon_angle, 35)
        for hour, angle in angles(north).items():
            self.assertAlmostEqual(angles(south)[hour], -angle)

    def test_rejects_places_a_flat_dial_cannot_serve(self):
        for latitude, longitude in [(1.3, 103.8), (89, 0), (40, 200)]:
            with self.assertRaises(ValueError):
                make_dial(latitude, longitude)

    def test_sun_height_through_the_year(self):
        self.assertAlmostEqual(solar_declination(172), 23.44, delta=0.2)  # 21 June
        self.assertAlmostEqual(solar_declination(355), -23.44, delta=0.2)  # 21 December
        self.assertAlmostEqual(solar_declination(80), 0, delta=0.6)  # 21 March
        # At noon the sun stands at 90 degrees minus latitude plus declination.
        self.assertAlmostEqual(sun_altitude(38.72, 23.44, 0), 90 - 38.72 + 23.44)
        self.assertAlmostEqual(sun_altitude(38.72, 0, 90), 0)
        self.assertLess(sun_altitude(38.72, -23.44, 100), 0)

    def test_equation_of_time_extremes_and_zeros(self):
        # Almanac values: 14 min 14 s slow on 11 February, 16 min 27 s fast on 3 November.
        self.assertAlmostEqual(equation_of_time(date(2026, 2, 11)), -14.23, delta=0.05)
        self.assertAlmostEqual(equation_of_time(date(2026, 11, 3)), 16.45, delta=0.05)
        self.assertAlmostEqual(equation_of_time(date(2026, 4, 15)), 0, delta=0.2)
        self.assertAlmostEqual(equation_of_time(date(2026, 9, 1)), 0, delta=0.2)
        # In December it falls half a minute a day, so the midday of the place matters.
        east, west = (equation_of_time(date(2026, 12, 20), longitude) for longitude in (150, -150))
        self.assertAlmostEqual(east - west, 0.41, delta=0.03)


class SheetTest(unittest.TestCase):
    def setUp(self):
        self.dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)

    def test_gnomon_template_has_the_latitude_angle_and_fits(self):
        for latitude in (15, 38.72, -52, 85):
            base, height = gnomon_size(make_dial(latitude, 0))
            self.assertAlmostEqual(math.degrees(math.atan2(height, base)), abs(latitude))
            self.assertLessEqual(base, 55)
            self.assertLessEqual(height, 64 + 1e-9)

    def test_table_gives_whole_minutes_for_every_day(self):
        self.assertEqual(minutes_to_add(self.dial, date(2026, 12, 6)), -9)
        self.assertEqual(minutes_to_add(self.dial, date(2026, 2, 11)), 14)
        self.assertEqual(minutes_to_add(self.dial, date(2026, 11, 3)), -16)
        self.assertEqual(minutes_to_add(self.dial, date(2028, 2, 29)), 12)
        self.assertEqual(table_cells(self.dial, 5), [(1, 8, -3), (9, 18, -4), (19, 29, -3), (30, 31, -2)])
        days = 0
        for month in range(1, 13):
            cells = table_cells(self.dial, month)
            # The cells follow one another without a gap, and a number never comes twice running.
            self.assertEqual(cells[0][0], 1)
            for (_, until, minutes), (start, _, after) in zip(cells, cells[1:]):
                self.assertEqual(start, until + 1)
                self.assertEqual(abs(after - minutes), 1)
            for start, until, minutes in cells:
                for day in range(start, until + 1):
                    self.assertEqual(minutes_to_add(self.dial, date(2028, month, day)), minutes)
            days += cells[-1][1]
        self.assertEqual(days, 366)

    def test_table_is_within_a_minute_of_the_sun_for_years(self):
        for longitude in (-9.14, 151.21):
            dial = make_dial(38.72, longitude)
            when, worst = datetime(2026, 1, 1, 8, tzinfo=timezone.utc), 0
            while when.year < 2046:
                # Minutes mean solar time at this longitude is ahead of the sun.
                hour_angle, _ = sun_coordinates(when)
                mean_hour_angle = (when.hour - 12) * 15
                add = -((hour_angle - mean_hour_angle + 180) % 360 - 180) * 4
                local = when + timedelta(hours=longitude / 15)
                worst = max(worst, abs(add - minutes_to_add(dial, local.date())))
                when += timedelta(hours=29)
            self.assertLess(worst, 1)

    def table_parts(self, dial):
        """The table as drawn: {month: [(left, right, text)]} from its lines and numbers."""
        shapes = notes_shapes(dial, None)
        tops = {s.y: s.text for s in shapes if isinstance(s, Text) and s.text in MONTHS}
        rows = {}
        for middle, month in tops.items():
            uprights = sorted(
                s.x1
                for s in shapes
                if isinstance(s, Line) and s.x1 == s.x2 and s.y1 < middle < s.y2
            )
            numbers = sorted(
                (s.x, s.text, s.size)
                for s in shapes
                if isinstance(s, Text) and s.y == middle and s.anchor == "middle"
            )
            self.assertEqual(len(numbers), len(uprights) - 1)
            rows[month] = list(zip(uprights, uprights[1:], numbers))
        return rows

    def test_table_numbers_sit_inside_their_cells_under_the_right_days(self):
        for dial in (self.dial, make_dial(-33.87, 151.21, 10, 1), make_dial(60, -150)):
            shapes = notes_shapes(dial, None)
            rows = self.table_parts(dial)
            first_row = min(s.y for s in shapes if isinstance(s, Text) and s.text in MONTHS)
            above = [s for s in shapes if isinstance(s, Text) and s.text.isdigit() and s.y < first_row]
            scale = {int(s.text): s.x for s in above}
            self.assertEqual(sorted(scale), [1, 5, 10, 15, 20, 25, 30])
            day_width = (scale[30] - scale[1]) / 29
            self.assertEqual(list(rows.values())[0][0][0], list(rows.values())[11][0][0])
            for index, month in enumerate(MONTHS, start=1):
                cells = table_cells(dial, index)
                self.assertEqual(len(rows[month]), len(cells))
                for (left, right, (x, text, size)), (start, until, minutes) in zip(rows[month], cells):
                    self.assertEqual(text.replace("−", "-"), f"{minutes:+d}" if minutes else "0")
                    # Each day of the cell lies under its tick on the scale.
                    self.assertLess(left, scale[1] + (start - 1) * day_width)
                    self.assertGreater(right, scale[1] + (until - 1) * day_width)
                    self.assertLessEqual(right - left, (until - start + 1) * day_width + 3)
                    # Digits are about 0.56 em wide and signs 0.58 em.
                    width = size * (0.58 * (len(text) > 1) + 0.56 * sum(c.isdigit() for c in text))
                    self.assertAlmostEqual(x, (left + right) / 2)
                    self.assertGreater(right - left, width + 0.4, (month, text))

    def test_everything_on_the_sheet_keeps_inside_the_margins(self):
        long_name = "Lisbon, on the windowsill of the room that faces the river and the bridge"
        dials = [self.dial, make_dial(85, 0), make_dial(-15, 151.21, 10), make_dial(69.65, 18.96, 1, 1)]
        for dial in dials:
            for name in (None, "Lisbon", long_name):
                for s in sheet_shapes(dial, name):
                    if isinstance(s, Line):
                        points = [(s.x1, s.y1), (s.x2, s.y2)]
                    elif isinstance(s, Text):
                        # Letters average about half an em; bold ones a little more.
                        width = len(s.text) * s.size * (0.6 if s.bold else 0.5)
                        left = s.x - (width / 2 if s.anchor == "middle" else 0)
                        points = [(left, s.y - s.size / 2), (left + width, s.y + s.size / 2)]
                    else:
                        continue
                    for x, y in points:
                        self.assertTrue(10 <= x <= 200 and 10 <= y <= 290, (dial.latitude, name, s))

    def test_title_is_in_the_corner_clear_of_the_dial(self):
        long_name = "Lisbon, on the windowsill of the room that faces the river and the bridge"
        for name in ("Lisbon", long_name):
            title = next(s for s in notes_shapes(self.dial, name) if s.bold)
            self.assertEqual(title.text, name)
            self.assertLessEqual(title.size, 5)
            right, bottom = title.x + len(name) * title.size * 0.6, title.y + title.size / 2
            self.assertLess(right, CX - 3)  # the north arrow
            self.assertGreater(math.hypot(right - CX, bottom - CY), R_OUTER)

    def test_reading_note(self):
        self.assertEqual(reading_note(make_dial(40, -75)), "Reads local solar time, not clock time.")
        self.assertEqual(
            reading_note(self.dial),
            "Inner numbers show summer time (UTC+1), outer numbers winter time (UTC+0).",
        )
        self.assertEqual(reading_note(make_dial(28.6, 77.2, 5.5, 0)), "Reads clock time for UTC+5:30.")
        self.assertEqual(
            reading_note(make_dial(40, -75, -5)),
            "Reads clock time for UTC−5. Add the extra hour when summer time is in force.",
        )

    def numerals(self, dial):
        """Numerals on the face as {(text, bold): (distance from centre, x, y)}."""
        return {
            (s.text, s.bold): (math.hypot(s.x - CX, s.y - CY), s.x, s.y)
            for s in face_shapes(dial)
            if isinstance(s, Text) and s.text.isdigit()
        }

    def test_summer_time_gets_its_own_ring_inside_the_winter_ring(self):
        numerals = self.numerals(self.dial)
        self.assertEqual(len(numerals), 2 * 14)
        for hour in range(6, 20):
            winter_r, winter_x, winter_y = numerals[str(hour), False]
            summer_r, summer_x, summer_y = numerals[str(hour + 1), True]
            self.assertLess(summer_r, winter_r - 10)
            # Both numbers sit on the same hour line.
            self.assertAlmostEqual(
                math.atan2(winter_x - CX, CY - winter_y), math.atan2(summer_x - CX, CY - summer_y)
            )
        labels = {s.text for s in face_shapes(self.dial) if isinstance(s, Text)}
        self.assertLessEqual({"summer time", "winter time"}, labels)

    def test_half_hour_summer_time_is_numbered_on_the_half_hour_marks(self):
        dial = make_dial(-31.55, 159.08, utc_offset=10.5, summer_hours=0.5)  # Lord Howe Island
        angle_at = {mark.time: mark.angle for mark in dial.marks}
        r, x, y = self.numerals(dial)["12", True]
        self.assertAlmostEqual(math.degrees(math.atan2(x - CX, CY - y)), angle_at[11.5])

    def test_one_ring_without_known_summer_time(self):
        for dial in (make_dial(40, -75), make_dial(40, -75, -5), make_dial(28.6, 77.2, 5.5, 0)):
            numerals = self.numerals(dial)
            self.assertEqual(len(numerals), len(dial.hour_marks))
            self.assertFalse(any(bold for _, bold in numerals))
            self.assertNotIn("winter time", {s.text for s in face_shapes(dial) if isinstance(s, Text)})

    def test_numerals_do_not_run_into_each_other(self):
        for latitude in (15, 25, 38.72, 60, -15, 84):
            for summer in (0, 1):
                shapes = face_shapes(make_dial(latitude, 3, 0, summer))
                texts = [s for s in shapes if isinstance(s, Text) and s.text.isdigit()]
                for a in texts:
                    for b in texts:
                        if a is not b and abs(a.y - b.y) < a.size:
                            # Digits are about 0.56 em wide.
                            widths = 0.56 * a.size * (len(a.text) + len(b.text)) / 2
                            self.assertGreater(abs(a.x - b.x), widths, (latitude, summer, a, b))

    def test_svg_is_a_well_formed_a4_page_with_every_hour(self):
        root = ET.fromstring(to_svg(sheet_shapes(self.dial, "Café <&> Lisbon")))
        self.assertEqual((root.get("width"), root.get("height")), ("210mm", "297mm"))
        self.assertEqual(root.get("viewBox"), "0 0 210 297")
        texts = [t.text for t in root.iter("{http://www.w3.org/2000/svg}text")]
        self.assertIn("Café <&> Lisbon", texts)
        for hour in range(6, 21):
            self.assertIn(str(hour), texts)

    def test_face_box_leaves_out_the_empty_part_of_the_ring(self):
        full_height = 2 * R_OUTER + ARROW + 4
        left, top, right, bottom = face_box(self.dial)
        self.assertLess(bottom - top, 0.7 * full_height)
        left, top, right, bottom = face_box(make_dial(69.65, 18.96, utc_offset=1, summer_hours=1))
        self.assertAlmostEqual(bottom - top, full_height, delta=1)

    def test_preview_shows_numerals_and_fits_the_given_space(self):
        shapes, box = face_shapes(self.dial), face_box(self.dial)
        for columns, rows in [(60, 100), (200, 15)]:
            lines = preview(shapes, box, columns, rows)
            self.assertLessEqual(len(lines), rows)
            self.assertLessEqual(max(map(len, lines)), columns)
            text = "\n".join(lines)
            self.assertIn("true north", text)
            for hour in range(6, 20):
                self.assertIn(str(hour), text)


class AimTest(unittest.TestCase):
    def setUp(self):
        try:
            self.lisbon = ZoneInfo("Europe/Lisbon")
            self.london = ZoneInfo("Europe/London")
        except Exception:
            self.skipTest("no time zone database on this machine")
        self.dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)

    def by_watch(self, dial, zone, day):
        return {f"{s.watch:%H:%M}": describe_mark(s) for s in sightings(dial, zone, day)}

    def test_dial_runs_fast_in_november_and_slow_in_february(self):
        # On the Greenwich meridian the sun is due south at about 11:44 in early
        # November and 12:14 in mid February.
        greenwich = make_dial(51.48, 0, utc_offset=0, summer_hours=1)
        self.assertEqual(self.by_watch(greenwich, self.london, date(2026, 11, 3))["11:44"], "the 12 line")
        self.assertEqual(self.by_watch(greenwich, self.london, date(2026, 2, 11))["12:14"], "the 12 line")

    def test_winter_sightings_name_outer_ring_marks(self):
        times = self.by_watch(self.dial, self.lisbon, date(2026, 12, 6))
        self.assertEqual(times["12:51"], "the 13 line")
        self.assertEqual(times["13:21"], "the half-hour mark between 13 and 14")
        self.assertEqual(min(times), "08:21")  # the sun is too low before
        self.assertEqual(max(times), "16:21")

    def test_summer_sightings_name_inner_ring_marks(self):
        found = sightings(self.dial, self.lisbon, date(2026, 7, 1))
        self.assertTrue(all(s.ring_shift == 1 for s in found))
        # The winter 13 line carries 14 on the summer ring, and July's sun runs about 4 minutes slow.
        self.assertEqual(self.by_watch(self.dial, self.lisbon, date(2026, 7, 1))["14:04"], "the 14 line")

    def test_shadow_really_lies_on_the_mark_at_the_watch_time(self):
        for day in (date(2026, 2, 11), date(2026, 7, 1), date(2026, 11, 3), date(2026, 12, 7)):
            for s in sightings(self.dial, self.lisbon, day):
                # Cast the gnomon's shadow at that moment and read it off the marks. Watch
                # times are rounded to the minute, so it is within half a minute or so.
                shown = read_marks(self.dial, look(self.dial, s.watch).angle)
                self.assertAlmostEqual(shown * 60, s.mark_time * 60, delta=0.65, msg=s.watch)

    def test_half_hour_summer_time_marks(self):
        dial = make_dial(-31.55, 159.08, utc_offset=10.5, summer_hours=0.5)
        times = self.by_watch(dial, ZoneInfo("Australia/Lord_Howe"), date(2026, 12, 6))
        self.assertIn("the 11 mark", times.values())
        self.assertIn("the line between 11 and 12", times.values())

    def test_report_lists_upcoming_times_and_fits_a_terminal(self):
        out = aim_report(self.dial, self.lisbon, datetime(2026, 12, 6, 12, 30, tzinfo=self.lisbon))
        self.assertEqual(out[0], "It is 12:30 on Sunday 6 December in Europe/Lisbon.")
        self.assertEqual(out[1], "Your watch is on winter time, so use the outer numbers.")
        self.assertEqual(out[4], "  12:51   the 13 line")
        self.assertNotIn("  12:21   the half-hour mark between 12 and 13", out)
        self.assertIn("  Tomorrow:", out)
        self.assertLessEqual(len(out), 23)
        self.assertLessEqual(max(map(len, out)), 80)

    def test_report_after_sunset_starts_tomorrow(self):
        out = aim_report(self.dial, self.lisbon, datetime(2026, 12, 6, 18, 5, tzinfo=self.lisbon))
        self.assertEqual(out[4:6], ["  Tomorrow:", "  08:21   the half-hour mark between 8 and 9"])

    def test_report_says_when_the_clocks_change_overnight(self):
        # Summer time starts in Lisbon on 29 March 2026.
        out = aim_report(self.dial, self.lisbon, datetime(2026, 3, 28, 17, 30, tzinfo=self.lisbon))
        self.assertEqual(out[1], "Your watch is on winter time, so use the outer numbers.")
        change = out.index("  By now your watch is on summer time, so use the bold inner numbers:")
        self.assertEqual(out[change - 1], "  Tomorrow:")
        self.assertEqual(out[change + 1], "  08:05   the 8 line")
        self.assertLessEqual(len(out), 23)

    def test_report_in_polar_night(self):
        dial, oslo = make_dial(69.65, 18.96, utc_offset=1, summer_hours=1), ZoneInfo("Europe/Oslo")
        out = aim_report(dial, oslo, datetime(2026, 12, 6, 10, 0, tzinfo=oslo))
        self.assertEqual(out[1], "The sun stays too low to aim the dial today or tomorrow.")


class ShadowTest(unittest.TestCase):
    def setUp(self):
        try:
            self.lisbon = ZoneInfo("Europe/Lisbon")
        except Exception:
            self.skipTest("no time zone database on this machine")
        self.dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)

    def look(self, *when):
        return look(self.dial, datetime(*when, tzinfo=self.lisbon))

    def test_sun_stands_where_the_almanacs_put_it(self):
        def utc(*when):
            return datetime(*when, tzinfo=timezone.utc)

        def declination(when):  # at the north pole the sun's height is its declination
            return math.degrees(math.asin(sun_direction(when, 90, 0)[2]))

        # Meeus, Astronomical Algorithms, example 25.a.
        self.assertAlmostEqual(declination(utc(1992, 10, 13)), -7.785, delta=0.01)
        self.assertAlmostEqual(declination(utc(2026, 3, 20, 14, 46)), 0, delta=0.01)  # equinox
        self.assertAlmostEqual(declination(utc(2026, 6, 21, 8, 24)), 23.437, delta=0.01)  # solstice
        # At Greenwich the sun is due south at 11:43:33 on 3 November and 12:14:14 on 11 February.
        for when in (utc(2026, 11, 3, 11, 43, 33), utc(2026, 2, 11, 12, 14, 14)):
            east, north, up = sun_direction(when, 51.48, 0)
            self.assertAlmostEqual(math.degrees(math.atan2(east, -north)), 0, delta=0.05)
        # It rises in the east and is overhead on the equator at an equinox noon.
        self.assertGreater(sun_direction(utc(2026, 3, 20, 6, 30), 0, 0)[0], 0.99)
        self.assertGreater(sun_direction(utc(2026, 3, 20, 12, 7), 0, 0)[2], 0.999)

    def test_shadow_of_the_gnomon_top(self):
        # Solar noon in Lisbon on 21 June 2026 is at 13:38 summer time: the sun is due
        # south, so the shadow runs along the gnomon line and on past the gnomon's foot.
        moment = self.look(2026, 6, 21, 13, 38)
        base, height = gnomon_size(self.dial)
        self.assertAlmostEqual(moment.altitude, 90 - 38.72 + 23.44, delta=0.05)
        self.assertAlmostEqual(moment.tip[0], 0, delta=0.2)
        self.assertAlmostEqual(moment.tip[1], base + height / math.tan(math.radians(74.72)), delta=0.1)
        # In the afternoon the sun is in the west and the shadow points east.
        afternoon = self.look(2026, 6, 21, 17, 0)
        self.assertAlmostEqual(afternoon.bearing, 266, delta=1)
        self.assertGreater(afternoon.tip[0], 40)
        self.assertIsNone(self.look(2026, 6, 21, 22, 0).tip)

    def test_reading_the_cast_shadow_and_adding_the_table_gives_the_watch_time_all_year(self):
        places = [
            (38.72, -9.14, "Europe/Lisbon"),
            (-33.87, 151.21, "Australia/Sydney"),
            (69.65, 18.96, "Europe/Oslo"),  # Tromsø: marks all the way round
            (-31.55, 159.08, "Australia/Lord_Howe"),  # half-hour summer time
        ]
        for latitude, longitude, name in places:
            zone = ZoneInfo(name)
            dial = make_dial(latitude, longitude, *zone_offsets(name))
            when, read = datetime(2026, 1, 1, tzinfo=timezone.utc), 0
            while when.year < 2030:
                watch = when.astimezone(zone)
                moment = look(dial, watch)
                if moment.altitude > 5:
                    shown = read_marks(dial, moment.angle) + watch.utcoffset().total_seconds() / 3600
                    behind = watch.hour * 60 + watch.minute - (shown - dial.utc_offset) * 60
                    behind = (behind + 720) % 1440 - 720
                    # Whole minutes on the sheet can do no better than half a minute; the rest
                    # is the sun's drift during the day and from one year to the next.
                    add = minutes_to_add(dial, watch.date())
                    self.assertAlmostEqual(behind, add, delta=0.9, msg=(name, watch))
                    read += 1
                when += timedelta(hours=7, minutes=13)
            self.assertGreater(read, 1600)

    def test_shadow_outside_the_marks_reads_nothing(self):
        self.assertIsNone(read_marks(self.dial, 170))
        self.assertAlmostEqual(read_marks(self.dial, shadow_angle(38.72, -9.14)), 12)

    def test_describes_a_summer_afternoon(self):
        self.assertEqual(
            describe(self.dial, self.look(2026, 6, 21, 17, 0)),
            [
                "Sunday 21 June 2026, 17:00 on your watch (summer time, UTC+1).",
                "The sun is 45° up in the west (bearing 266°).",
                "On the bold inner ring the shadow's edge reads 16:58, 2 min behind your watch.",
                "The sheet's table says to add 2 min: 17:00, the same as your watch.",
            ],
        )

    def test_describes_a_winter_morning(self):
        out = describe(self.dial, self.look(2026, 11, 3, 10, 0))
        self.assertEqual(out[0], "Tuesday 3 November 2026, 10:00 on your watch (winter time, UTC+0).")
        self.assertEqual(
            out[2:],
            [
                "On the outer ring the shadow's edge reads 10:16, 16 min ahead of your watch.",
                "The sheet's table says to subtract 16 min: 10:00, the same as your watch.",
            ],
        )

    def test_describes_a_day_with_nothing_to_add(self):
        out = describe(self.dial, self.look(2026, 9, 1, 12, 0))
        self.assertEqual(
            out[2:],
            [
                "On the bold inner ring the shadow's edge reads 12:00, the same as your watch.",
                "The sheet's table has nothing to add that day.",
            ],
        )

    def test_describes_night_and_a_low_sun(self):
        out = describe(self.dial, self.look(2026, 6, 21, 22, 0))
        self.assertEqual(
            out[1:], ["The sun is down then, 10° below the horizon, so there is no shadow to read."]
        )
        out = describe(self.dial, self.look(2026, 6, 21, 6, 40))
        self.assertTrue(out[1].endswith("That is low, so the shadow is long and faint."), out[1])
        self.assertIn("reads 06:38", out[2])

    def test_describes_a_single_ring_dial(self):
        dial = make_dial(38.72, -9.14, utc_offset=0)
        out = describe(dial, look(dial, datetime(2026, 6, 21, 16, 0, tzinfo=timezone.utc)))
        self.assertEqual(out[0], "Sunday 21 June 2026, 16:00 on your watch (UTC+0).")
        self.assertEqual(out[2], "The shadow's edge reads 15:58, 2 min behind your watch.")

    def test_says_when_no_ring_is_for_the_watch(self):
        # In 1994 Portugal kept central European time, two hours ahead of the dial's winter ring.
        out = describe(self.dial, self.look(1994, 6, 21, 17, 0))
        if "UTC+2" not in out[0]:
            self.skipTest("time zone database has no history")
        self.assertEqual(
            out[2],
            "On the outer ring the shadow's edge reads 14:58. The dial has no numbers for "
            "UTC+2, so add 2 h: 16:58, 2 min behind your watch.",
        )

    def test_shadow_is_drawn_from_the_gnomon_and_stays_on_the_dial(self):
        for when in [(2026, 6, 21, 17, 0), (2026, 12, 21, 9, 0), (2026, 6, 21, 6, 40)]:
            moment = self.look(*when)
            shadow = shadow_shapes(self.dial, moment)[0]
            self.assertTrue(shadow.shade)
            self.assertEqual(shadow.points[:2], ((CX, CY), (CX, CY - gnomon_size(self.dial)[0])))
            for x, y in shadow.points:
                self.assertLessEqual(math.hypot(x - CX, y - CY), R_OUTER + 0.05)
            # Its far corners lie along the edge that is read, or on the rim.
            edge = [
                math.degrees(math.atan2(x - CX, CY - y))
                for x, y in shadow.points[2:]
                if math.hypot(x - CX, y - CY) < R_OUTER - 0.05
            ]
            for angle in edge:
                self.assertAlmostEqual(angle, moment.angle, places=6)
        self.assertEqual(shadow_shapes(self.dial, self.look(2026, 6, 21, 22, 0)), [])

    def test_short_shadow_is_carried_on_to_the_numerals(self):
        # With one ring of numerals the hour lines run further out than a midsummer noon shadow.
        dial = make_dial(38.72, -9.14, utc_offset=0)
        moment = look(dial, datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc))
        shadow, line = shadow_shapes(dial, moment)
        self.assertTrue(line.dashed)
        self.assertAlmostEqual(math.hypot(line.x1 - CX, line.y1 - CY), math.hypot(*moment.tip))
        self.assertAlmostEqual(math.hypot(line.x2 - CX, line.y2 - CY), R_OUTER - 11.5)
        self.assertAlmostEqual(math.degrees(math.atan2(line.x2 - CX, CY - line.y2)), moment.angle)
        self.assertEqual(len(shadow_shapes(self.dial, self.look(2026, 6, 21, 17, 0))), 1)

    def test_picture_is_the_face_with_the_shadow_under_it_and_a_caption(self):
        moment = self.look(2026, 6, 21, 17, 0)
        shapes, height = picture(self.dial, moment, "Lisbon")
        self.assertIsInstance(shapes[0], Polygon)
        self.assertLess(height, 297)
        root = ET.fromstring(to_svg(shapes, height))
        self.assertEqual(root.get("viewBox"), f"0 0 210 {height:g}")
        self.assertEqual(root.get("height"), f"{height:g}mm")
        svg = "{http://www.w3.org/2000/svg}"
        self.assertEqual(root.find(f"{svg}g")[0].get("fill"), "#c4c4c4")
        texts = {t.text: float(t.get("y")) for t in root.iter(f"{svg}text")}
        self.assertIn("Lisbon — 38.72° N, 9.14° W", texts)
        for sentence in describe(self.dial, moment):
            self.assertLess(CY + R_OUTER, texts[sentence])
            self.assertLess(texts[sentence], height)
        self.assertNotIn("Gnomon: 38.7° at the dot", texts)

    def test_terminal_picture_shades_the_shadow_and_keeps_the_numerals(self):
        moment = self.look(2026, 6, 21, 17, 0)
        box = face_box(self.dial)
        plain = preview(face_shapes(self.dial), box, 72, 19)
        shaded = preview(shadow_shapes(self.dial, moment) + face_shapes(self.dial), box, 72, 19)

        def dots(lines):
            return sum(bin(ord(c) - 0x2800).count("1") for c in "".join(lines) if c >= "\u2800")

        self.assertGreater(dots(shaded), dots(plain) + 40)
        # Nothing is shaded on the morning side of the gnomon.
        middle = max(map(len, plain)) // 2
        self.assertEqual([line[: middle - 1] for line in shaded], [line[: middle - 1] for line in plain])
        for hour in range(6, 21):
            self.assertIn(str(hour), "\n".join(shaded))

    def test_report_fits_the_terminal_window(self):
        for when in [(2026, 6, 21, 17, 0), (2026, 12, 21, 9, 0), (2026, 6, 21, 22, 0)]:
            moment = self.look(*when)
            for columns, lines in [(80, 24), (50, 40), (200, 60)]:
                out = moment_report(self.dial, "Lisbon", moment, Path("dial-shadow.svg"), columns, lines)
                self.assertLessEqual(len(out), lines - 1, (when, columns, lines))
                self.assertLessEqual(max(map(len, out)), columns, (when, columns, lines))
                self.assertIn("Wrote dial-shadow.svg", "\n".join(out))


class CommandLineTest(unittest.TestCase):
    def setUp(self):
        # main() fits what it prints to the window, which must not be whichever one the tests run in.
        window = mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 24)))
        window.start()
        self.addCleanup(window.stop)

    def test_coordinates_accept_signs_and_compass_letters(self):
        latitude, longitude = coordinate("N", "S"), coordinate("E", "W")
        self.assertEqual(latitude("38.72"), 38.72)
        self.assertEqual(latitude("33.87S"), -33.87)
        self.assertEqual(longitude("9.14 w"), -9.14)
        self.assertEqual(longitude("-9.14"), -9.14)
        for bad in ("9.14N", "-9.14W", "west", ""):
            with self.assertRaises(Exception):
                longitude(bad)

    def test_zone_offsets(self):
        try:
            self.assertEqual(zone_offsets("Europe/Lisbon"), (0, 1))
        except ValueError:
            self.skipTest("no time zone database on this machine")
        self.assertEqual(zone_offsets("Australia/Sydney"), (10, 1))
        self.assertEqual(zone_offsets("Asia/Kolkata"), (5.5, 0))
        with self.assertRaises(ValueError):
            zone_offsets("Mars/Olympus")

    def test_watch_time_reads_dates_however_they_are_written(self):
        utc = timezone.utc
        this_year = date.today().year
        for text, expected in [
            ("21 June 17:00", datetime(this_year, 6, 21, 17, 0, tzinfo=utc)),
            ("21 jun 2027 5pm", datetime(2027, 6, 21, 17, 0, tzinfo=utc)),
            ("June 21, 2027 5:30 PM", datetime(2027, 6, 21, 17, 30, tzinfo=utc)),
            ("2027-06-21T17:00", datetime(2027, 6, 21, 17, 0, tzinfo=utc)),
            ("2027-06-21 07:05", datetime(2027, 6, 21, 7, 5, tzinfo=utc)),
            ("1 January 2027 12am", datetime(2027, 1, 1, 0, 0, tzinfo=utc)),
            ("1 January 2027 12pm", datetime(2027, 1, 1, 12, 0, tzinfo=utc)),
        ]:
            self.assertEqual(watch_time(text, utc), expected, text)
        bad_ones = ["21 June", "17:00", "21 June 17", "31 June 17:00", "21 Ju 17:00", "21 Juno 17:00"]
        for bad in bad_ones + ["21 June 25:00", "21 June 13pm", "tomorrow"]:
            with self.assertRaises(ValueError, msg=bad):
                watch_time(bad, utc)

    def test_watch_time_follows_the_zone_and_rejects_a_skipped_hour(self):
        try:
            lisbon = ZoneInfo("Europe/Lisbon")
        except Exception:
            self.skipTest("no time zone database on this machine")
        self.assertEqual(watch_time("21 June 2026 17:00", lisbon).utcoffset(), timedelta(hours=1))
        self.assertEqual(watch_time("21 December 2026 17:00", lisbon).utcoffset(), timedelta(0))
        with self.assertRaisesRegex(ValueError, "clocks go forward"):
            watch_time("29 March 2026 01:30", lisbon)

    def test_todays_note_agrees_with_the_sheet(self):
        dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)
        self.assertEqual(
            correction_note(dial, date(2026, 12, 6)),
            "Today (6 Dec) subtract 9 min from the reading. To aim the dial, add --aim.",
        )
        self.assertIn("add 14 min to the reading", correction_note(dial, date(2026, 2, 11)))
        self.assertIn("needs no adjustment", correction_note(dial, date(2026, 9, 1)))

    def test_report_fits_the_terminal_window(self):
        dials = [
            make_dial(38.72, -9.14, utc_offset=0, summer_hours=1),
            make_dial(-33.87, 151.21, utc_offset=10),
            make_dial(69.65, 18.96, utc_offset=1, summer_hours=1),  # 24 hour lines
        ]
        long_name = "Lisbon, on the windowsill of the room that faces the river and the bridge"
        for dial in dials:
            for columns, lines in [(80, 24), (50, 40), (200, 60)]:
                for name in (None, long_name):
                    out = report(dial, name, Path("dial.svg"), columns, lines)
                    self.assertLessEqual(len(out), lines - 1, (dial.latitude, columns, lines))
                    self.assertLessEqual(max(map(len, out)), columns, (dial.latitude, columns, lines))
                    text = "\n".join(out)
                    for mark in dial.hour_marks:
                        self.assertIn(f"{int(mark.time):2d}h {mark.angle:+7.1f}", text)

    def test_run_prints_the_dial_and_writes_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dial.svg"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["38.72N", "9.14W", "--utc-offset", "0", "--name", "Lisbon", "-o", str(path)])
            self.assertIn("Lisbon — 38.72° N, 9.14° W", out.getvalue())
            self.assertIn(f"Wrote {path}", out.getvalue())
            self.assertIn("12h    -5.7", out.getvalue())
            ET.parse(path)

    def test_bad_input_exits_with_a_message(self):
        for arguments, message in [
            (["1.3", "103.8"], "latitude must be between"),
            (["38.72", "-9.14", "--aim"], "--aim needs --tz"),
            (["38.72", "-9.14", "--utc-offset", "0", "--aim"], "--aim needs --tz"),
            (["38.72", "-9.14", "--at", "21", "June", "17:00"], "--at needs --tz or --utc-offset"),
            (["38.72", "-9.14", "--utc-offset", "0", "--at", "21 June"], "expected a date and time"),
            (["38.72", "-9.14", "--utc-offset", "0", "--at", "21 June 17:00", "--aim"], "not allowed"),
        ]:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                main(arguments)
            self.assertIn(message, err.getvalue())

    def test_aim_prints_times_and_writes_no_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dial.svg"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["38.72N", "9.14W", "--tz", "Europe/Lisbon", "--aim", "-o", str(path)])
            self.assertIn("in Europe/Lisbon.", out.getvalue().splitlines()[0])
            self.assertFalse(path.exists())


    def test_path_of_the_file_written_stays_in_one_piece(self):
        dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)
        moment = look(dial, datetime(2026, 6, 21, 16, 0, tzinfo=timezone.utc))
        folder = Path("/var/folders/xz/4k_qp9x15s7dy0gn_8b2v1mc0000gn/T/tmpntgly6py/My sun-dial sheets")
        for columns, lines in [(80, 24), (50, 40), (200, 60)]:
            for path, out in [
                (folder / "dial.svg", report(dial, "Lisbon", folder / "dial.svg", columns, lines)),
                (
                    folder / "dial-shadow.svg",
                    moment_report(dial, "Lisbon", moment, folder / "dial-shadow.svg", columns, lines),
                ),
            ]:
                wrote = [line for line in out if line.startswith("Wrote ")]
                self.assertEqual(len(wrote), 1)
                self.assertTrue(wrote[0].startswith(f"Wrote {path}"), wrote[0])
                # Only that line may be wider than the window, which folds it; all still fits.
                self.assertLessEqual(max(len(line) for line in out if line != wrote[0]), columns)
                rows = sum(max(1, math.ceil(len(line) / columns)) for line in out)
                self.assertLessEqual(rows, lines - 1, (path.name, columns, lines))

    def test_at_shows_the_moment_and_leaves_the_sheet_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            # A folder name as long as a Mac's temporary folders have, with a space and a hyphen.
            folder = Path(folder) / ("0123456789" * 6) / "My sun-dial sheets"
            folder.mkdir(parents=True)
            sheet = folder / "dial.svg"
            sheet.write_text("the sheet to print")
            for when in (["21", "June", "2026", "16:00"], ["21 June 2026 16:00"]):
                out = io.StringIO()
                arguments = ["38.72N", "9.14W", "--utc-offset", "0", "--name", "Lisbon", "-o", str(sheet)]
                with contextlib.redirect_stdout(out):
                    main(arguments + ["--at"] + when)
                self.assertIn("The shadow's edge reads 15:58, 2 min behind your watch.", out.getvalue())
                self.assertIn(f"Wrote {folder / 'dial-shadow.svg'}", out.getvalue())
            self.assertEqual(sheet.read_text(), "the sheet to print")
            root = ET.parse(folder / "dial-shadow.svg").getroot()
            self.assertIn("#c4c4c4", [e.get("fill") for e in root.iter()])


class BundleTest(unittest.TestCase):
    def test_single_file_bundle_runs_on_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "gnomon.pyz"
            bundle(archive)
            # Run from another directory, so nothing is picked up from this checkout.
            run = subprocess.run(
                [sys.executable, str(archive), "38.72N", "9.14W", "--utc-offset", "0", "-o", "dial.svg"],
                cwd=folder,
                capture_output=True,
                text=True,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("Wrote dial.svg", run.stdout)
            ET.parse(Path(folder) / "dial.svg")


if __name__ == "__main__":
    unittest.main()
