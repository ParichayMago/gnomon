import contextlib
import io
import math
import os
import re
import select
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

try:
    import fcntl
    import pty
    import termios
except ImportError:  # Windows
    pty = None

from bundle import bundle
from gnomon.__main__ import (
    bearing,
    coordinate,
    correction_note,
    dial_time,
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
    shortest_shadow,
    solar_declination,
    sun_altitude,
    sun_coordinates,
)
from gnomon.pdf import text_width, to_pdf
from gnomon.play import KEYS, Player, key_lines, keys, run, step_date
from gnomon.poster import (
    OVERLAP,
    STEP,
    TILE_MARGIN,
    describe_poster,
    face_width,
    key_shapes,
    numeral_height,
    plan,
    poster_pages,
    tile_shapes,
    tile_window,
    with_gnomon,
)
from gnomon.shadow import (
    describe,
    look,
    mark_angle,
    picture,
    read_marks,
    shadow_shapes,
    sun_direction,
)
from gnomon.sheet import (
    ARROW,
    CHECK,
    CX,
    CY,
    FOOT,
    FRAME,
    MONTHS,
    NOTES_X,
    R_OUTER,
    STEPS_X,
    Circle,
    Line,
    Polygon,
    Text,
    Window,
    face_bounds,
    face_box,
    face_centre,
    face_shapes,
    gnomon_foot,
    gnomon_shapes,
    gnomon_sheet_shapes,
    gnomon_size,
    line_numerals,
    line_reach,
    minutes_to_add,
    notes_shapes,
    parts_shapes,
    reading_note,
    sheet_pages,
    sheet_shapes,
    table_cells,
    to_svg,
)
from gnomon.terminal import preview
from gnomon.wall import measure_report, reading_report, wall_bearing, walls_showing


def angles(dial):
    return {int(m.time): m.angle for m in dial.hour_marks}


def turn(angle):
    """An angle brought into -180..180, to compare directions either side of straight down."""
    return (angle + 180) % 360 - 180


def pdf_objects(data):
    """The numbered objects of a PDF, found as a reader finds them: from the end of
    the file to the table that says where each one starts."""
    table = int(re.search(rb"startxref\n(\d+)\n%%EOF\n$", data).group(1))
    head = re.match(rb"xref\n0 (\d+)\n", data[table:])
    entries = data[table + head.end():]
    objects = {}
    for number in range(1, int(head.group(1))):
        entry = entries[20 * number:20 * number + 20]
        assert re.fullmatch(rb"\d{10} 00000 n \n", entry), entry
        found = re.match(rb"(\d+) 0 obj\n(.*?)\nendobj\n", data[int(entry[:10]):], re.S)
        assert int(found.group(1)) == number
        objects[number] = found.group(2).decode("ascii")
    return objects


def pdf_pages(data):
    """The drawing instructions of each page of a PDF, in order."""
    objects = pdf_objects(data)
    root = int(re.search(rb"/Root (\d+) 0 R", data).group(1))
    pages = objects[int(re.search(r"/Pages (\d+) 0 R", objects[root]).group(1))]
    drawings = []
    for kid in re.findall(r"(\d+) 0 R", re.search(r"/Kids \[(.*?)\]", pages).group(1)):
        contents = objects[int(re.search(r"/Contents (\d+) 0 R", objects[int(kid)]).group(1))]
        found = re.fullmatch(r"<< /Length (\d+) >>\nstream\n(.*)endstream", contents, re.S)
        assert int(found.group(1)) == len(found.group(2))
        drawings.append(found.group(2))
    return drawings


def hung_angle(dial, when, wall):
    """Where the shadow lies on a dial hung plumb on a wall facing `wall`, whichever
    wall it was laid out for; None if the sun is not on that wall.

    It is the shadow of the top of the gnomon as cut out for the dial, cast on
    the wall it hangs on.
    """
    sun = sun_direction(when, dial.latitude, dial.longitude)
    right, top, out = replace(dial, wall=wall % 360).on_plate(sun)
    if sun[2] <= 0 or out <= 0:
        return None
    (foot_x, foot_y), (_, height) = gnomon_foot(dial), gnomon_size(dial)
    return math.degrees(math.atan2(foot_x - height * right / out, foot_y - height * top / out))


def hung_reading(dial, when, wall):
    """What that shadow reads against the dial's marks, in minutes of the day, or None."""
    angle = hung_angle(dial, when, wall)
    time = None if angle is None else read_marks(dial, angle)
    return None if time is None else time * 60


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

    def test_south_wall_matches_published_table_for_40_north(self):
        # Standard vertical direct-south table for latitude 40 degrees: angles from the
        # noon line, which hangs straight down from the centre.
        dial = make_dial(40, -75, wall=180)
        lines = angles(dial)
        self.assertAlmostEqual(abs(lines[12]), 180)
        for hours_after_noon, expected in [(1, 11.60), (2, 23.86), (3, 37.45), (4, 53.00), (5, 70.72)]:
            # Someone facing the wall looks north, with the afternoon sun in the west on
            # their left: afternoon shadows fall to the right of the noon line, morning
            # ones to the left.
            self.assertAlmostEqual(lines[12 + hours_after_noon], 180 - expected, places=2)
            self.assertAlmostEqual(lines[12 - hours_after_noon], expected - 180, places=2)
        # Such a wall is a level plate 90 degrees of latitude away.
        self.assertAlmostEqual(dial.gnomon_angle, 50)
        self.assertAlmostEqual(abs(dial.gnomon_line), 180)
        for hour, angle in lines.items():
            self.assertAlmostEqual(turn(angle - (180 - shadow_angle(50, 15 * (hour - 12)))), 0)

    def test_declining_wall_matches_the_textbook_construction(self):
        # For a wall turned d degrees west of south the textbooks give the gnomon's
        # height above the wall, the slant of the line it stands on from the noon line,
        # and each hour line's angle from that line, counting hour angles from the
        # "difference of longitude".
        lat, d = math.radians(38.72), math.radians(45)
        dial = make_dial(38.72, -9.14, wall=225)
        height = math.asin(math.cos(lat) * math.cos(d))
        slant = math.degrees(math.atan(math.sin(d) / math.tan(lat)))
        difference = math.degrees(math.atan(math.tan(d) / math.sin(lat)))
        self.assertAlmostEqual(dial.gnomon_angle, 33.48, places=2)
        self.assertAlmostEqual(dial.gnomon_angle, math.degrees(height))
        # A wall turned toward the west has its gnomon among the afternoon hours,
        # which are to the right of the noon line.
        self.assertAlmostEqual(dial.gnomon_line, 180 - slant)
        self.assertAlmostEqual(dial.gnomon_line, 138.59, places=2)
        lines = angles(dial)
        self.assertEqual(sorted(lines), list(range(9, 20)))
        self.assertAlmostEqual(abs(lines[12]), 180)
        for hour in range(10, 20):
            hour_angle = math.radians(15 * (hour - 12) - difference)
            from_gnomon = math.degrees(math.atan(math.sin(height) * math.tan(hour_angle)))
            self.assertAlmostEqual(turn(lines[hour] - (dial.gnomon_line - from_gnomon)), 0)
        # Hours run anticlockwise round the foot of the dial, as on any wall that sees the south.
        for hour in range(9, 19):
            self.assertLess(turn(lines[hour + 1] - lines[hour]), 0)

    def test_wall_is_marked_only_for_hours_the_sun_can_light_it(self):
        # In Lisbon the sun comes round to a south-west wall at about ten by the clock
        # and stays until it sets. A north wall sees it early and late, in summer only.
        self.assertEqual(sorted(angles(make_dial(38.72, -9.14, 0, wall=225))), list(range(10, 20)))
        self.assertEqual(sorted(angles(make_dial(38.72, -9.14, 0, wall=0))), [6, 7, 8, 17, 18, 19])
        # On a south wall the sun of six o'clock is on the horizon and edge-on, or behind.
        self.assertEqual(sorted(angles(make_dial(40, -75, wall=180))), list(range(7, 18)))

    def test_southern_wall_dial_mirrors_northern(self):
        north, south = make_dial(35, 0, wall=200), make_dial(-35, 0, wall=340)
        self.assertAlmostEqual(south.gnomon_angle, north.gnomon_angle)
        self.assertAlmostEqual(south.gnomon_line, -north.gnomon_line)
        self.assertEqual(sorted(angles(south)), sorted(angles(north)))
        for hour, angle in angles(north).items():
            self.assertAlmostEqual(turn(angles(south)[hour] + angle), 0)

    def test_rejects_walls_that_leave_the_gnomon_too_flat_or_too_steep(self):
        # In Lisbon a wall must face within 70 degrees of due north or south.
        for wall in (110, 250, 290, 70):
            self.assertGreaterEqual(make_dial(38.72, -9.14, wall=wall).gnomon_angle, 15)
        for wall in (270, 255, 90, 285):
            with self.assertRaisesRegex(ValueError, "within 70 degrees of due north or south"):
                make_dial(38.72, -9.14, wall=wall)
        with self.assertRaisesRegex(ValueError, "no wall this near the pole"):
            make_dial(80, 0, wall=180)
        with self.assertRaisesRegex(ValueError, "at least 5 degrees away from due north and south"):
            make_dial(2, 100, wall=180)
        with self.assertRaises(ValueError):
            make_dial(95, 0, wall=180)
        # A wall dial is not held to the latitudes of a flat one.
        self.assertAlmostEqual(make_dial(2, 100, wall=150).gnomon_angle, 59.9, places=1)
        # Bearings wrap round the compass.
        self.assertEqual(make_dial(38.72, -9.14, wall=585).wall, 225)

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
        self.wall = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1, wall=225)

    def test_gnomon_template_has_the_latitude_angle_and_fits(self):
        for latitude in (15, 38.72, -52, 85):
            base, height = gnomon_size(make_dial(latitude, 0))
            self.assertAlmostEqual(math.degrees(math.atan2(height, base)), abs(latitude))
            self.assertLessEqual(base, 55)
            self.assertLessEqual(height, 64 + 1e-9)

    def test_wall_gnomon_is_long_enough_for_its_shadow_to_reach_the_numerals(self):
        walls = [(38.72, 225), (38.72, 250), (2, 150), (-33.87, 20), (5, 5), (52, 180), (30, 180)]
        walls += [(38.72, 0), (69.65, 180), (-33.87, 337.5)]
        reached = 0
        for latitude, wall in walls:
            dial = make_dial(latitude, 0, utc_offset=0, summer_hours=1, wall=wall)
            base, height = gnomon_size(dial)
            self.assertAlmostEqual(math.degrees(math.atan2(height, base)), dial.gnomon_angle)
            # It is never shorter than the one a flat dial has beside its steps.
            self.assertGreaterEqual(base + 1e-9, min(55, 64 / math.tan(math.radians(dial.gnomon_angle))))
            # It stands inside the numerals, on the line drawn for it.
            thick = next(s for s in face_shapes(dial) if isinstance(s, Line) and s.width == 1.2)
            self.assertAlmostEqual(math.dist((thick.x1, thick.y1), (thick.x2, thick.y2)), base)
            room = line_reach(dial, dial.gnomon_line)
            self.assertLessEqual(base, room - 3 + 1e-9)
            # It is cut from a sheet of its own, and fits it.
            for s in gnomon_sheet_shapes(dial):
                if isinstance(s, Line):
                    for x, y in ((s.x1, s.y1), (s.x2, s.y2)):
                        self.assertTrue(10 <= x <= 200 and 28 <= y <= 281, (latitude, wall, s))
            # Where neither the face nor the sheet holds it back, the shortest shadow of
            # the year reaches the numerals along every line, and no longer one is cut.
            shortest = [
                (line_reach(dial, mark.angle), base * shortest_shadow(dial, dial.hour_angle(mark.time)))
                for mark in dial.marks
                if shortest_shadow(dial, dial.hour_angle(mark.time))
            ]
            if base < room - 3 - 1e-6 and base > 55:
                reached += 1
                self.assertTrue(all(tip >= reach - 1e-6 for reach, tip in shortest), (latitude, wall))
                self.assertTrue(any(abs(tip - reach) < 1e-6 for reach, tip in shortest), (latitude, wall))
        self.assertGreaterEqual(reached, 4)
        # On the wall in Lisbon that makes it more than twice as long as a flat dial's.
        base, height = gnomon_size(self.wall)
        self.assertAlmostEqual(base, 127.7, delta=0.05)
        self.assertAlmostEqual(height, 84.5, delta=0.05)
        for hour in (12, 13, 14, 15, 16, 17):
            when = datetime(2026, 12, 21, hour, 0, tzinfo=timezone.utc)
            moment = look(self.wall, when)
            self.assertGreaterEqual(math.hypot(*moment.tip), line_reach(self.wall, moment.angle))
        # A flat dial's is as it was: it shares the sheet of steps.
        self.assertEqual(gnomon_size(self.dial), (55, 55 * math.tan(math.radians(38.72))))
        label = [s.text for s in gnomon_sheet_shapes(self.wall) if isinstance(s, Text) and "Gnomon:" in s.text]
        self.assertEqual(label, ["Gnomon: 33.5° at the dot"])
        self.assertEqual([s for s in parts_shapes(self.wall) if isinstance(s, Text) and "Gnomon:" in s.text], [])

    def test_wall_dial_has_a_sheet_of_steps_and_a_sheet_for_its_gnomon(self):
        dial_sheet, steps, gnomon = sheet_pages(self.wall, "Lisbon")
        self.assertEqual(len(sheet_pages(self.dial, "Lisbon")), 2)
        words = " ".join(s.text for s in dial_sheet if isinstance(s, Text))
        self.assertIn("The gnomon is on the last two sheets. It stands square on the thick line", words)
        words = " ".join(s.text for s in steps if isinstance(s, Text))
        self.assertIn("Cut out the gnomon, which has the next sheet to itself, and the prop.", words)
        self.assertIn("A gnomon this size wants thin card, not paper, but nothing thicker", words)
        # The steps have the prop, larger for a larger gnomon, and the square; not the gnomon.
        self.assertEqual(sum(isinstance(s, Line) and s.dashed for s in steps), 1)
        self.assertEqual(sum(isinstance(s, Text) and s.text.startswith("Print check") for s in steps), 1)
        for sheet in (dial_sheet, steps):
            self.assertIn("the same size on the two sheets that have one.", " ".join(
                s.text for s in sheet if isinstance(s, Text)))
        self.assertNotIn("Print check", " ".join(s.text for s in gnomon if isinstance(s, Text)))
        prop = [s for s in steps if isinstance(s, Line) and s.width == 0.4 and s.y1 == s.y2]
        self.assertAlmostEqual(max(abs(s.x2 - s.x1) for s in prop), 90)
        self.assertEqual([s.text for s in gnomon if isinstance(s, Text)][:2],
                         ["Gnomon", "For Lisbon: 38.72° N, 9.14° W, wall facing 225° (south-west)"])
        self.assertEqual(sum(isinstance(s, Line) and s.dashed for s in gnomon), 3)
        # A flat dial's steps are for paper, with the gnomon beside them.
        words = " ".join(s.text for s in sheet_pages(self.dial)[1] if isinstance(s, Text))
        self.assertIn("Plain paper will do and thin card is better", words)
        self.assertIn("Cut out the gnomon and the prop.", words)
        self.assertIn("with how to make it", " ".join(s.text for s in sheet_pages(self.dial)[0] if isinstance(s, Text)))

    def test_gnomon_is_cut_as_two_mirrored_triangles_with_a_foot_each(self):
        dials = [make_dial(latitude, 0) for latitude in (15, 38.72, -52, 85)]
        for dial in dials + [self.wall]:
            base, height = gnomon_size(dial)
            lines = [s for s in gnomon_shapes(dial, 30, 100) if isinstance(s, Line)]
            cuts = [s for s in lines if not s.dashed]
            folds = [s for s in lines if s.dashed]
            # The cuts are one outline: every corner is where two of them meet.
            ends = [(round(x, 6), round(y, 6)) for s in cuts for x, y in ((s.x1, s.y1), (s.x2, s.y2))]
            self.assertEqual({ends.count(end) for end in ends}, {2})
            # Three folds leave the dot: the edge that casts the shadow, and a foot either side.
            self.assertEqual(len(folds), 3)
            self.assertEqual({(s.x1, s.y1) for s in folds}, {(30, 100)})
            edge, *feet = sorted(folds, key=lambda s: abs(s.y2 - 100))
            self.assertAlmostEqual(edge.y2, 100)
            self.assertAlmostEqual(edge.x2 - 30, math.hypot(base, height))
            for foot in feet:
                # Each half has the triangle the shadow is cast from: its base along the
                # foot's fold, the gnomon's angle at the dot and a square corner.
                self.assertAlmostEqual(math.dist((30, 100), (foot.x2, foot.y2)), base)
                self.assertAlmostEqual(math.dist((foot.x2, foot.y2), (edge.x2, edge.y2)), height)
                rise = math.degrees(math.atan2(abs(foot.y2 - 100), foot.x2 - 30))
                self.assertAlmostEqual(rise, dial.gnomon_angle)
            self.assertAlmostEqual(feet[0].x2, feet[1].x2)
            self.assertAlmostEqual(feet[0].y2 - 100, 100 - feet[1].y2)
            # The halves are mirror images, so they meet edge to edge when folded.
            drawn = {(round(s.x1, 6), round(s.y1 - 100, 6), round(s.x2, 6), round(s.y2 - 100, 6)) for s in cuts}
            self.assertEqual(drawn, {(x1, -y1, x2, -y2) for x1, y1, x2, y2 in drawn})
            # A foot is a strip beside its fold, as long as the fold, on the side away
            # from the top of the gnomon.
            for foot in feet:
                along = ((foot.x2 - 30) / base, (foot.y2 - 100) / base)

                def beside(x, y):
                    return (x - 30) * along[1] - (y - 100) * along[0]

                strips = [
                    s for s in cuts
                    if math.isclose(abs(beside(s.x1, s.y1)), FOOT)
                    and math.isclose(beside(s.x1, s.y1), beside(s.x2, s.y2))
                ]
                self.assertEqual(len(strips), 1)
                strip = strips[0]
                self.assertAlmostEqual(math.dist((strip.x1, strip.y1), (strip.x2, strip.y2)), base)
                self.assertLess(beside(strip.x1, strip.y1) * beside(edge.x2, edge.y2), 0)

    def test_second_sheet_has_the_pieces_and_says_how_to_put_them_together(self):
        for dial, standing in ((self.dial, "upright"), (self.wall, "square to the dial")):
            shapes = parts_shapes(dial, "Lisbon")
            words = " ".join(s.text for s in shapes if isinstance(s, Text))
            self.assertIn("Gnomon", [s.text for s in shapes if isinstance(s, Text) and s.bold])
            self.assertIn("For Lisbon: 38.72° N, 9.14° W", words)
            self.assertIn("Fold the gnomon in half along its long dashed line", words)
            self.assertIn("the corner with the dot on the centre of the dial", words)
            self.assertIn(f"It holds the gnomon {standing} while the glue sets.", words)
            self.assertEqual("With the dial lying flat" in words, dial.wall is not None)
            self.assertEqual("wall facing 225° (south-west)" in words, dial.wall is not None)
            for number in range(1, 6):
                self.assertIn(f"{number}.", [s.text for s in shapes if isinstance(s, Text)])
        self.assertIn("For the dial at 38.72° N, 9.14° W", " ".join(
            s.text for s in parts_shapes(self.dial) if isinstance(s, Text)))

    def test_both_sheets_have_the_same_square_to_check_the_print(self):
        def squares(shapes):
            sides = [s for s in shapes if isinstance(s, Line) and s.width == 0.2 and not s.dashed
                     and math.isclose(math.dist((s.x1, s.y1), (s.x2, s.y2)), CHECK)]
            caption = [s.text for s in shapes if isinstance(s, Text) and s.text.startswith("Print check")]
            return sides, caption

        for dial in (self.dial, self.wall, make_dial(85, 0), make_dial(15, 0)):
            for shapes in sheet_pages(dial, "Lisbon")[:2]:
                sides, caption = squares(shapes)
                self.assertEqual(len(caption), 1)
                self.assertEqual(len(sides), 4)
                self.assertEqual(sum(s.x1 == s.x2 for s in sides), 2)
                self.assertEqual(sum(s.y1 == s.y2 for s in sides), 2)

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
        dials += [self.wall, make_dial(38.72, -9.14, 0, 1, wall=0)]
        dials += [make_dial(-33.87, 151.21, 10, 1, wall=337.5)]
        dials += [make_dial(15, 0), make_dial(49.3, 0), make_dial(2, 0, wall=150)]
        for dial in dials:
            for name in (None, "Lisbon", long_name):
                for s in sum(sheet_pages(dial, name), []):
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

    def test_text_as_the_pdf_sets_it_keeps_to_its_column(self):
        def right(s):
            return s.x + text_width(s.text, s.size, s.bold) * (0.5 if s.anchor == "middle" else 1)

        long_name = "Lisbon, on the windowsill of the room that faces the river and the bridge"
        dials = [self.dial, self.wall, make_dial(85, 0), make_dial(15, 0), make_dial(49.3, 0)]
        for dial in dials:
            for name in (None, long_name):
                dial_sheet, gnomon_sheet, *own_sheet = sheet_pages(dial, name)
                for s in sum(sheet_pages(dial, name), []):
                    if isinstance(s, Text):
                        self.assertLess(right(s), 200, (dial.latitude, s))
                # Beside the notes, the caption of the check square stops short of them.
                for s in dial_sheet:
                    if isinstance(s, Text) and s.x < NOTES_X and s.y > CY + R_OUTER + 5:
                        self.assertLess(right(s), NOTES_X - 3, s)
                # The pieces and their labels keep clear of the steps beside them.
                for s in gnomon_sheet:
                    if isinstance(s, Line) and min(s.x1, s.x2) < STEPS_X - 1:
                        self.assertLess(max(s.x1, s.x2), STEPS_X - 5, (dial.latitude, s))
                    if isinstance(s, Text) and s.x < STEPS_X and s.y > 36:
                        self.assertLess(right(s), STEPS_X - 3, (dial.latitude, s))

    def test_title_is_in_the_corner_clear_of_the_dial(self):
        long_name = "Lisbon, on the windowsill of the room that faces the river and the bridge"
        for name in ("Lisbon", long_name):
            title = next(s for s in notes_shapes(self.dial, name) if s.bold)
            self.assertEqual(title.text, name)
            self.assertLessEqual(title.size, 5)
            right, bottom = title.x + len(name) * title.size * 0.6, title.y + title.size / 2
            self.assertLess(right, CX - 3)  # the north arrow
            self.assertGreater(math.hypot(right - CX, bottom - CY), R_OUTER)

    def test_wall_notes_take_no_more_room_than_the_flat_ones(self):
        # The table of minutes under them has to end on the page.
        def lowest(dial):
            return max(s.y for s in notes_shapes(dial, None) if isinstance(s, Text))

        walls = [self.wall, make_dial(38.72, -9.14, wall=225), make_dial(-33.87, 151.21, 10, wall=20)]
        for wall in walls:
            flat = make_dial(wall.latitude, wall.longitude, wall.utc_offset, wall.summer_hours)
            self.assertEqual(lowest(wall), lowest(flat))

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


