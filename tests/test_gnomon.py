import contextlib
import io
import math
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bundle import bundle
from gnomon.__main__ import coordinate, main, report, zone_offsets
from gnomon.aim import aim_report, describe_mark, sightings
from gnomon.dial import (
    equation_of_time,
    make_dial,
    max_hour_angle,
    shadow_angle,
    solar_declination,
    sun_altitude,
)
from gnomon.sheet import (
    ARROW,
    CX,
    CY,
    R_OUTER,
    Text,
    face_box,
    face_shapes,
    gnomon_size,
    reading_note,
    sheet_shapes,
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
        self.assertAlmostEqual(equation_of_time(42), -14.2, delta=0.5)  # 11 February
        self.assertAlmostEqual(equation_of_time(307), 16.4, delta=0.5)  # 3 November
        self.assertAlmostEqual(equation_of_time(105), 0, delta=0.5)  # 15 April
        self.assertAlmostEqual(equation_of_time(244), 0, delta=0.5)  # 1 September


class SheetTest(unittest.TestCase):
    def setUp(self):
        self.dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)

    def test_gnomon_template_has_the_latitude_angle_and_fits(self):
        for latitude in (15, 38.72, -52, 85):
            base, height = gnomon_size(make_dial(latitude, 0))
            self.assertAlmostEqual(math.degrees(math.atan2(height, base)), abs(latitude))
            self.assertLessEqual(base, 55)
            self.assertLessEqual(height, 64 + 1e-9)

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
        self.assertEqual(self.by_watch(self.dial, self.lisbon, date(2026, 7, 1))["14:03"], "the 14 line")

    def test_shadow_really_lies_on_the_mark_at_the_watch_time(self):
        angle_at = {mark.time: mark.angle for mark in self.dial.marks}
        for day in (date(2026, 2, 11), date(2026, 7, 1), date(2026, 11, 3)):
            fast = equation_of_time(day.timetuple().tm_yday)
            for s in sightings(self.dial, self.lisbon, day):
                utc = s.watch.astimezone(timezone.utc)
                solar_hours = utc.hour + utc.minute / 60 + self.dial.longitude / 15 + fast / 60
                shadow = shadow_angle(self.dial.latitude, (solar_hours - 12) * 15)
                # Watch times are rounded to the minute, a quarter of a degree of hour angle.
                self.assertAlmostEqual(shadow, angle_at[s.mark_time], delta=0.25)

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
        self.assertEqual(out[4:6], ["  Tomorrow:", "  08:22   the half-hour mark between 8 and 9"])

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


class CommandLineTest(unittest.TestCase):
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
            self.assertIn("12h    -5.7", out.getvalue())
            ET.parse(path)

    def test_bad_input_exits_with_a_message(self):
        for arguments, message in [
            (["1.3", "103.8"], "latitude must be between"),
            (["38.72", "-9.14", "--aim"], "--aim needs --tz"),
            (["38.72", "-9.14", "--utc-offset", "0", "--aim"], "--aim needs --tz"),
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