class PdfTest(unittest.TestCase):
    def setUp(self):
        self.dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)
        self.pages = sheet_pages(self.dial, "Lisbon")
        self.pdf = to_pdf(self.pages, title="Lisbon")

    def test_pdf_is_two_a4_pages_that_a_reader_can_find(self):
        self.assertTrue(self.pdf.startswith(b"%PDF-1."))
        objects = pdf_objects(self.pdf)
        catalogue = objects[int(re.search(rb"/Root (\d+) 0 R", self.pdf).group(1))]
        self.assertIn("/Type /Catalog", catalogue)
        self.assertIn("/PrintScaling /None", catalogue)
        pages = [body for body in objects.values() if "/Type /Page " in body]
        self.assertEqual(len(pages), 2)
        self.assertEqual(len(pdf_pages(self.pdf)), 2)
        for page in pages:
            width, height = map(float, re.search(r"/MediaBox \[0 0 (\S+) (\S+)\]", page).groups())
            self.assertAlmostEqual(width / 72 * 25.4, 210, places=2)
            self.assertAlmostEqual(height / 72 * 25.4, 297, places=2)
            # The text is set in fonts every viewer and printer has, so none is carried.
            for font in re.findall(r"/F\d (\d+) 0 R", page):
                self.assertRegex(objects[int(font)], r"/Subtype /Type1 /BaseFont /Helvetica(-Bold)? ")
        info = objects[int(re.search(rb"/Info (\d+) 0 R", self.pdf).group(1))]
        title = bytes.fromhex(re.search(r"/Title <(\w+)>", info).group(1)).decode("utf-16")
        self.assertEqual(title, "Lisbon")
        # Nothing depends on the day it was made: the same dial gives the same file.
        self.assertEqual(self.pdf, to_pdf(sheet_pages(self.dial, "Lisbon"), title="Lisbon"))

    def test_pdf_page_is_drawn_in_millimetres_from_its_top_left_corner(self):
        for drawing in pdf_pages(self.pdf):
            scale, zero, zero_too, flip, left, top = map(float, drawing.split(" cm\n")[0].split())
            self.assertEqual((zero, zero_too, left), (0, 0, 0))
            # A millimetre is 72 / 25.4 points, to within a hair's breadth across the sheet.
            self.assertAlmostEqual(scale * 210, 210 * 72 / 25.4, places=3)
            self.assertEqual(flip, -scale)
            self.assertAlmostEqual(top, 297 * 72 / 25.4, places=2)
        dial_sheet, gnomon_sheet = pdf_pages(self.pdf)
        # The outer circle of the dial, as four curves through its compass points.
        for point in ("192 111", "105 198", "18 111", "105 24"):
            self.assertIn(f" {point} c\n", dial_sheet)
        # The thick line the gnomon stands on, from the centre toward the arrow.
        self.assertIn("1.2 w [] 0 d\n105 111 m 105 56 l S\n", dial_sheet)
        # The dashed line that carries it on to the numerals, and a filled arrow.
        self.assertIn("0.2 w [1.2 1.2] 0 d\n105 56 m 105 47 l S\n", dial_sheet)
        self.assertIn("0 g\n105 15 m 102 22 l 108 22 l f\n", dial_sheet)
        # The check square is 50 mm each way on both sheets.
        self.assertIn("18 214 m 68 214 l S\n68 214 m 68 264 l S\n", dial_sheet)
        self.assertRegex(gnomon_sheet, r"18 (\S+) m 68 \1 l S\n68 \1 m 68 \S+ l S\n")

    def test_every_line_and_text_of_the_sheets_is_in_the_pdf(self):
        for shapes, drawing in zip(self.pages, pdf_pages(self.pdf)):
            self.assertEqual(sum(isinstance(s, Line) for s in shapes), drawing.count(" l S\n"))
            self.assertEqual(sum(isinstance(s, Text) for s in shapes), drawing.count(" Tj ET\n"))
            hollow = sum(isinstance(s, Circle) and not s.filled for s in shapes)
            self.assertEqual(hollow, drawing.count(" c\ns\n"))
            # Text is turned the right way up again on a page drawn downward.
            self.assertEqual(drawing.count(" Tf 1 0 0 -1 "), drawing.count(" Tj ET\n"))

    def test_pdf_centres_text_by_the_width_of_its_letters(self):
        self.assertAlmostEqual(text_width("12", 6), 6 * 1.112)
        self.assertAlmostEqual(text_width("summer time", 3.2), 3.2 * 5.778)
        self.assertAlmostEqual(text_width("Gnomon", 5, bold=True), 5 * 4.111)
        self.assertAlmostEqual(text_width("−14", 2.5), text_width("+14", 2.5) - 2.5 * 0.028)
        self.assertAlmostEqual(text_width("Café 38.72° N", 4), text_width("Cafe 38.72  N", 4) + 4 * 0.122)
        drawing = pdf_pages(self.pdf)[0]
        numerals = [s for s in self.pages[0] if isinstance(s, Text) and s.text == "12"]
        self.assertEqual(len(numerals), 2)
        for numeral in numerals:
            font = "F2" if numeral.bold else "F1"
            left = numeral.x - numeral.size * 0.556
            baseline = numeral.y + 0.35 * numeral.size
            found = re.search(rf"/{font} {numeral.size:g} Tf 1 0 0 -1 (\S+) (\S+) Tm \(12\) Tj", drawing)
            self.assertAlmostEqual(float(found.group(1)), left, places=3)
            self.assertAlmostEqual(float(found.group(2)), baseline, places=3)
        self.assertIn("/F2 5 Tf 1 0 0 -1 18 18.75 Tm (Lisbon) Tj ET\n", drawing)

    def test_pdf_text_keeps_its_signs_and_brackets(self):
        dial_sheet, gnomon_sheet = pdf_pages(self.pdf)
        # Every number to subtract in the table of minutes keeps its sign.
        signed = [s.text for s in self.pages[0] if isinstance(s, Text) and s.text.startswith("−")]
        self.assertGreater(len(signed), 30)
        self.assertEqual(len(re.findall(r"\(\\226\d+\) Tj", dial_sheet)), len(signed))
        self.assertIn("(\\22616) Tj", dial_sheet)
        self.assertIn("(+14) Tj", dial_sheet)
        self.assertIn("(38.72\\260 N, 9.14\\260 W) Tj", dial_sheet)
        self.assertIn("\\(UTC+1\\)", dial_sheet)
        self.assertIn("(Gnomon: 38.7\\260 at the dot) Tj", gnomon_sheet)
        drawing = pdf_pages(to_pdf([[Text(20, 20, "Café (back\\slash) — São Tomé", 4, anchor="start")]]))[0]
        self.assertIn("(Caf\\351 \\(back\\\\slash\\) \\227 S\\343o Tom\\351) Tj", drawing)
        # After the two lines that head the file, it is plain ASCII.
        self.assertTrue(self.pdf.split(b"\n", 2)[2].isascii())

    def test_pdf_refuses_letters_its_fonts_lack(self):
        with self.assertRaises(ValueError) as caught:
            to_pdf([[Text(20, 20, "Łódź", 4)]])
        self.assertIn("'Ł' or 'ź'", str(caught.exception))
        self.assertIn(".svg", str(caught.exception))

    def test_picture_of_a_moment_is_one_page_as_tall_as_it_needs(self):
        moment = look(self.dial, datetime(2026, 6, 21, 16, 0, tzinfo=timezone.utc))
        shapes, height = picture(self.dial, moment, "Lisbon")
        pdf = to_pdf([shapes], height, "Lisbon")
        (drawing,) = pdf_pages(pdf)
        box = re.search(rb"/MediaBox \[0 0 (\S+) (\S+)\]", pdf)
        self.assertAlmostEqual(float(box.group(2)) / 72 * 25.4, height, places=2)
        self.assertAlmostEqual(float(drawing.split(" cm\n")[0].split()[5]), float(box.group(2)), places=2)
        # The shadow is grey and lies under the face, which is drawn after it.
        self.assertLess(drawing.index("0.769 g\n"), drawing.index(" c\ns\n"))
        self.assertRegex(drawing, r"0\.769 g\n\S+ \S+ m (\S+ \S+ l )+f\n")


class PosterTest(unittest.TestCase):
    def setUp(self):
        self.wall = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1, wall=225)
        self.flat = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)

    def enlarged(self, dial, sheets):
        poster = plan(dial, sheets)
        return with_gnomon(dial, poster), poster

    def test_plan_is_the_biggest_dial_on_as_few_sheets_as_make_it(self):
        grids = {sheets: plan(self.wall, sheets) for sheets in range(2, 31)}
        for sheets, (columns, rows) in {2: (2, 1), 4: (2, 2), 6: (3, 2), 12: (4, 3), 20: (5, 4)}.items():
            self.assertEqual((grids[sheets].columns, grids[sheets].rows), (columns, rows))
        # Sheets that would add nothing worth their trimming and gluing are left out.
        for sheets, enough in {3: 2, 5: 4, 7: 6, 9: 6, 10: 6, 13: 12}.items():
            self.assertEqual(grids[sheets], grids[enough])
        left, top, right, bottom = face_bounds(self.wall)
        for sheets, poster in grids.items():
            self.assertLessEqual(poster.sheets, sheets)
            self.assertGreaterEqual(poster.scale, grids[max(2, sheets - 1)].scale)
            self.assertLessEqual((right - left) * poster.scale, poster.size[0] + 1e-9)
            self.assertLessEqual((bottom - top) * poster.scale, poster.size[1] + 1e-9)
        # Six sheets make the dial three times as wide as one does, and its numbers as tall.
        six = grids[6]
        self.assertAlmostEqual(six.scale, 2.955, places=3)
        self.assertAlmostEqual(face_width(six), 514, delta=0.5)
        self.assertAlmostEqual(numeral_height(self.wall, six), 12.7, delta=0.05)
        self.assertEqual((plan(self.flat, 6).columns, plan(self.flat, 6).rows), (3, 2))

    def test_sheets_show_the_whole_face_and_the_edge_of_their_neighbours_again(self):
        for dial, sheets in [(self.wall, 6), (self.wall, 2), (self.flat, 4), (self.wall, 12)]:
            poster = plan(dial, sheets)
            windows = {
                (column, row): tile_window(dial, poster, column, row)
                for column in range(poster.columns)
                for row in range(poster.rows)
            }
            for (column, row), window in windows.items():
                # A window keeps inside the margins of its sheet and enlarges alike.
                self.assertEqual((window.left, window.top), (TILE_MARGIN, TILE_MARGIN))
                self.assertEqual((window.right, window.bottom), (210 - TILE_MARGIN, 297 - TILE_MARGIN))
                self.assertEqual(window.scale, poster.scale)
                self.assertEqual(list(window.shapes), face_shapes(dial))
                # Lay the sheets a step apart and each shows the face in the same place:
                # the picture runs on from sheet to sheet.
                x, y = window.on_page(CX, CY)
                first_x, first_y = windows[0, 0].on_page(CX, CY)
                self.assertAlmostEqual(x + column * STEP[0], first_x)
                self.assertAlmostEqual(y + row * STEP[1], first_y)
            # A step is less than a window is wide, by the strip two sheets both show.
            self.assertEqual(210 - 2 * TILE_MARGIN - STEP[0], OVERLAP)
            self.assertEqual(297 - 2 * TILE_MARGIN - STEP[1], OVERLAP)
            # Every corner of the face is in some window, and the face is in the middle.
            left, top, right, bottom = face_bounds(dial)
            for x, y in [(left, top), (right, top), (left, bottom), (right, bottom), (CX, CY)]:
                shown = 0
                for window in windows.values():
                    on_x, on_y = window.on_page(x, y)
                    shown += (
                        window.left - 1e-9 <= on_x <= window.right + 1e-9
                        and window.top - 1e-9 <= on_y <= window.bottom + 1e-9
                    )
                self.assertGreaterEqual(shown, 1, (sheets, x, y))
            before = windows[0, 0].on_page(left, top)
            after = windows[poster.columns - 1, poster.rows - 1].on_page(right, bottom)
            self.assertAlmostEqual(before[0] - TILE_MARGIN, 210 - TILE_MARGIN - after[0])
            self.assertAlmostEqual(before[1] - TILE_MARGIN, 297 - TILE_MARGIN - after[1])

    def test_sheets_are_marked_for_cutting_and_joining(self):
        dial, poster = self.enlarged(self.wall, 6)
        long_name = "Lisbon, on the windowsill of the room that faces the river and the bridge"
        for row in range(2):
            for column in range(3):
                shapes = tile_shapes(dial, long_name, poster, column, row)
                self.assertIsInstance(shapes[0], Window)
                lines = [s for s in shapes if isinstance(s, Line)]
                texts = [s for s in shapes if isinstance(s, Text)]
                self.assertEqual(texts[0].text, f"{long_name}: sheet {'AB'[row]}{column + 1}")
                # A line to cut along on the side that lies over another sheet.
                down = [s for s in lines if s.x1 == s.x2 == TILE_MARGIN]
                across = [s for s in lines if s.y1 == s.y2 == TILE_MARGIN]
                self.assertEqual(len(down), column > 0)
                self.assertEqual(len(across), row > 0)
                self.assertEqual(sum(s.text == "cut" for s in texts), (column > 0) + (row > 0))
                for s in down:
                    self.assertEqual((s.y1, s.y2), (10, 287))
                for s in across:
                    self.assertEqual((s.x1, s.x2), (10, 200))
                # Two short marks in the margins where the cut edge of the next sheet comes,
                # so far inside the window that the strip both show is covered.
                marks = [s for s in lines if s.x1 == s.x2 == 210 - TILE_MARGIN - OVERLAP]
                self.assertEqual(len(marks), 2 * (column < 2))
                for s in marks:
                    self.assertTrue(s.y2 <= TILE_MARGIN or s.y1 >= 297 - TILE_MARGIN)
                marks = [s for s in lines if s.y1 == s.y2 == 297 - TILE_MARGIN - OVERLAP]
                self.assertEqual(len(marks), 2 * (row < 1))
                for s in marks:
                    self.assertTrue(s.x2 <= TILE_MARGIN or s.x1 >= 210 - TILE_MARGIN)
                # What is in the margins keeps clear of the edge of the sheet and of itself.
                for s in lines:
                    for x, y in ((s.x1, s.y1), (s.x2, s.y2)):
                        self.assertTrue(10 <= x <= 200 and 10 <= y <= 287, s)
                in_top_margin = sorted(
                    (s.x - (text_width(s.text, s.size) / 2 if s.anchor == "middle" else 0),
                     s.x + text_width(s.text, s.size) * (0.5 if s.anchor == "middle" else 1))
                    for s in texts if s.y < TILE_MARGIN
                )
                for (_, right), (left, _) in zip(in_top_margin, in_top_margin[1:]):
                    self.assertLess(right + 3, left)
                for s in texts:
                    self.assertTrue(10 <= s.y - s.size / 2 and s.y + s.size / 2 <= 287, s)
                    outside = s.y < TILE_MARGIN or s.x < TILE_MARGIN
                    self.assertTrue(outside, s)

    def test_gnomon_is_enlarged_with_the_dial_as_far_as_one_sheet_holds_it(self):
        # Whether it is as much enlarged as the face, and whether it fills its sheet.
        cases = [(self.flat, 6, True, False), (self.flat, 12, False, True)]
        cases += [(make_dial(49.3, 0), 4, True, False), (make_dial(49.3, 0), 6, False, True)]
        cases += [(make_dial(15, 0), 12, True, False), (make_dial(85, 0), 30, False, True)]
        cases += [(self.wall, 2, False, False), (self.wall, 6, False, False), (self.wall, 12, False, True)]
        cases += [(make_dial(-33.87, 151.21, 10, wall=337.5), 20, False, True)]
        cases += [(make_dial(5, 0, wall=5), 4, True, False)]
        for usual, sheets, whole, fills in cases:
            dial, poster = self.enlarged(usual, sheets)
            self.assertEqual(dial.gnomon_part == 1, whole, (usual.latitude, sheets))
            self.assertLessEqual(dial.gnomon_part, 1)
            self.assertEqual(replace(dial, gnomon_part=1.0), usual)
            shapes = gnomon_sheet_shapes(dial, "Lisbon", poster.scale)
            lines = [s for s in shapes if isinstance(s, Line)]
            for s in lines:
                for x, y in ((s.x1, s.y1), (s.x2, s.y2)):
                    self.assertTrue(10 <= x <= 200 and 26 <= y <= 280, (usual.latitude, sheets, s))
            label = next(s for s in shapes if isinstance(s, Text) and s.text.startswith("Gnomon:"))
            self.assertLessEqual(label.y + label.size / 2, 287)
            # As big as the sheet lets it be, it reaches both sides or top and bottom.
            xs = [x for s in lines for x in (s.x1, s.x2)]
            ys = [y for s in lines for y in (s.y1, s.y2)]
            filled = math.isclose(max(xs) - min(xs), 186, abs_tol=0.01) or math.isclose(
                max(ys) - min(ys), 249, abs_tol=0.01
            )
            self.assertEqual(filled, fills, (usual.latitude, sheets))
            # It is the same shape as on one sheet: three folds from the dot, at its angle.
            folds = sorted((s for s in lines if s.dashed), key=lambda s: math.dist((s.x1, s.y1), (s.x2, s.y2)))
            self.assertEqual(len(folds), 3)
            dot = (folds[0].x1, folds[0].y1)
            base, height = gnomon_size(dial)
            for fold, length in zip(folds, (base, base, math.hypot(base, height))):
                self.assertEqual((fold.x1, fold.y1), dot)
                self.assertAlmostEqual(math.dist(dot, (fold.x2, fold.y2)), length * poster.scale)
            edge = folds[2]
            for foot in folds[:2]:
                turn = math.atan2(foot.y2 - dot[1], foot.x2 - dot[0]) - math.atan2(edge.y2 - dot[1], edge.x2 - dot[0])
                self.assertAlmostEqual(abs((math.degrees(turn) + 180) % 360 - 180), dial.gnomon_angle)
            # And it is as long as the thick line it stands on, on the enlarged face.
            thick = next(s for s in face_shapes(dial) if isinstance(s, Line) and s.width == 1.2)
            self.assertAlmostEqual(math.dist((thick.x1, thick.y1), (thick.x2, thick.y2)), base)
        # A wall dial's gnomon stands out from the wall, so it is not made as long as a
        # sheet could hold. It is never shorter than the dial has on one sheet, nor than
        # the one a flat dial would have, enlarged: on six sheets 16 cm, standing 11 cm out.
        lengths = {}
        for sheets in (2, 4, 6, 12, 20):
            dial, poster = self.enlarged(self.wall, sheets)
            lengths[sheets] = gnomon_size(dial)[0] * poster.scale
        self.assertAlmostEqual(lengths[2], gnomon_size(self.wall)[0])
        self.assertAlmostEqual(lengths[4], gnomon_size(self.wall)[0])
        self.assertAlmostEqual(lengths[6], 55 * plan(self.wall, 6).scale)
        self.assertAlmostEqual(lengths[6], 162.5, delta=0.05)
        self.assertLess(max(lengths.values()), 175)
        dial, poster = self.enlarged(self.wall, 6)
        self.assertAlmostEqual(gnomon_size(dial)[1] * poster.scale, 107.5, delta=0.05)

    def test_smaller_gnomon_changes_nothing_but_the_length_of_the_shadow(self):
        dial, poster = self.enlarged(self.wall, 12)
        self.assertLess(dial.gnomon_part, 0.5)
        # The face keeps its centre, its frame and the numerals round it.
        self.assertEqual(face_centre(dial), face_centre(self.wall))
        usual = [s for s in face_shapes(self.wall) if isinstance(s, Text)]
        here = [s for s in face_shapes(dial) if isinstance(s, Text)]
        self.assertEqual([s for s in here if s not in line_numerals(dial)], usual)
        self.assertEqual([s for s in here if s not in usual], line_numerals(dial))
        for hour in (11, 13, 15, 17):
            when = datetime(2026, 12, 21, hour, 0, tzinfo=timezone.utc)
            usual, small = look(self.wall, when), look(dial, when)
            self.assertAlmostEqual(small.angle, usual.angle)
            self.assertAlmostEqual(math.hypot(*small.tip), math.hypot(*usual.tip) * dial.gnomon_part)
            self.assertEqual(describe(dial, small), describe(self.wall, usual))

    def test_hours_are_numbered_again_where_the_shortest_shadow_ends(self):
        # Not under a gnomon as long as the face has room for, nor on a flat dial.
        self.assertEqual(line_numerals(self.wall), [])
        self.assertEqual(line_numerals(self.enlarged(self.flat, 12)[0]), [])
        dial, poster = self.enlarged(self.wall, 6)
        numerals = line_numerals(dial)
        self.assertEqual([s.text for s in numerals], ["12", "13", "14", "15", "16", "17", "18"])
        centre = face_centre(dial)
        marks = {int(mark.time): mark for mark in dial.hour_marks}
        room = 0.66 * 6 + 0.8
        for numeral in numerals:
            # Winter time, as the inner band of the frame shows it, in the same lettering.
            self.assertEqual((numeral.size, numeral.bold, numeral.anchor), (6, False, "middle"))
            mark = marks[int(numeral.text)]
            along = math.degrees(math.atan2(numeral.x - centre[0], centre[1] - numeral.y))
            self.assertAlmostEqual(turn(along - mark.angle), 0)
            out = math.dist(centre, (numeral.x, numeral.y))
            # Far enough short of the frame to be worth having, and clear of the gnomon.
            self.assertLessEqual(out + room + 15, line_reach(dial, mark.angle))
            self.assertGreater(out - room, gnomon_size(dial)[0])
            # No shadow of the year ends short of it on its line.
            shortest = gnomon_size(dial)[0] * shortest_shadow(dial, dial.hour_angle(mark.time))
            self.assertAlmostEqual(out - room - shortest, 1)
        # In midwinter the shadow ends within a centimetre or two of its number, on six sheets.
        for hour in (13, 14, 15, 16, 17):
            moment = look(dial, datetime(2026, 12, 21, hour, 0, tzinfo=timezone.utc))
            numeral = next(s for s in numerals if s.text == str(hour))
            gap = math.dist(centre, (numeral.x, numeral.y)) - room - math.hypot(*moment.tip)
            self.assertTrue(0 < gap * poster.scale < 10, (hour, gap * poster.scale))
            # Without them it was a long way to the numbers of the frame.
            self.assertGreater((line_reach(dial, moment.angle) - math.hypot(*moment.tip)) * poster.scale, 100)
        # They keep apart from one another.
        for a, b in zip(numerals, numerals[1:]):
            self.assertGreater(math.dist((a.x, a.y), (b.x, b.y)), 1.6 * 6)
        # No line of the dial runs through one: each is left out where it would.
        lines = [s for s in face_shapes(dial) if isinstance(s, Line)]
        for numeral in numerals:
            for s in lines:
                length = math.dist((s.x1, s.y1), (s.x2, s.y2))
                part = ((numeral.x - s.x1) * (s.x2 - s.x1) + (numeral.y - s.y1) * (s.y2 - s.y1)) / length**2
                part = max(0, min(1, part))
                nearest = (s.x1 + part * (s.x2 - s.x1), s.y1 + part * (s.y2 - s.y1))
                self.assertGreaterEqual(math.dist(nearest, (numeral.x, numeral.y)), room - 1e-6, (numeral, s))
            # Its own line goes on beyond it, in two pieces, to the frame.
            mark = marks[int(numeral.text)]
            pieces = [
                s for s in lines
                if s.width == 0.45
                and abs(turn(math.degrees(math.atan2(s.x2 - s.x1, s.y1 - s.y2)) - mark.angle)) < 1e-6
            ]
            self.assertEqual(len(pieces), 2)
            self.assertAlmostEqual(
                max(math.dist(centre, (s.x2, s.y2)) for s in pieces), line_reach(dial, mark.angle)
            )
        # Nothing else about the lines changes: unbroken, they are those of the dial on one sheet.
        whole = [s for s in face_shapes(self.wall) if isinstance(s, Line) and s.width in (0.45, 0.25, 0.15)]
        broken = [s for s in lines if s.width in (0.45, 0.25, 0.15)]
        self.assertGreater(len(broken), len(whole) + len(numerals))
        for s in broken:
            self.assertTrue(
                any(
                    math.isclose(math.dist((w.x1, w.y1), (s.x1, s.y1)) + math.dist((s.x1, s.y1), (s.x2, s.y2))
                                 + math.dist((s.x2, s.y2), (w.x2, w.y2)),
                                 math.dist((w.x1, w.y1), (w.x2, w.y2)), abs_tol=1e-6)
                    and w.width == s.width
                    for w in whole
                ),
                s,
            )

    def test_first_sheet_says_how_to_join_the_others_and_keeps_the_notes(self):
        dial, poster = self.enlarged(self.wall, 6)
        shapes = key_shapes(dial, "Lisbon", poster)
        words = " ".join(s.text for s in shapes if isinstance(s, Text))
        for note in (
            "The dial is on the next 6 sheets, 3 across and 2 down, named as in the plan.",
            "Joined, they make a dial 51 cm wide.",
            "On each sheet with a line down its left side, cut off the left margin along the line.",
            "Glue each row together from the left",
            "On each row but the top one, cut off the top margin along the line across it.",
            "Glue each row over the one above",
            "Make the gnomon from the last two sheets and glue it on.",
            "The gnomon is on the last two sheets. It stands square on the thick line",
            "Hang the dial flat on the wall with its arrow at the top",
            "Minutes to add to the reading, by month and day:",
            "Print check: this square should be as wide as it is tall (50 mm at full size).",
        ):
            self.assertIn(note, words)
        self.assertNotIn("both sheets", words)
        for month in MONTHS:
            self.assertIn(month, [s.text for s in shapes if isinstance(s, Text)])
        # The notes and the table are where they are under a dial on one sheet.
        usual = {(s.x, s.y, s.text) for s in notes_shapes(self.wall, "Lisbon") if isinstance(s, Text)}
        here = {(s.x, s.y, s.text) for s in shapes if isinstance(s, Text)}
        self.assertEqual(usual - here, set())
        self.assertIn(
            "So the hours are numbered again along their lines, where the shortest shadow of the "
            "year ends. Those numbers show the same time as the inner numbers of the frame.",
            words,
        )
        solar, layout = self.enlarged(make_dial(38.72, -9.14, wall=225), 6)
        self.assertIn(
            "the same time as the numbers of the frame.",
            " ".join(s.text for s in key_shapes(solar, None, layout) if isinstance(s, Text)),
        )
        whole, layout = self.enlarged(self.flat, 4)
        self.assertNotIn(
            "numbered again", " ".join(s.text for s in key_shapes(whole, None, layout) if isinstance(s, Text))
        )
        # The plan shows the joined dial in small, ruled into its sheets and named.
        (small,) = [s for s in shapes if isinstance(s, Window)]
        self.assertAlmostEqual((small.right - small.left) / (small.bottom - small.top), poster.size[0] / poster.size[1])
        self.assertAlmostEqual(small.scale / poster.scale, (small.right - small.left) / poster.size[0])
        self.assertEqual(small.corner, tile_window(dial, poster, 0, 0).corner)
        self.assertLessEqual(small.right, 192)
        names = [s for s in shapes if isinstance(s, Text) and s.bold and len(s.text) == 2]
        self.assertEqual([s.text for s in names], ["A1", "A2", "A3", "B1", "B2", "B3"])
        for name in names:
            self.assertTrue(small.left < name.x < small.right and small.top < name.y < small.bottom)
        ruled = [s for s in shapes if isinstance(s, Line) and small.left <= s.x1 <= small.right
                 and small.top <= s.y1 <= small.bottom]
        self.assertEqual(len(ruled), 4 + 3)
        # Nothing reaches down to the notes, however many sheets there are.
        for sheets in (2, 6, 20, 30):
            for usual in (self.wall, self.flat):
                dial, poster = self.enlarged(usual, sheets)
                shapes = key_shapes(dial, None, poster)
                joining = [s for s in shapes if isinstance(s, Text) and 30 < s.y < 200 and s.x < 100]
                self.assertLess(max(s.y for s in joining), 200)
                self.assertLess(max(s.x + text_width(s.text, s.size) for s in joining), 108)
                (small,) = [s for s in shapes if isinstance(s, Window)]
                self.assertLess(small.bottom, 200)
        # Sheets in a single row are not told to join rows.
        dial, poster = self.enlarged(self.wall, 2)
        words = " ".join(s.text for s in key_shapes(dial, None, poster) if isinstance(s, Text))
        self.assertIn("Glue the sheets together from the left", words)
        self.assertNotRegex(words, r"\brows?\b")
        self.assertIn("2 across and 1 down", words)

    def test_pages_are_the_notes_the_sheets_row_by_row_and_the_gnomon(self):
        dial, poster = self.enlarged(self.wall, 6)
        pages = poster_pages(dial, "Lisbon", poster)
        self.assertEqual(len(pages), 9)
        labels = [next(s.text for s in page if isinstance(s, Text)) for page in pages]
        self.assertEqual(labels[1:7], [f"Lisbon: sheet {name}" for name in ("A1", "A2", "A3", "B1", "B2", "B3")])
        self.assertEqual((labels[0], labels[7], labels[8]), ("Lisbon", "Gnomon", "Gnomon"))
        steps = " ".join(s.text for s in pages[7] if isinstance(s, Text))
        self.assertIn("Cut out the gnomon, which has the next sheet to itself, and the prop.", steps)
        self.assertIn("A gnomon this size wants thin card, not paper, but nothing thicker", steps)
        self.assertNotIn("Print check", steps)
        # The gnomon is not on the sheet of steps too; its prop is, larger than for a small one.
        self.assertEqual(sum(isinstance(s, Line) and s.dashed for s in pages[7]), 1)
        self.assertEqual(sum(isinstance(s, Line) and s.dashed for s in pages[8]), 3)
        prop = [s for s in pages[7] if isinstance(s, Line) and s.width == 0.4 and s.y1 == s.y2 and s.x1 != s.x2]
        self.assertAlmostEqual(max(abs(s.x2 - s.x1) for s in prop), 90)
        # Everything but the windows keeps inside the margins of every sheet.
        long_name = "Lisbon, on the windowsill of the room that faces the river and the bridge"
        for usual, sheets in [(self.wall, 6), (self.flat, 12), (make_dial(85, 0), 30), (make_dial(15, 0), 2)]:
            dial, poster = self.enlarged(usual, sheets)
            for page in poster_pages(dial, long_name, poster):
                for s in page:
                    if isinstance(s, Line):
                        for x, y in ((s.x1, s.y1), (s.x2, s.y2)):
                            self.assertTrue(10 <= x <= 200 and 10 <= y <= 290, (usual.latitude, s))
                    elif isinstance(s, Text):
                        left = s.x - (text_width(s.text, s.size, s.bold) / 2 if s.anchor == "middle" else 0)
                        right = left + text_width(s.text, s.size, s.bold)
                        self.assertTrue(10 <= left and right <= 200, (usual.latitude, s))
                        self.assertTrue(10 <= s.y - s.size / 2 and s.y + s.size / 2 <= 290, (usual.latitude, s))
                    elif isinstance(s, Window):
                        self.assertTrue(15 <= s.left < s.right <= 195 and 15 <= s.top < s.bottom <= 282)

    def test_pdf_shows_each_sheet_through_its_window_and_enlarged(self):
        dial, poster = self.enlarged(self.wall, 6)
        pages = poster_pages(dial, "Lisbon", poster)
        drawings = pdf_pages(to_pdf(pages, title="Lisbon"))
        self.assertEqual(len(drawings), 9)
        usual = pdf_pages(to_pdf([face_shapes(dial)]))[0].split("1 J 1 j\n")[1]
        for page, drawing in zip(pages[1:7], drawings[1:7]):
            window = page[0]
            corner = " ".join(f"{v:.3f}".rstrip("0").rstrip(".") for v in window.on_page(0, 0))
            scale = f"{poster.scale:.6f}"
            opening = f"1 J 1 j\nq\n15 15 180 267 re W n\n{scale} 0 0 {scale} {corner} cm\n"
            self.assertIn(opening, drawing)
            # Inside the window the face is drawn just as on one sheet; the marks come after.
            inside, after = drawing.split(opening)[1].split("Q\n")
            self.assertEqual(inside, usual)
            self.assertIn("(Lisbon: sheet ", after)
            self.assertEqual(drawing.count("q\n"), drawing.count("Q\n"))
        # The plan on the first sheet is a window too, and makes the face smaller.
        small = f"{poster.scale * 26 / STEP[0]:.6f}"
        self.assertLess(float(small), 0.5)
        self.assertRegex(drawings[0], rf"q\n112 43 \S+ \S+ re W n\n{small} 0 0 {small} \S+ \S+ cm\n")
        for drawing in drawings[7:]:
            self.assertNotIn("q\n", drawing)

    def test_report_says_how_big_the_dial_is(self):
        dial, poster = self.enlarged(self.wall, 6)
        self.assertEqual(
            describe_poster(dial, poster, 6),
            [
                "On 6 sheets (3 across, 2 down): a dial 51 cm wide with numbers 13 mm tall.",
                "The gnomon is 43% of full length; hours are numbered along the lines too.",
            ],
        )
        self.assertEqual(
            describe_poster(dial, poster, 9)[1],
            "9 sheets would be no bigger. The gnomon is 43% of full length.",
        )
        whole, layout = self.enlarged(self.flat, 4)
        self.assertEqual(len(describe_poster(whole, layout, 4)), 1)
        flat, layout = self.enlarged(self.flat, 12)
        self.assertEqual(describe_poster(flat, layout, 12)[1], "The gnomon is 76% of full length.")
        dial, poster = self.enlarged(self.wall, 12)
        self.assertEqual(
            describe_poster(dial, poster, 12),
            [
                "On 12 sheets (4 across, 3 down): a dial 69 cm wide with numbers 17 mm tall.",
                "The gnomon is 34% of full length; hours are numbered along the lines too.",
            ],
        )
        # Whatever there is to say, it takes two lines of a terminal at most.
        for sentence in describe_poster(dial, plan(self.wall, 30), 30) + describe_poster(dial, poster, 14):
            self.assertLessEqual(len(sentence), 80)
        long_name = "Lisbon, on the windowsill of the room that faces the river and the bridge"
        dials = [self.wall, self.flat, make_dial(69.65, 18.96, utc_offset=1, summer_hours=1)]
        dials += [make_dial(-33.87, 151.21, utc_offset=10, wall=337.5), make_dial(-33.87, 151.21, 10)]
        dials += [make_dial(69.65, 18.96, utc_offset=1, summer_hours=1, wall=180)]
        for usual in dials:
            dial, poster = self.enlarged(usual, 12)
            for columns, lines in [(80, 24), (50, 40), (200, 60), (120, 24)]:
                for name in (None, long_name):
                    out = report(dial, name, Path("dial.pdf"), columns, lines, poster, 14)
                    self.assertLessEqual(len(out), lines - 1, (usual.latitude, columns, name))
                    self.assertLessEqual(max(map(len, out)), columns)
                    text = " ".join(" ".join(out).split())
                    self.assertIn("14 sheets would be no bigger.", text)
                    self.assertIn(
                        "Wrote dial.pdf (15 A4 pages: notes, the dial in 12 pieces, and the gnomon).",
                        text,
                    )


class WallFaceTest(unittest.TestCase):
    """The face of a wall dial: a frame that the hour lines fan out across."""

    def setUp(self):
        self.wall = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1, wall=225)

    def numerals(self, dial):
        """Numerals on the face as {(text, bold): (x, y)}."""
        return {
            (s.text, s.bold): (s.x, s.y)
            for s in face_shapes(dial)
            if isinstance(s, Text) and s.text.isdigit()
        }

    def hour_lines(self, dial):
        """The hour lines of a wall dial's face, in the order of its hour marks."""
        return [s for s in face_shapes(dial) if isinstance(s, Line) and s.width == 0.45]

    def bearing_from(self, centre, x, y):
        return math.degrees(math.atan2(x - centre[0], centre[1] - y))

    def test_sheet_names_the_wall_and_says_how_to_hang_the_dial(self):
        dial = make_dial(38.72, -9.14, 0, 1, wall=221.3)
        texts = [s for s in sheet_shapes(dial) if isinstance(s, Text)]
        words = " ".join(s.text for s in texts)
        self.assertIn("Wall sundial", words)
        self.assertIn("Hang the dial flat on the wall with its arrow at the top", words)
        self.assertIn("the sides of its frame along a plumb line.", words)
        self.assertIn("It stands square on the thick line, its dot on the centre.", words)
        self.assertNotIn("level", words)
        self.assertNotIn("true north", words)
        # The wall and the place stand under the title, above the frame of the dial.
        lines = ("Wall facing 221.3° (south-west)", "38.72° N, 9.14° W")
        under = [s for s in texts if s.text in lines]
        self.assertEqual(len(under), 2)
        for line in under:
            self.assertLess(line.y + line.size / 2, FRAME[1] - 2)
        flat = sheet_shapes(make_dial(38.72, -9.14, 0, 1))
        self.assertEqual(sum("wall" in s.text for s in flat if isinstance(s, Text)), 0)

    def test_face_is_a_frame_with_an_arrow_for_up(self):
        left, top, right, bottom = FRAME
        self.assertEqual((left, right), (CX - R_OUTER, CX + R_OUTER))
        shapes = face_shapes(self.wall)
        words = [s.text for s in shapes if isinstance(s, Text) and not s.text.isdigit()]
        self.assertEqual(words, ["winter time", "summer time", "up"])
        arrow = next(s for s in shapes if isinstance(s, Polygon))
        self.assertEqual(min(arrow.points, key=lambda point: point[1]), (CX, top - ARROW))
        self.assertLess(max(y for _, y in arrow.points), top)
        # The frame is the heaviest outline, with upright sides to hang the dial by, and
        # a band inside it for each ring of numerals.
        outline = [s for s in shapes if isinstance(s, Line) and s.width == 0.5]
        self.assertEqual(len(outline), 4)
        uprights = sorted(s.x1 for s in outline if s.x1 == s.x2)
        self.assertEqual(uprights, [left, right])
        for side in outline:
            self.assertEqual(sorted({side.y1, side.y2} - {top, bottom}), [])
        inner = [s for s in shapes if isinstance(s, Line) and s.width == 0.3 and s.x1 == s.x2]
        self.assertEqual(sorted(s.x1 for s in inner), [left + 11.5, left + 23, right - 23, right - 11.5])
        self.assertEqual(face_box(self.wall), (left - 2, top - ARROW - 2, right + 2, bottom + 2))
        self.assertFalse(any(isinstance(s, Circle) and s.r > 1 for s in shapes))

    def test_hour_lines_fan_out_from_the_centre_to_the_frame(self):
        left, top, right, bottom = FRAME
        centre = face_centre(self.wall)
        lines = self.hour_lines(self.wall)
        self.assertEqual(len(lines), len(self.wall.hour_marks))
        lengths = {}
        for line, mark in zip(lines, self.wall.hour_marks):
            for x, y in ((line.x1, line.y1), (line.x2, line.y2)):
                self.assertAlmostEqual(self.bearing_from(centre, x, y), mark.angle)
            self.assertAlmostEqual(math.hypot(line.x1 - centre[0], line.y1 - centre[1]), 6)
            # It ends on the innermost band, which has two bands of numerals outside it.
            on_side = min(abs(line.x2 - (left + 23)), abs(line.x2 - (right - 23)))
            on_foot = abs(line.y2 - (bottom - 23))
            self.assertAlmostEqual(min(on_side, on_foot), 0)
            self.assertTrue(left + 23 - 1e-9 <= line.x2 <= right - 23 + 1e-9)
            self.assertTrue(top + 23 - 1e-9 <= line.y2 <= bottom - 23 + 1e-9)
            lengths[int(mark.time)] = math.hypot(line.x2 - line.x1, line.y2 - line.y1)
        # The centre is up in the corner the gnomon leans away from, so that the hours
        # about the gnomon, which lie closest together, have the longest lines.
        self.assertLess(centre[0], CX - 20)
        self.assertLess(centre[1], top + 23 + 15)
        self.assertEqual(max(lengths, key=lengths.get), 16)
        self.assertGreater(min(lengths[hour] for hour in range(13, 20)), 90)
        self.assertGreater(min(lengths.values()), 30)

    def test_gnomon_line_slants_from_the_centre_and_stays_inside_the_numerals(self):
        left, top, right, bottom = FRAME
        shapes = face_shapes(self.wall)
        centre = face_centre(self.wall)
        thick = next(s for s in shapes if isinstance(s, Line) and s.width == 1.2)
        self.assertEqual((thick.x1, thick.y1), centre)
        length = math.hypot(thick.x2 - centre[0], thick.y2 - centre[1])
        self.assertAlmostEqual(length, gnomon_size(self.wall)[0])
        self.assertAlmostEqual(self.bearing_from(centre, thick.x2, thick.y2), 138.59, places=2)
        self.assertLess(thick.x2, right - 23)
        self.assertLess(thick.y2, bottom - 23)
        dot = next(s for s in shapes if isinstance(s, Circle))
        self.assertEqual((dot.x, dot.y, dot.filled), (*centre, True))

    def test_numerals_stand_in_their_bands_where_their_lines_point(self):
        left, top, right, bottom = FRAME
        centre = face_centre(self.wall)
        numerals = self.numerals(self.wall)
        self.assertEqual(len(numerals), 2 * 10)
        for mark in self.wall.hour_marks:
            hour = int(mark.time)
            winter, summer = numerals[str(hour), False], numerals[str(hour + 1), True]
            # Winter time is the inner band, summer time the bold outer one, and both
            # numerals are where the hour line would pass if it ran on.
            for (x, y), inset in ((winter, 17.25), (summer, 5.75)):
                self.assertAlmostEqual(self.bearing_from(centre, x, y), mark.angle)
                from_edge = min(x - left, right - x, y - top, bottom - y)
                self.assertAlmostEqual(from_edge, inset)
        self.assertEqual(
            reading_note(self.wall),
            "Inner numbers show winter time (UTC+0), outer numbers summer time (UTC+1).",
        )
        # The bands are named along the top, which the numerals of this wall leave empty.
        labels = {s.text: s for s in face_shapes(self.wall) if isinstance(s, Text)}
        self.assertAlmostEqual(labels["summer time"].y, top + 5.75)
        self.assertAlmostEqual(labels["winter time"].y, top + 17.25)

    def test_numerals_have_far_more_room_than_round_a_circle(self):
        numerals = self.numerals(self.wall)
        lines = angles(self.wall)
        gaps = {
            hour: math.dist(numerals[str(hour), False], numerals[str(hour + 1), False])
            for hour in range(10, 19)
        }
        self.assertGreater(min(gaps.values()), 20)
        # Round the flat dial's inner ring the 17 and 18, either side of the gnomon,
        # would be a centimetre apart.
        round_a_circle = math.radians(lines[17] - lines[18]) * (R_OUTER - 1.5 * 11.5)
        self.assertAlmostEqual(round_a_circle, 10.6, places=1)
        self.assertGreater(gaps[17], 2.3 * round_a_circle)
        sizes = {s.size for s in face_shapes(self.wall) if isinstance(s, Text) and s.text.isdigit()}
        self.assertEqual(sizes, {6})

    def test_centre_goes_where_the_wall_needs_it(self):
        left, top, right, bottom = FRAME
        # Walls turned as far east as west of south are mirror images.
        west, east = (face_centre(make_dial(38.72, 0, wall=wall)) for wall in (225, 135))
        self.assertAlmostEqual(east[0] - CX, CX - west[0])
        self.assertAlmostEqual(east[1], west[1])
        self.assertGreater(east[0], CX + 20)
        # A wall facing due south has its lines fall evenly either side of the centre,
        # which is in the middle, as near the top as the margin lets it be.
        south = face_centre(make_dial(38.72, 0, wall=180))
        self.assertAlmostEqual(south[0], CX)
        self.assertAlmostEqual(south[1], top + 11.5 + 10)
        # A north wall's gnomon points straight up, and needs the room above the centre.
        north = make_dial(38.72, -9.14, 0, 1, wall=0)
        self.assertGreater(face_centre(north)[1], top + 23 + gnomon_size(north)[0])

    def test_half_and_quarter_hour_lines_run_to_the_frame_from_where_they_have_room(self):
        centre = face_centre(self.wall)
        fine = [s for s in face_shapes(self.wall) if isinstance(s, Line) and s.width in (0.25, 0.15)]
        others = [mark for mark in self.wall.marks if mark.time % 1]
        self.assertEqual(len(fine), len(others))
        starts = {}
        for line, mark in zip(fine, others):
            self.assertEqual(line.width, 0.25 if mark.time % 1 == 0.5 else 0.15)
            self.assertTrue(line.fine)
            for x, y in ((line.x1, line.y1), (line.x2, line.y2)):
                self.assertAlmostEqual(self.bearing_from(centre, x, y), mark.angle)
            starts[mark.time] = math.hypot(line.x1 - centre[0], line.y1 - centre[1])
            self.assertGreater(math.hypot(line.x2 - line.x1, line.y2 - line.y1), 4.9)
            self.assertGreater(math.hypot(line.x2 - centre[0], line.y2 - centre[1]), 30)
        # Where each begins, the lines on either side of it are a millimetre and a half
        # away at the nearest: half hours begin nearer the centre than quarters.
        by_time = {mark.time: mark.angle for mark in self.wall.marks}
        for time, start in starts.items():
            step = 0.5 if time % 1 == 0.5 else 0.25
            for neighbour in (time - step, time + step):
                if neighbour in by_time:
                    between = math.radians(abs(by_time[neighbour] - by_time[time]))
                    apart = 2 * start * math.sin(between / 2)
                    self.assertGreater(apart, 1.49, time)
        self.assertLess(max(starts[t] for t in starts if t % 1 == 0.5), 25)
        self.assertLess(max(starts[t] for t in starts if t % 1 != 0.5), 50)
        self.assertGreater(min(starts[t] for t in starts if t % 1 != 0.5), 25)

    def test_faces_all_round_the_compass_are_sound(self):
        left, top, right, bottom = FRAME
        dials = {}
        for latitude in (-45, 5, 38.72, 66):
            for wall in range(0, 360, 20):
                with contextlib.suppress(ValueError):
                    dials[latitude, wall] = make_dial(latitude, 3, 0, 1, wall=wall)
        self.assertGreater(len(dials), 40)
        dials[70, 40] = make_dial(70, 3, 0, 1, wall=40)  # lines close enough to need small numerals
        sizes, named = set(), set()
        for which, dial in dials.items():
            shapes = face_shapes(dial)
            centre = face_centre(dial)
            texts = [s for s in shapes if isinstance(s, Text)]
            numerals = [s for s in texts if s.text.isdigit()]
            self.assertEqual(len(numerals), 2 * len(dial.hour_marks))
            sizes.add(numerals[0].size)
            named.update((s.x, s.y) for s in texts if s.text == "winter time")
            for a in texts:
                # Everything written is inside the frame, but for the word by the arrow.
                if a.text != "up":
                    width = 0.56 * a.size * len(a.text)
                    self.assertGreater(a.x - width / 2, left, (which, a))
                    self.assertLess(a.x + width / 2, right, (which, a))
                    self.assertTrue(top < a.y - a.size / 2 and a.y + a.size / 2 < bottom, (which, a))
                for b in texts:
                    if a is not b and abs(a.y - b.y) < (a.size + b.size) / 2:
                        # Digits are about 0.56 em wide, and letters less.
                        widths = 0.56 * (a.size * len(a.text) + b.size * len(b.text)) / 2
                        self.assertGreater(abs(a.x - b.x), widths, (which, a, b))
            # No hour line is a stub, and the gnomon stands inside the numerals.
            for line in self.hour_lines(dial):
                self.assertGreater(math.hypot(line.x2 - line.x1, line.y2 - line.y1), 23.9, which)
            thick = next(s for s in shapes if isinstance(s, Line) and s.width == 1.2)
            self.assertEqual((thick.x1, thick.y1), centre)
            self.assertTrue(left + 23 < thick.x2 < right - 23, which)
            self.assertTrue(top + 23 < thick.y2 < bottom - 23, which)
        # Among them are walls whose lines are close enough for smaller numerals, and
        # walls with numerals along the top, where the bands are named somewhere else.
        self.assertEqual(max(sizes), 6)
        self.assertLess(min(sizes), 5)
        self.assertGreater(len(named), 2)
        self.assertIn((CX, top + 17.25), named)

    def test_terminal_picture_keeps_the_two_bands_of_numerals_apart(self):
        # In a small window the numerals of the two bands would touch along the sides.
        lines = preview(face_shapes(self.wall), face_box(self.wall), 50, 16)
        text = "\n".join(lines)
        self.assertLessEqual(len(lines), 16)
        self.assertIn("up", text)
        self.assertIsNone(re.search(r"\d{3}", text), text)
        for hour in range(10, 21):
            self.assertIn(str(hour), text)
        for line in lines:
            for number in re.findall(r"\d+", line):
                self.assertTrue(10 <= int(number) <= 20, line)
        # Nothing on a flat dial gives way like that.
        flat = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)
        self.assertFalse(any(s.yields for s in face_shapes(flat) if isinstance(s, Text)))


class AimTest(unittest.TestCase):
    def setUp(self):
        try:
            self.lisbon = ZoneInfo("Europe/Lisbon")
            self.london = ZoneInfo("Europe/London")
        except Exception:
            self.skipTest("no time zone database on this machine")
        self.dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)
        self.wall = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1, wall=225)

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

    def test_wall_sightings_wait_for_the_sun_to_come_round_to_the_wall(self):
        # In December the sun is up at eight, but it reaches a south-west wall near ten.
        times = self.by_watch(self.wall, self.lisbon, date(2026, 12, 6))
        self.assertEqual(min(times), "09:51")
        self.assertEqual(times["12:51"], "the 13 line")
        self.assertEqual(max(times), "16:21")
        # In July it is higher and further round before it clears the wall, and stays till evening.
        times = self.by_watch(self.wall, self.lisbon, date(2026, 7, 1))
        self.assertEqual(min(times), "13:34")
        self.assertEqual(times["14:04"], "the 14 line")
        self.assertEqual(max(times), "20:04")
        for day in (date(2026, 12, 6), date(2026, 7, 1)):
            for s in sightings(self.wall, self.lisbon, day):
                moment = look(self.wall, s.watch)
                self.assertGreater(moment.clearance, 4.5, s.watch)
                self.assertGreater(moment.altitude, 4.5, s.watch)

    def test_wall_shadow_really_lies_on_the_mark_at_the_watch_time(self):
        seen = 0
        for wall in (225, 141.5, 20):
            dial = make_dial(38.72, -9.14, 0, 1, wall=wall)
            for day in (date(2026, 2, 11), date(2026, 7, 1), date(2026, 11, 3), date(2026, 12, 7)):
                for s in sightings(dial, self.lisbon, day):
                    shown = read_marks(dial, look(dial, s.watch).angle)
                    self.assertAlmostEqual(shown * 60, s.mark_time * 60, delta=0.65, msg=(wall, s.watch))
                    seen += 1
        self.assertGreater(seen, 100)

    def test_wall_report_is_a_check_and_names_the_rings_the_other_way_round(self):
        out = aim_report(self.wall, self.lisbon, datetime(2026, 12, 6, 12, 30, tzinfo=self.lisbon))
        self.assertEqual(out[1], "Your watch is on winter time, so use the inner numbers.")
        self.assertEqual(out[4], "  12:51   the 13 line")
        text = " ".join(out)
        self.assertIn("A wall cannot be turned, so this is a check.", text)
        self.assertIn(
            "the wall does not face 225°: --showed finds what it does face from the reading.", text
        )
        self.assertNotIn("turn the dial", text)
        self.assertNotIn("level", text)
        # The night the clocks change, with every kind of line in the list.
        out = aim_report(self.wall, self.lisbon, datetime(2026, 3, 28, 17, 30, tzinfo=self.lisbon))
        self.assertIn("  By now your watch is on summer time, so use the bold outer numbers:", out)
        self.assertLessEqual(len(out), 23)
        self.assertLessEqual(max(map(len, out)), 80)

    def test_wall_report_when_the_sun_does_not_come_round(self):
        north = make_dial(38.72, -9.14, 0, 1, wall=0)
        out = aim_report(north, self.lisbon, datetime(2026, 12, 6, 10, 0, tzinfo=self.lisbon))
        self.assertEqual(out[1], "The sun does not shine on the wall well enough today or tomorrow.")
        self.assertGreater(len(sightings(north, self.lisbon, date(2026, 6, 21))), 4)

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
        self.wall = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1, wall=225)

    def look(self, *when):
        return look(self.dial, datetime(*when, tzinfo=self.lisbon))

    def look_at_wall(self, *when):
        return look(self.wall, datetime(*when, tzinfo=self.lisbon))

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
            (38.72, -9.14, "Europe/Lisbon", None, 1600),
            (-33.87, 151.21, "Australia/Sydney", None, 1600),
            (69.65, 18.96, "Europe/Oslo", None, 1600),  # Tromsø: marks all the way round
            (-31.55, 159.08, "Australia/Lord_Howe", None, 1600),  # half-hour summer time
            # Walls: toward the afternoon sun, the morning sun, away from the midday
            # sun, and toward it from the southern hemisphere.
            (38.72, -9.14, "Europe/Lisbon", 225, 800),
            (38.72, -9.14, "Europe/Lisbon", 112.5, 800),
            (38.72, -9.14, "Europe/Lisbon", 340, 150),
            (-33.87, 151.21, "Australia/Sydney", 20, 800),
            (69.65, 18.96, "Europe/Oslo", 181, 800),
        ]
        for latitude, longitude, name, wall, at_least in places:
            zone = ZoneInfo(name)
            dial = make_dial(latitude, longitude, *zone_offsets(name), wall)
            when, read = datetime(2026, 1, 1, tzinfo=timezone.utc), 0
            while when.year < 2030:
                watch = when.astimezone(zone)
                moment = look(dial, watch)
                if min(moment.altitude, moment.clearance) > 5:
                    shown = read_marks(dial, moment.angle) + watch.utcoffset().total_seconds() / 3600
                    behind = watch.hour * 60 + watch.minute - (shown - dial.utc_offset) * 60
                    behind = (behind + 720) % 1440 - 720
                    # Whole minutes on the sheet can do no better than half a minute; the rest
                    # is the sun's drift during the day and from one year to the next.
                    add = minutes_to_add(dial, watch.date())
                    self.assertAlmostEqual(behind, add, delta=0.9, msg=(name, wall, watch))
                    read += 1
                when += timedelta(hours=7, minutes=13)
            self.assertGreater(read, at_least, (name, wall))

    def test_wall_shadow_falls_away_from_the_sun(self):
        # Facing a south-west wall you look north-east, with the west on your left. On a
        # June afternoon the sun is high in the west: the shadow of the gnomon's top is
        # thrown to the right of the gnomon and far down the wall.
        base, height = gnomon_size(self.wall)
        foot_x = base * math.sin(math.radians(self.wall.gnomon_line))
        foot_y = base * math.cos(math.radians(self.wall.gnomon_line))
        self.assertGreater(foot_x, 30)
        self.assertLess(foot_y, -30)
        afternoon = self.look_at_wall(2026, 6, 21, 17, 0)
        self.assertGreater(afternoon.tip[0], foot_x + 20)
        self.assertLess(afternoon.tip[1], foot_y - 20)
        # Late on a winter morning the sun is low in the south, on the right: the shadow
        # is thrown to the left, and less far down.
        morning = self.look_at_wall(2026, 12, 21, 11, 30)
        self.assertLess(morning.tip[0], foot_x - 20)
        self.assertLess(morning.tip[1], foot_y)
        self.assertGreater(morning.tip[1], afternoon.tip[1])
        for moment in (afternoon, morning):
            # The sun stands over the wall by its altitude and how far round from
            # square-on it is, and the shadow of the top is thrown from its foot to match.
            alt, round_from_wall = math.radians(moment.altitude), math.radians(moment.bearing - 225)
            self.assertAlmostEqual(
                math.sin(math.radians(moment.clearance)), math.cos(alt) * math.cos(round_from_wall)
            )
            thrown = math.hypot(moment.tip[0] - foot_x, moment.tip[1] - foot_y)
            self.assertAlmostEqual(thrown, height / math.tan(math.radians(moment.clearance)))
            # It goes down the wall by the sun's altitude and sideways by its bearing alone.
            self.assertAlmostEqual(moment.tip[0] - foot_x, height * math.tan(round_from_wall))
            self.assertAlmostEqual(
                foot_y - moment.tip[1], height * math.tan(alt) / math.cos(round_from_wall)
            )
        # On a flat dial the height over the plate is the altitude.
        flat = self.look(2026, 6, 21, 17, 0)
        self.assertAlmostEqual(flat.clearance, flat.altitude)

    def test_wall_shadows_are_short_in_winter_and_long_in_summer(self):
        # Which is why winter time has the inner band of numerals on a wall dial.
        for hour in (12, 13, 14, 15, 16):
            winter = self.look_at_wall(2026, 12, 21, hour, 0)
            summer = self.look_at_wall(2026, 6, 21, hour + 1, 0)
            self.assertGreater(math.hypot(*summer.tip), 1.5 * math.hypot(*winter.tip))
            # The gnomon is long enough for even the winter shadow to reach the numerals.
            self.assertGreaterEqual(math.hypot(*winter.tip), line_reach(self.wall, winter.angle))

    def test_describes_the_sun_behind_or_grazing_the_wall(self):
        out = describe(self.wall, self.look_at_wall(2026, 6, 21, 9, 0))
        self.assertEqual(
            out[1:],
            [
                "The sun is 30° up in the east (bearing 83°), behind the wall, "
                "so there is no shadow to read."
            ],
        )
        self.assertEqual(shadow_shapes(self.wall, self.look_at_wall(2026, 6, 21, 9, 0)), [])
        out = describe(self.wall, self.look_at_wall(2026, 6, 21, 12, 40))
        self.assertEqual(
            out[1],
            "The sun is 70° up in the south-east (bearing 137°). "
            "It only grazes the wall, so the shadow is long and faint.",
        )
        self.assertIn("reads 12:38", out[2])
        # A low sun that meets the wall squarely throws a faint shadow, but not a long one.
        out = describe(self.wall, self.look_at_wall(2026, 12, 21, 16, 55))
        self.assertEqual(
            out[1],
            "The sun is 3° up in the south-west (bearing 236°). That is low, so the shadow is faint.",
        )
        out = describe(self.wall, self.look_at_wall(2026, 6, 21, 22, 0))
        self.assertEqual(
            out[1:], ["The sun is down then, 10° below the horizon, so there is no shadow to read."]
        )

    def test_describes_a_wall_dial_by_its_own_rings(self):
        self.assertEqual(
            describe(self.wall, self.look_at_wall(2026, 6, 21, 17, 0)),
            [
                "Sunday 21 June 2026, 17:00 on your watch (summer time, UTC+1).",
                "The sun is 45° up in the west (bearing 266°).",
                "On the bold outer ring the shadow's edge reads 16:58, 2 min behind your watch.",
                "The sheet's table says to add 2 min: 17:00, the same as your watch.",
            ],
        )
        out = describe(self.wall, self.look_at_wall(2026, 12, 21, 14, 0))
        self.assertEqual(
            out[2], "On the inner ring the shadow's edge reads 14:02, 2 min ahead of your watch."
        )

    def test_wall_shadow_is_drawn_from_the_slanted_gnomon_line(self):
        # Under a full-length gnomon the winter shadow reaches the numerals by itself.
        self.assertEqual(len(shadow_shapes(self.wall, self.look_at_wall(2026, 12, 21, 14, 0))), 1)
        # Under the shorter one of an enlarged dial it does not.
        short = replace(self.wall, gnomon_part=0.45)
        moment = look(short, datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc))
        shadow, line = shadow_shapes(short, moment)
        thick = next(s for s in face_shapes(short) if isinstance(s, Line) and s.width == 1.2)
        centre_x, centre_y = face_centre(short)
        self.assertEqual(shadow.points[0], (centre_x, centre_y))
        self.assertAlmostEqual(shadow.points[1][0], thick.x2)
        self.assertAlmostEqual(shadow.points[1][1], thick.y2)
        self.assertAlmostEqual(shadow.points[2][0], centre_x + moment.tip[0])
        self.assertAlmostEqual(shadow.points[2][1], centre_y - moment.tip[1])
        # A short winter shadow is carried on to where the hour lines end, at the numerals.
        self.assertTrue(line.dashed)
        self.assertEqual((line.x1, line.y1), shadow.points[2])
        along = math.degrees(math.atan2(line.x2 - centre_x, centre_y - line.y2))
        self.assertAlmostEqual(along, moment.angle)
        self.assertAlmostEqual(line.y2, FRAME[3] - 23)
        # A long one is cut off at the frame, where its edge still points the same way.
        left, top, right, bottom = FRAME
        grazing = self.look_at_wall(2026, 6, 21, 13, 30)
        self.assertGreater(math.hypot(*grazing.tip), 200)
        (long_shadow,) = shadow_shapes(self.wall, grazing)
        self.assertGreater(len(long_shadow.points), 3)
        for x, y in long_shadow.points:
            self.assertTrue(left - 1e-9 <= x <= right + 1e-9 and top - 1e-9 <= y <= bottom + 1e-9)
        on_frame = [(x, y) for x, y in long_shadow.points if abs(y - bottom) < 1e-9]
        self.assertEqual(on_frame, list(long_shadow.points[2:]))
        x, y = long_shadow.points[-1]  # where the edge that is read leaves the frame
        along = math.degrees(math.atan2(x - centre_x, centre_y - y))
        self.assertAlmostEqual(along, grazing.angle)
        shapes, height = picture(self.wall, moment, "Lisbon")
        texts = [s.text for s in shapes if isinstance(s, Text)]
        self.assertIn("Lisbon — 38.72° N, 9.14° W, wall facing 225° (south-west)", texts)
        # With a longer name the title, which now names the wall too, folds to stay on the page.
        shapes, taller = picture(self.wall, moment, "Lisbon, the wall beside the balcony door")
        title = [s for s in shapes if isinstance(s, Text) and s.bold and not s.text.isdigit()]
        self.assertEqual(len(title), 2)
        self.assertEqual(title[1].text, "wall facing 225° (south-west)")
        for line in title:
            self.assertLess(line.x + len(line.text) * line.size * 0.6, 200)
        self.assertGreater(taller, height)
        self.assertLess(max(s.y for s in shapes if isinstance(s, Text)), taller - 4)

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


class Screens:
    """A stand-in for the terminal: keys from a list, with None where time passes
    without one, and the screens shown kept to look at."""

    def __init__(self, keys, size=(80, 24)):
        self.keys, self.window, self.shown = list(keys), size, []

    def size(self):
        return self.window

    def show(self, lines):
        self.shown.append(lines)

    def key(self, wait):
        return self.keys.pop(0)


class PlayTest(unittest.TestCase):
    def setUp(self):
        try:
            self.lisbon = ZoneInfo("Europe/Lisbon")
        except Exception:
            self.skipTest("no time zone database on this machine")
        self.dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1)

    def lit(self, watch):
        return look(self.dial, watch).tip is not None

    def player(self, *when):
        return Player(datetime(*when, tzinfo=self.lisbon), self.lit)

    def press(self, player, *keys):
        for key in keys:
            self.assertTrue(player.press(key, datetime(2026, 12, 6, 14, 37, 20, tzinfo=self.lisbon)))
        return f"{player.watch:%Y-%m-%d %H:%M}"

    def test_arrows_stop_at_round_ten_minutes(self):
        player = self.player(2026, 6, 21, 17, 3, 40)
        self.assertEqual(self.press(player, "right"), "2026-06-21 17:10")
        self.assertEqual(self.press(player, "right"), "2026-06-21 17:20")
        self.assertEqual(self.press(player, "left", "left", "left"), "2026-06-21 16:50")
        self.assertEqual(self.press(self.player(2026, 6, 21, 17, 3, 40), "left"), "2026-06-21 17:00")
        self.assertEqual(self.press(self.player(2026, 6, 21, 23, 55), "right"), "2026-06-22 00:00")

    def test_time_passes_as_on_a_watch_when_the_clocks_change(self):
        # Lisbon's go from 01:00 to 02:00 on 29 March 2026, and from 02:00 back to 01:00 on 25 October.
        player = self.player(2026, 3, 29, 0, 50)
        self.assertEqual(self.press(player, "right"), "2026-03-29 02:00")
        self.assertEqual(self.press(player, "left"), "2026-03-29 00:50")

        player = self.player(2026, 10, 25, 0, 50)
        shown, moments = [], [player.watch.astimezone(timezone.utc)]
        for _ in range(14):
            shown.append(self.press(player, "right")[-5:])
            moments.append(player.watch.astimezone(timezone.utc))
        hour = [f"01:{minute:02d}" for minute in range(0, 60, 10)]
        self.assertEqual(shown, hour + hour + ["02:00", "02:10"])
        self.assertEqual({b - a for a, b in zip(moments, moments[1:])}, {timedelta(minutes=10)})
        self.assertEqual(self.press(player, *["left"] * 14), "2026-10-25 00:50")

    def test_another_day_shows_the_same_time_on_the_watch(self):
        player = self.player(2026, 3, 28, 17, 0)
        self.assertEqual(self.press(player, "up"), "2026-03-29 17:00")
        self.assertEqual(self.press(player, "down", "down"), "2026-03-27 17:00")
        # No watch showed 01:30 on 29 March. The day after, they did again.
        player = self.player(2026, 3, 28, 1, 30)
        self.assertEqual(self.press(player, "up"), "2026-03-29 02:30")
        self.assertEqual(self.press(player, "up"), "2026-03-30 01:30")

    def test_another_month_keeps_the_day_of_the_month_where_it_can(self):
        player = self.player(2026, 1, 31, 12, 0)
        self.assertEqual(self.press(player, "pgup"), "2026-02-28 12:00")
        self.assertEqual(self.press(player, "pgup"), "2026-03-28 12:00")
        self.assertEqual(self.press(player, "pgdn", "pgdn", "pgdn"), "2025-12-28 12:00")
        self.assertEqual(self.press(self.player(2028, 1, 31, 12, 0), "pgup"), "2028-02-29 12:00")
        self.assertEqual(step_date(date(2026, 12, 15), months=1), date(2027, 1, 15))
        self.assertEqual(step_date(date(2027, 1, 15), months=-1, days=-15), date(2026, 11, 30))

    def test_day_runs_from_its_first_shadow_to_its_last_and_begins_again(self):
        midnight = datetime(2026, 6, 21, tzinfo=self.lisbon)
        tens = [midnight + timedelta(minutes=minutes) for minutes in range(0, 24 * 60, 10)]
        lit = [watch for watch in tens if self.lit(watch)]
        self.assertEqual((f"{lit[0]:%H:%M}", f"{lit[-1]:%H:%M}"), ("06:20", "20:50"))

        player = self.player(2026, 6, 21, 12, 3)
        self.press(player, " ")
        seen = []
        for _ in range(2 * len(lit)):
            player.tick()
            seen.append(player.watch)
        self.assertEqual(f"{seen[0]:%H:%M}", "12:10")
        first = seen.index(lit[0])
        self.assertEqual(seen[first - 1], lit[-1])
        self.assertEqual(seen[first : first + len(lit)], lit)
        self.press(player, " ")
        self.assertIsNone(player.running)

    def test_day_with_no_shadow_runs_through_all_of_it(self):
        oslo = ZoneInfo("Europe/Oslo")
        tromso = make_dial(69.65, 18.96, utc_offset=1, summer_hours=1)
        player = Player(datetime(2026, 12, 21, 23, 40, tzinfo=oslo), lambda watch: look(tromso, watch).tip is not None)
        player.press(" ", None)
        seen = []
        for _ in range(3):
            player.tick()
            seen.append(f"{player.watch:%d %H:%M}")
        self.assertEqual(seen, ["21 23:50", "21 00:00", "21 00:10"])

    def test_year_runs_a_day_at_a_time_at_the_same_time_on_the_watch(self):
        player = self.player(2026, 3, 1, 1, 30)
        self.press(player, "y")
        seen = []
        for _ in range(365):
            player.tick()
            seen.append(f"{player.watch:%Y-%m-%d %H:%M}")
        self.assertEqual(seen[:2], ["2026-03-02 01:30", "2026-03-03 01:30"])
        self.assertEqual(seen[27:29], ["2026-03-29 02:30", "2026-03-30 01:30"])
        self.assertEqual(seen[-1], "2027-03-01 01:30")

    def test_space_stops_whatever_runs_and_y_the_year(self):
        player = self.player(2026, 6, 21, 12, 0)
        for key, running in [(" ", "day"), ("y", "year"), ("y", None), ("y", "year"), (" ", None)]:
            self.press(player, key)
            self.assertEqual(player.running, running)
        for key in ("q", "\x1b"):
            self.assertFalse(player.press(key, None))

    def test_keys_are_named_from_the_codes_a_terminal_sends(self):
        self.assertEqual(keys(b"\x1b[A\x1b[B\x1b[C\x1b[D"), ["up", "down", "right", "left"])
        self.assertEqual(keys(b"\x1bOA\x1bOD"), ["up", "left"])  # as a terminal in another mode sends them
        self.assertEqual(keys(b"\x1b[5~\x1b[6~"), ["pgup", "pgdn"])
        self.assertEqual(keys(b"\x1b[1;2C"), ["right"])  # with Shift held
        self.assertEqual(keys(b" Yq\x1b"), [" ", "y", "q", "\x1b"])
        self.assertEqual(keys(b"\x1b[3~\x1b[Z\x1b[C"), ["right"])  # after two keys that mean nothing here

    def test_screen_fits_the_window_and_the_picture_keeps_its_size(self):
        for columns, lines in [(80, 24), (50, 40), (200, 60)]:
            # From daylight, through a low sun, to after sunset: the notes get longer, then short.
            player = self.player(2026, 6, 21, 19, 53)
            terminal = Screens(["right"] * 12 + ["q"], (columns, lines))
            run(self.dial, "Lisbon", player, terminal)
            self.assertEqual(len(terminal.shown), 13)
            self.assertIn("19:53 on your watch", " ".join(terminal.shown[0]))
            self.assertIn("so the shadow is long and faint", " ".join(terminal.shown[6]))
            self.assertIn("The sun is down then", " ".join(terminal.shown[-1]))
            for screen in terminal.shown:
                self.assertLessEqual(len(screen), lines, (columns, lines))
                self.assertLessEqual(max(map(len, screen)), columns, (columns, lines))
                self.assertTrue(screen[-1].endswith(KEYS[-1]))
            pictures = {[line.startswith("Lisbon") for line in screen].index(True) for screen in terminal.shown}
            self.assertEqual(len(pictures), 1, (columns, lines))
            self.assertEqual(len({len(screen) for screen in terminal.shown}), 1, (columns, lines))

    def test_keys_are_listed_whole_in_a_narrow_window(self):
        for columns in (80, 50, 30):
            listed = key_lines(columns)
            self.assertLessEqual(max(map(len, listed)), columns)
            self.assertEqual("  ".join(listed), "  ".join(KEYS))
        self.assertEqual(len(key_lines(80)), 1)

    def test_what_runs_moves_on_while_no_key_is_pressed(self):
        player = self.player(2026, 6, 21, 12, 0)
        terminal = Screens([None, " ", None, None, "up", None, " ", None, "q"])
        run(self.dial, None, player, terminal)
        self.assertEqual(f"{player.watch:%Y-%m-%d %H:%M}", "2026-06-22 12:30")
        self.assertEqual(len(terminal.shown), 5)

    def test_n_goes_back_to_now(self):
        player = self.player(2026, 6, 21, 12, 0)
        run(self.dial, None, player, Screens(["n", "q"]), lambda clock: datetime(2026, 12, 6, 14, 37, 20, tzinfo=clock))
        self.assertEqual(player.watch, datetime(2026, 12, 6, 14, 37, tzinfo=self.lisbon))

    def test_end_of_the_calendar_stops_what_runs(self):
        last = datetime(9999, 12, 31, 12, 0, tzinfo=timezone.utc)
        player = Player(last, self.lit)
        terminal = Screens(["up", "pgup", "y", None, "q"])
        run(self.dial, None, player, terminal)
        self.assertEqual(player.watch, last)
        self.assertIsNone(player.running)
        self.assertEqual(len(terminal.shown), 1)


@unittest.skipIf(pty is None, "no pseudo-terminals on this system")
class PlayInTerminalTest(unittest.TestCase):
    def test_keys_move_the_moment_and_the_terminal_is_left_as_it_was(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))

        def settings():
            # Less a flag a Mac raises by itself whenever a terminal goes back to taking whole lines.
            modes = termios.tcgetattr(slave)
            modes[3] &= ~termios.PENDIN
            return modes

        before = settings()
        process = subprocess.Popen(
            [sys.executable, "-m", "gnomon", "38.72N", "9.14W", "--utc-offset", "0"]
            + ["--name", "Lisbon", "--play", "21 June 2026 16:03"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=Path(__file__).resolve().parent.parent,
            env={name: value for name, value in os.environ.items() if name not in ("COLUMNS", "LINES")},
        )
        self.addCleanup(process.kill)
        seen = b""

        def wait_for(text):
            nonlocal seen
            limit = time.monotonic() + 30
            while text.encode() not in seen:
                ready = select.select([master], [], [], max(0, limit - time.monotonic()))[0]
                self.assertTrue(ready, f"no {text!r} in {seen[-300:]!r}")
                seen += os.read(master, 65536)

        wait_for("16:03 on your watch")
        os.write(master, b"\x1b[C")
        wait_for("21 June 2026, 16:10 on your watch")
        os.write(master, b"\x1b[A")
        wait_for("22 June 2026, 16:10 on your watch")
        os.write(master, b"q")
        wait_for("For a PDF of this moment, give --at 22 June 2026 16:10 in place of --play.")
        self.assertEqual(process.wait(30), 0)
        # Its own screen while it played, and the window as it was once it stopped.
        self.assertTrue(seen.startswith(b"\x1b[?1049h"), seen[:40])
        self.assertIn(b"\x1b[?1049l", seen)
        self.assertEqual(settings(), before)


class WallReadingTest(unittest.TestCase):
    """Finding which way a wall faces from what a dial hanging on it showed."""

    @classmethod
    def setUpClass(cls):
        try:
            cls.lisbon = ZoneInfo("Europe/Lisbon")
        except Exception:
            raise unittest.SkipTest("no time zone database on this machine")
        cls.dial = make_dial(38.72, -9.14, 0, 1, wall=225)

    def said(self, report):
        """The bearing a report gives, and how far it says a minute in the reading moves it."""
        text = " ".join(report)
        facing = re.search(r"That puts the wall facing ([\d.]+)° \(", text)
        move = re.search(r"A minute either way in the reading moves that by ([\d.]+)°", text)
        return float(facing.group(1)), float(move.group(1))

    def test_mark_angle_undoes_read_marks(self):
        for dial in (self.dial, make_dial(38.72, -9.14, 0, 1), make_dial(-33.87, 151.21, 10, wall=20)):
            for mark in dial.marks:
                self.assertEqual(mark_angle(dial, mark.time), mark.angle)
            for before, after in zip(dial.marks, dial.marks[1:]):
                if after.time - before.time != 0.25:
                    continue
                for part in (0.1, 0.5, 0.9):
                    time = before.time + part / 4
                    self.assertAlmostEqual(read_marks(dial, mark_angle(dial, time)), time, places=9)
        first, last = self.dial.marks[0].time, self.dial.marks[-1].time
        self.assertEqual((first, last), (9.5, 19.75))
        self.assertIsNone(mark_angle(self.dial, first - 0.01))
        self.assertIsNone(mark_angle(self.dial, last + 0.01))
        self.assertIsNone(mark_angle(self.dial, 3))

    def test_a_dial_hung_on_its_own_wall_reads_as_look_says(self):
        for hour in range(10, 17):
            when = datetime(2026, 12, 6, hour, 20, tzinfo=self.lisbon)
            angle = hung_angle(self.dial, when, 225)
            self.assertAlmostEqual(angle, look(self.dial, when).angle, places=9)
        self.assertIsNone(hung_angle(self.dial, datetime(2026, 6, 21, 9, 0, tzinfo=self.lisbon), 225))

    def test_a_dial_laid_out_two_degrees_out_reads_slow_all_through_a_december_day(self):
        seen = 0
        for minutes in range(10 * 60, 16 * 60 + 31, 30):
            when = datetime(2026, 12, 6, tzinfo=self.lisbon) + timedelta(minutes=minutes)
            shown, due = (hung_reading(self.dial, when, wall) for wall in (227, 225))
            self.assertTrue(6 < due - shown < 8, (when, due - shown))
            report = reading_report(self.dial, when, round(shown))
            facing, move = self.said(report)
            # The reading is to the nearest minute, and a minute moves the answer this far.
            self.assertAlmostEqual(facing, 227, delta=move / 2 + 0.06, msg=when)
            self.assertLess(move, 0.35)
            self.assertRegex(report[2], r"It showed \d\d:\d\d, [678] min slow\.$")
            self.assertIn(f"To lay out the next dial, give --wall {facing:g}.", report[-1])
            seen += 1
        self.assertEqual(seen, 14)

    def test_report_says_what_it_made_of_the_reading(self):
        when = datetime(2026, 12, 6, 15, 30, tzinfo=self.lisbon)
        self.assertEqual(
            reading_report(self.dial, when, 15 * 60 + 32),
            [
                "Sunday 6 December 2026, 15:30 on your watch (UTC+0).",
                "The sun was 15° up in the south-west (bearing 223.2°).",
                "On a wall facing 225° the dial would have shown 15:39 on its inner ring. "
                "It showed 15:32, 7 min slow.",
                "That puts the wall facing 227° (south-west). A minute either way in the "
                "reading moves that by 0.3°.",
                "To lay out the next dial, give --wall 227. This takes the dial to hang plumb "
                "with its gnomon square to it, so check both, and read it again at another "
                "time of day first: the answers should agree to within a degree.",
            ],
        )

    def test_summer_readings_are_taken_from_the_summer_ring(self):
        when = datetime(2026, 6, 21, 17, 0, tzinfo=self.lisbon)
        shown = round(hung_reading(self.dial, when, 223)) + 60
        report = reading_report(self.dial, when, shown)
        self.assertEqual(report[0], "Sunday 21 June 2026, 17:00 on your watch (UTC+1).")
        self.assertEqual(
            report[2],
            "On a wall facing 225° the dial would have shown 16:58 on its bold outer ring. "
            "It showed 17:01, 3 min fast.",
        )
        facing, move = self.said(report)
        self.assertAlmostEqual(facing, 223, delta=move / 2 + 0.06)
        # Read off the winter ring by mistake, the same shadow is an hour out.
        mistaken = " ".join(reading_report(self.dial, when, shown - 60))
        self.assertIn("It showed 16:01, 57 min slow.", mistaken)
        self.assertIn(
            "That is a long way from 225°. Check that 16:01 is what the shadow's edge read "
            "on the bold outer ring, before the minutes of the sheet's table were added.",
            mistaken,
        )
        # A dial without a summer ring is read in standard time, and has no ring to name.
        plain = make_dial(38.72, -9.14, 0, wall=225)
        standard = when.astimezone(timezone.utc)
        report = reading_report(plain, standard, shown - 60)
        self.assertEqual(report[0], "Sunday 21 June 2026, 16:00 on your watch (UTC+0).")
        self.assertIn("would have shown 15:58. It showed 16:01, 3 min fast.", report[2])
        self.assertEqual(self.said(report)[0], facing)

    def test_recovers_the_wall_a_dial_hangs_on(self):
        utc = timezone.utc
        places = [(38.72, -9.14, 225), (38.72, -9.14, 141.5), (52.0, 5.0, 180), (-33.87, 151.21, 20)]
        seen = 0
        for latitude, longitude, laid_out in places:
            dial = make_dial(latitude, longitude, 0, wall=laid_out)
            for off in (-6, -2, -0.4, 1, 3, 8):
                for month, day in [(12, 6), (3, 20), (6, 21), (9, 30)]:
                    for hour in range(24):
                        when = datetime(2026, month, day, hour, 10, tzinfo=utc)
                        angle = hung_angle(dial, when, laid_out + off)
                        if angle is None or read_marks(dial, angle) is None:
                            continue
                        sun = sun_direction(when, latitude, longitude)
                        # Every wall it names is one the shadow would lie just so on.
                        for wall in walls_showing(dial, sun, angle):
                            self.assertAlmostEqual(
                                turn(hung_angle(dial, when, wall) - angle), 0, places=6
                            )
                        if min(sun[2], replace(dial, wall=laid_out + off).on_plate(sun)[2]) < 0.1:
                            continue  # too low, or raking along the wall, to read
                        # From exactly where the shadow lies, exactly the wall.
                        nearest = walls_showing(dial, sun, angle)[0]
                        self.assertAlmostEqual(turn(nearest - laid_out - off), 0, places=6)
                        # From a reading to the minute, as near as the report says a minute allows.
                        shown = round(read_marks(dial, angle) * 60)
                        facing, move = self.said(reading_report(dial, when, shown))
                        self.assertAlmostEqual(
                            turn(facing - laid_out - off), 0, delta=move / 2 + 0.11, msg=(dial.wall, off, when)
                        )
                        seen += 1
        self.assertGreater(seen, 400)

    def test_only_walls_the_shadow_would_really_lie_so_on_are_named(self):
        # Any mark under any sun, not only those a nearby wall would give: the shadow lies
        # along a line on up to two walls, but on some it points the other way along it,
        # and some have the sun behind them.
        utc = timezone.utc
        counts = {0: 0, 1: 0, 2: 0}
        for dial in (self.dial, make_dial(-60, 0, 0, wall=135), make_dial(20, 0, 0, wall=0)):
            for mark in dial.marks[::3]:
                for month in (12, 3, 6):
                    for hour in range(24):
                        when = datetime(2026, month, 21, hour, 56, tzinfo=utc)
                        sun = sun_direction(when, dial.latitude, dial.longitude)
                        if sun[2] <= 0:
                            continue
                        walls = walls_showing(dial, sun, mark.angle)
                        counts[len(walls)] += 1
                        for wall in walls:
                            lies = hung_angle(dial, when, wall)
                            self.assertIsNotNone(lies, (dial.wall, mark, when, wall))
                            self.assertAlmostEqual(turn(lies - mark.angle), 0, places=6)
                        nearest = [abs(turn(wall - dial.wall)) for wall in walls]
                        self.assertEqual(nearest, sorted(nearest))
        self.assertTrue(all(count > 10 for count in counts.values()), counts)
        # One of the two walls ruled out for pointing the other way.
        dial = make_dial(-60, 0, 0, wall=135)
        sun = sun_direction(datetime(2026, 12, 21, 10, 56, tzinfo=utc), -60, 0)
        (wall,) = walls_showing(dial, sun, mark_angle(dial, 6))
        self.assertAlmostEqual(wall, 21.08, delta=0.01)

    def test_a_reading_within_a_minute_of_right_is_no_reason_for_a_new_dial(self):
        when = datetime(2026, 12, 6, 15, 30, tzinfo=self.lisbon)
        for shown, how in [(939, "as it should"), (940, "1 min fast"), (938, "1 min slow")]:
            report = reading_report(self.dial, when, shown)
            self.assertTrue(report[2].endswith(f", {how}."), report[2])
            self.assertEqual(
                report[-1],
                "That is as near to the 225° the dial was laid out for as a reading to the "
                "minute can tell, so the dial is right for its wall.",
            )
            self.assertNotIn("give --wall", " ".join(report))
        self.assertIn("give --wall 224.4.", reading_report(self.dial, when, 941)[-1])

    def test_a_reading_that_says_little_about_the_wall_is_not_laid_out_by(self):
        # A midsummer sun 60 degrees up in the tropics: the shadow hardly moves as the wall turns.
        dial = make_dial(20, 0, 0, wall=0)
        when = datetime(2026, 6, 21, 14, 11, tzinfo=timezone.utc)
        report = reading_report(dial, when, round(hung_reading(dial, when, 2)))
        self.assertEqual(
            report[-1],
            "That puts the wall facing 357.4° (north). A minute either way in the reading "
            "moves that by 5.3°, too much to lay a dial out by: read the dial again at "
            "another time of day.",
        )
        self.assertEqual(len(report), 4)
        # An hour later a reading rounded to the minute fits no wall at all.
        when = datetime(2026, 6, 21, 15, 25, tzinfo=timezone.utc)
        with self.assertRaisesRegex(
            ValueError, "on no wall would this dial have shown 15:25 at 15:25 on 21 June 2026"
        ):
            reading_report(dial, when, round(hung_reading(dial, when, 352)))

    def test_a_wall_that_takes_no_dial_is_reported(self):
        dial = make_dial(52, 0, 0, wall=60)
        when = datetime(2026, 12, 21, 9, 15, tzinfo=timezone.utc)
        report = reading_report(dial, when, round(hung_reading(dial, when, 66)))
        self.assertIn("That puts the wall facing 66.1° (north-east).", report[3])
        self.assertEqual(
            report[-1],
            "No dial can be laid out for that: a dial on a wall facing 66.1 degrees at this "
            "latitude would have its gnomon 14 degrees from the wall, too flat against it to "
            "lay out well; the wall must face within 65 degrees of due north or south.",
        )

    def test_readings_the_dial_cannot_have_shown_are_refused(self):
        when = datetime(2026, 12, 6, 15, 30, tzinfo=self.lisbon)
        with self.assertRaisesRegex(
            ValueError,
            "the dial for a wall facing 225 degrees has no mark for 08:00 on its inner ring: "
            "its marks there run from 09:30 to 19:45$",
        ):
            reading_report(self.dial, when, 8 * 60)
        with self.assertRaisesRegex(ValueError, "the sun was down at 23:30 on 6 December 2026"):
            reading_report(self.dial, when.replace(hour=23), 15 * 60)
        # A wall that faces north has the sun early and late, and its summer ring reads an hour on.
        north = make_dial(38.72, -9.14, 0, 1, wall=0)
        with self.assertRaisesRegex(
            ValueError,
            "no mark for 12:00 on its bold outer ring: its marks there run "
            "from 06:30 to 09:45 and from 17:30 to 20:45$",
        ):
            reading_report(north, datetime(2026, 6, 21, 7, 30, tzinfo=self.lisbon), 12 * 60)
        # When the sun is behind the wall the dial was laid out for, there is nothing to compare with.
        early = datetime(2026, 12, 6, 9, 0, tzinfo=self.lisbon)
        self.assertIsNone(look(self.dial, early).tip)
        report = reading_report(self.dial, early, round(hung_reading(self.dial, early, 215)))
        self.assertEqual(report[2], "The dial showed 09:44 on its inner ring.")
        self.assertAlmostEqual(self.said(report)[0], 215, delta=0.2)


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

    def test_wall_bearing_accepts_degrees_and_compass_points(self):
        for text, expected in [
            ("225", 225),
            ("221.3°", 221.3),
            ("0", 0),
            ("360", 0),
            ("SW", 225),
            ("sw", 225),
            ("south-west", 225),
            ("South West", 225),
            ("southwest", 225),
            ("N", 0),
            ("ssw", 202.5),
            ("west-north-west", 292.5),
        ]:
            self.assertEqual(bearing(text), expected, text)
        for bad in ("-45", "361", "sideways", "SWS", "south-south", "", "225 SW"):
            with self.assertRaises(Exception, msg=bad):
                bearing(bad)

    def test_wall_bearing_from_the_shadow_of_a_box(self):
        # Facing a wall that faces south-west, the south is on your right. A sun 20 degrees
        # round to the south of square-on throws the shadow of a box standing 100 out from
        # the wall 36.4 to the left of it (tan 20 = 0.364), however high the sun is.
        self.assertAlmostEqual(wall_bearing(205, 100, 36.4, "left"), 225, delta=0.01)
        self.assertAlmostEqual(wall_bearing(245, 100, 36.4, "right"), 225, delta=0.01)
        self.assertAlmostEqual(wall_bearing(225, 100, 0, "left"), 225)
        self.assertAlmostEqual(wall_bearing(10, 100, 100, "left"), 55)
        self.assertAlmostEqual(wall_bearing(10, 100, 100, "right"), 325)

    def test_measuring_a_wall_recovers_the_wall_a_shadow_was_cast_on(self):
        utc = timezone.utc
        walls = [(38.72, -9.14, 225), (38.72, -9.14, 141.5), (-33.87, 151.21, 20)]
        for latitude, longitude, wall in walls:
            dial = make_dial(latitude, longitude, 0, wall=wall)
            found = 0
            for hour in range(24):
                for month, day, minute in [(12, 6, 10), (6, 21, 40)]:
                    when = datetime(2026, month, day, hour, minute, tzinfo=utc)
                    # The outer edge of a box standing 120 out from the wall, and where on
                    # the wall the sun puts its shadow: this far to the right of the box.
                    right, _, out = dial.on_plate(sun_direction(when, latitude, longitude))
                    if look(dial, when).tip is None:
                        continue
                    across = -120 * right / out
                    side = "right" if across > 0 else "left"
                    typed = ("120", f"{abs(across):.1f}", side)
                    report = measure_report(latitude, longitude, when, *typed)
                    said = float(report[2].split("facing ")[1].split("°")[0])
                    # The shadow is measured to a tenth of a unit, so the bearing comes out
                    # within a tenth of a degree, less when the sun rakes along the wall.
                    self.assertAlmostEqual(turn(said - wall), 0, delta=0.11, msg=(wall, when))
                    self.assertIn(f"give --wall {said:g}.", report[3])
                    found += 1
            self.assertGreater(found, 12)

    def test_measuring_a_wall_says_what_it_made_of_the_measurements(self):
        try:
            lisbon = ZoneInfo("Europe/Lisbon")
        except Exception:
            self.skipTest("no time zone database on this machine")
        when = datetime(2026, 12, 6, 14, 30, tzinfo=lisbon)
        self.assertEqual(
            measure_report(38.72, -9.14, when, "120", "85", "Left"),
            [
                "Sunday 6 December 2026, 14:30 on your watch (UTC+0).",
                "The sun was 22° up in the south-west (bearing 210.6°).",
                "A shadow reaching 85 to the left of a box that stands 120 out puts the wall "
                "facing 245.9° (south-west).",
                "To lay out its dial, give --wall 245.9. It is worth measuring again at another "
                "time of day first: the two answers should agree to within a degree.",
            ],
        )
        for typed in ("0", "85", "left"), ("120", "-1", "left"), ("120", "85", "up"), ("a", "b", "left"):
            with self.assertRaisesRegex(ValueError, "such as 120 85 left"):
                measure_report(38.72, -9.14, when, *typed)
        with self.assertRaisesRegex(ValueError, "the sun was down at 23:30 on 6 December 2026"):
            measure_report(38.72, -9.14, when.replace(hour=23), "120", "85", "left")
        with self.assertRaises(ValueError):
            measure_report(138.72, -9.14, when, "120", "85", "left")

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
            make_dial(38.72, -9.14, utc_offset=0, summer_hours=1, wall=225),
            make_dial(-33.87, 151.21, utc_offset=10, wall=337.5),  # gnomon line anticlockwise
            make_dial(69.65, 18.96, utc_offset=1, summer_hours=1, wall=180),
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
            # An SVG holds one page, so the gnomon's sheet goes in a file of its own.
            self.assertIn("the gnomon to cut out is in dial-gnomon.svg", " ".join(out.getvalue().split()))
            self.assertEqual(sorted(f.name for f in Path(folder).iterdir()), ["dial-gnomon.svg", "dial.svg"])
            svg = "{http://www.w3.org/2000/svg}"
            texts = [t.text for t in ET.parse(path).getroot().iter(f"{svg}text")]
            self.assertIn("Lisbon", texts)
            self.assertNotIn("Gnomon: 38.7° at the dot", texts)
            parts = ET.parse(Path(folder) / "dial-gnomon.svg").getroot()
            self.assertEqual(parts.get("viewBox"), "0 0 210 297")
            self.assertIn("Gnomon: 38.7° at the dot", [t.text for t in parts.iter(f"{svg}text")])

    def test_run_writes_a_pdf_of_both_sheets(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dial.PDF"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["38.72N", "9.14W", "--utc-offset", "0", "--name", "Lisbon", "-o", str(path)])
            self.assertIn(
                f"Wrote {path} (two A4 pages to print: the dial, then the gnomon to cut out).",
                " ".join(out.getvalue().split()),
            )
            self.assertEqual([f.name for f in Path(folder).iterdir()], ["dial.PDF"])
            dial_sheet, gnomon_sheet = pdf_pages(path.read_bytes())
            self.assertIn("(Lisbon) Tj", dial_sheet)
            self.assertIn("(Gnomon: 38.7\\260 at the dot) Tj", gnomon_sheet)
            # --at draws its picture in a PDF too, beside the sheets and not over them.
            sheets = path.read_bytes()
            with contextlib.redirect_stdout(out):
                main(["38.72N", "9.14W", "--utc-offset", "0", "-o", str(path), "--at", "21 June 2026 16:00"])
            self.assertIn(f"Wrote {Path(folder) / 'dial-shadow.PDF'}", out.getvalue())
            self.assertEqual(path.read_bytes(), sheets)
            (drawing,) = pdf_pages((Path(folder) / "dial-shadow.PDF").read_bytes())
            self.assertIn("0.769 g\n", drawing)

    def test_sheets_enlarges_the_dial_in_a_pdf(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "wall.pdf"
            wall = ["38.72N", "9.14W", "--utc-offset", "0", "--name", "Lisbon", "--wall", "225"]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(wall + ["--sheets", "6", "-o", str(path)])
            text = " ".join(out.getvalue().split())
            self.assertIn("On 6 sheets (3 across, 2 down): a dial 51 cm wide", text)
            self.assertIn(f"Wrote {path} (9 A4 pages: notes, the dial in 6 pieces, and the gnomon).", text)
            drawings = pdf_pages(path.read_bytes())
            self.assertEqual(len(drawings), 9)
            self.assertIn("(Lisbon: sheet B3) Tj", drawings[6])
            # The picture of a moment is of the dial with the gnomon it gets at that size.
            for sheets, reads in (("6", "14:02"), ("12", "14:02")):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    main(wall + ["--sheets", sheets, "-o", str(path), "--at", "21 December 2026 14:00"])
                self.assertIn(f"The shadow's edge reads {reads}, 2 min ahead of your watch.", out.getvalue())
            self.assertEqual(len(pdf_pages(path.read_bytes())), 9)
            for arguments, message in [
                (["--sheets", "6", "-o", str(Path(folder) / "wall.svg")], "is written as a PDF"),
                (["--sheets", "1", "-o", str(path)], "--sheets needs a number of sheets from 2 to 30"),
                (["--sheets", "31", "-o", str(path)], "--sheets needs a number of sheets from 2 to 30"),
                (["--sheets", "six", "-o", str(path)], "invalid int value"),
            ]:
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                    main(wall + arguments)
                self.assertIn(message, err.getvalue())
            self.assertEqual(sorted(f.name for f in Path(folder).iterdir()), ["wall-shadow.pdf", "wall.pdf"])

    def test_output_must_be_a_pdf_or_an_svg_that_can_be_written(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, title, message in [
                ("dial.png", "Lisbon", "-o needs a name ending .pdf or .svg, not 'dial.png'"),
                ("dial", "Lisbon", "-o needs a name ending .pdf or .svg, not 'dial'"),
                ("dial.pdf", "Łódź", "a PDF's built-in font has no 'Ł' or 'ź'"),
            ]:
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                    main(["51.77N", "19.46E", "--utc-offset", "1", "--name", title]
                         + ["-o", str(Path(folder) / name)])
                self.assertIn(message, err.getvalue())
            self.assertEqual(list(Path(folder).iterdir()), [])
            # An SVG is drawn with whatever fonts the viewer has, so any name will do.
            with contextlib.redirect_stdout(io.StringIO()):
                main(["51.77N", "19.46E", "--utc-offset", "1", "--name", "Łódź"]
                     + ["-o", str(Path(folder) / "dial.svg")])
            self.assertIn("Łódź", (Path(folder) / "dial.svg").read_text(encoding="utf-8"))

    def test_wall_report_says_how_the_dial_hangs(self):
        dial = make_dial(38.72, -9.14, utc_offset=0, summer_hours=1, wall=225)
        out = report(dial, "Lisbon", Path("dial.svg"), 80, 24)
        text = "\n".join(out)
        for note in (
            "Lisbon — 38.72° N, 9.14° W, wall facing 225° (south-west)",
            "Each degree that bearing is out costs a few minutes; --measure-wall finds it.",
            "The gnomon rises 33.5° from the wall on the line 138.6° clockwise from the top.",
        ):
            self.assertIn(note, out)
        self.assertIn("clockwise from the top:", text)
        self.assertIn("To check the dial, add --aim.", text)
        self.assertNotIn("north", text)
        self.assertNotIn("To aim the dial", text)
        # Enough of the window is left for the picture to be read.
        self.assertGreaterEqual(sum(any(c >= "\u2800" for c in line) for line in out), 15)
        west_of_north = report(make_dial(-33.87, 151.21, 10, wall=337.5), None, Path("dial.svg"), 100, 40)
        self.assertIn("on the line 150.3° anticlockwise from the top.", "\n".join(west_of_north))
        due_south = report(make_dial(40, -75, wall=180), None, Path("dial.svg"), 100, 40)
        self.assertIn("on the line 180.0° clockwise from the top.", "\n".join(due_south))

    def test_wall_run_prints_the_dial_and_writes_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dial.svg"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["38.72N", "9.14W", "--utc-offset", "0", "--wall", "SW", "-o", str(path)])
            self.assertIn("38.72° N, 9.14° W, wall facing 225° (south-west)", out.getvalue())
            self.assertIn("12h  -168.8", out.getvalue())
            texts = [t.text for t in ET.parse(path).getroot().iter("{http://www.w3.org/2000/svg}text")]
            self.assertIn("Wall facing 225° (south-west)", texts)
            self.assertIn("up", texts)
            # The steps and the gnomon each have a file beside the dial's.
            self.assertIn(
                "the gnomon to cut out is in dial-gnomon.svg and dial-gnomon-2.svg",
                " ".join(out.getvalue().split()),
            )
            names = ["dial-gnomon-2.svg", "dial-gnomon.svg", "dial.svg"]
            self.assertEqual(sorted(f.name for f in Path(folder).iterdir()), names)
            svg = "{http://www.w3.org/2000/svg}"
            for name, words in (("dial-gnomon.svg", "Prop: holds the gnomon square while the glue sets"),
                                ("dial-gnomon-2.svg", "Gnomon: 33.5° at the dot")):
                self.assertIn(words, [t.text for t in ET.parse(Path(folder) / name).getroot().iter(f"{svg}text")])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["38.72N", "9.14W", "--utc-offset", "0", "--wall", "SW", "-o", str(path.with_suffix(".pdf"))])
            self.assertIn(
                f"Wrote {path.with_suffix('.pdf')} (three A4 pages to print: the dial, then the gnomon to cut out).",
                " ".join(out.getvalue().split()),
            )
            self.assertEqual(len(pdf_pages(path.with_suffix(".pdf").read_bytes())), 3)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["38.72N", "9.14W", "--utc-offset", "0", "--wall", "225", "-o", str(path)]
                     + ["--at", "21 December 2026 14:00"])
            self.assertIn("The shadow's edge reads 14:02, 2 min ahead of your watch.", out.getvalue())
            self.assertIn(f"Wrote {Path(folder) / 'dial-shadow.svg'}", out.getvalue())

    def test_measure_wall_prints_the_bearing_and_writes_no_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dial.svg"
            out = io.StringIO()
            arguments = ["38.72N", "9.14W", "--utc-offset", "0", "-o", str(path)]
            with contextlib.redirect_stdout(out):
                main(arguments + ["--measure-wall", "120", "85", "left", "--at", "6 December 2026 14:30"])
            lines = out.getvalue().splitlines()
            self.assertEqual(lines[0], "Sunday 6 December 2026, 14:30 on your watch (UTC+0).")
            self.assertIn("facing 245.9° (south-west).", out.getvalue())
            self.assertLessEqual(max(map(len, lines)), 80)
            self.assertEqual(list(Path(folder).iterdir()), [])
            # It needs no dial, so it works where a flat dial does not.
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["1.3N", "103.8E", "--utc-offset", "8", "--measure-wall", "120", "85", "right"]
                     + ["--at", "6 December 2026 14:30"])
            self.assertIn("To lay out its dial, give --wall", out.getvalue())

    def test_dial_time_is_hours_and_minutes_as_the_numbers_show_them(self):
        for text, minutes in [("15:32", 932), ("9:05", 545), ("17", 1020), (" 0:00 ", 0), ("15.32", 932)]:
            self.assertEqual(dial_time(text), minutes, text)
        for bad in ("24:00", "15:60", "15:3", "3pm", "-1", "", "15:32:10"):
            with self.assertRaises(Exception, msg=bad):
                dial_time(bad)

    def test_showed_prints_the_bearing_and_writes_no_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dial.svg"
            out = io.StringIO()
            arguments = ["38.72N", "9.14W", "--utc-offset", "0", "-o", str(path), "--wall", "225"]
            with contextlib.redirect_stdout(out):
                main(arguments + ["--showed", "15:32", "--at", "6 December 2026 15:30"])
            lines = out.getvalue().splitlines()
            self.assertEqual(lines[0], "Sunday 6 December 2026, 15:30 on your watch (UTC+0).")
            text = " ".join(lines)
            self.assertIn("would have shown 15:39. It showed 15:32, 7 min slow.", text)
            self.assertIn("That puts the wall facing 227° (south-west).", text)
            self.assertIn("To lay out the next dial, give --wall 227.", text)
            self.assertLessEqual(max(map(len, lines)), 80)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_bad_showed_input_exits_with_a_message(self):
        showed, at = ["--showed", "15:32"], ["--at", "6 December 15:30"]
        for arguments, message in [
            (["--utc-offset", "0"] + showed + at, "--showed needs --wall"),
            (["--utc-offset", "0", "--wall", "225"] + showed, "--showed needs --at"),
            (["--tz", "Europe/Lisbon", "--wall", "225", "--aim"] + showed, "--showed needs --at"),
            (["--wall", "225"] + showed + at, "--at needs --tz or --utc-offset"),
            (["--utc-offset", "0", "--measure-wall", "120", "85", "left"] + showed + at, "--showed needs --wall"),
            (["--utc-offset", "0", "--wall", "225", "--showed", "half past three"] + at, "such as 15:23"),
            (["--utc-offset", "0", "--wall", "225", "--showed", "8:00"] + at, "has no mark for 08:00"),
            (["--utc-offset", "0", "--wall", "225", "--at", "6 December 23:30"] + showed, "the sun was down"),
        ]:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                main(["38.72", "-9.14"] + arguments)
            self.assertIn(message, err.getvalue())

    def test_bad_wall_input_exits_with_a_message(self):
        measure, at = ["--measure-wall", "120", "85", "left"], ["--at", "6 December 14:30"]
        for arguments, message in [
            (["--wall", "W"], "within 70 degrees of due north or south"),
            (["--wall", "sideways"], "expected a bearing in degrees"),
            (["--wall", "SW"] + measure, "not allowed"),
            (["--utc-offset", "0"] + measure, "--measure-wall needs --at"),
            (["--tz", "Europe/Lisbon", "--aim"] + measure, "--measure-wall needs --at"),
            (measure + at, "--at needs --tz or --utc-offset"),
            (["--utc-offset", "0", "--measure-wall", "120", "85", "up"] + at, "such as 120 85 left"),
            (["--utc-offset", "0", "--at", "6 December 23:30"] + measure, "the sun was down"),
        ]:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                main(["38.72", "-9.14"] + arguments)
            self.assertIn(message, err.getvalue())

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

    def test_play_starts_at_the_moment_given_or_now_and_writes_no_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dial.pdf"
            arguments = ["38.72N", "9.14W", "--utc-offset", "0", "--name", "Lisbon", "-o", str(path)]
            terminal = mock.patch("gnomon.__main__.play_problem", return_value=None)
            with terminal, mock.patch("gnomon.__main__.play") as played:
                main(arguments + ["--play", "21", "June", "2026", "16:00"])
                main(arguments + ["--play"])
                main(arguments + ["--wall", "225", "--sheets", "6", "--play", "21 June 2026 16:00"])
            (dial, name, start), (_, _, now), (enlarged, _, _) = (call.args for call in played.call_args_list)
            self.assertEqual((name, start), ("Lisbon", datetime(2026, 6, 21, 16, 0, tzinfo=timezone.utc)))
            self.assertEqual(dial, make_dial(38.72, -9.14, utc_offset=0, summer_hours=None))
            self.assertLess(abs(now - datetime.now(timezone.utc)), timedelta(minutes=1))
            # As with --at, the shadow is that of the gnomon the enlarged dial will have.
            self.assertLess(enlarged.gnomon_part, 1)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_bad_play_input_exits_with_a_message(self):
        for arguments, message in [
            (["--play"], "--play needs --tz or --utc-offset"),
            (["--utc-offset", "0", "--play", "21 June"], "expected a date and time"),
            (["--utc-offset", "0", "--play", "--at", "21 June 17:00"], "not allowed"),
            (["--tz", "Europe/Lisbon", "--play", "--aim"], "not allowed"),
            (["--utc-offset", "0", "--play", "--measure-wall", "120", "85", "left"], "--measure-wall needs --at"),
            # What the tests print to is no terminal.
            (["--utc-offset", "0", "--play"], "--play needs a terminal"),
        ]:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                main(["38.72", "-9.14"] + arguments)
            self.assertIn(message, err.getvalue())
            self.assertEqual(out.getvalue(), "")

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
                (folder / "dial.pdf", report(dial, "Lisbon", folder / "dial.pdf", columns, lines)),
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
                [sys.executable, str(archive), "38.72N", "9.14W", "--utc-offset", "0"],
                cwd=folder,
                capture_output=True,
                text=True,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            # With no name given for it, the file is the PDF to print.
            self.assertIn("Wrote sundial.pdf", run.stdout)
            self.assertEqual(len(pdf_pages((Path(folder) / "sundial.pdf").read_bytes())), 2)


if __name__ == "__main__":
    unittest.main()
