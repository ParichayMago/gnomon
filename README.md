# gnomon

Lays out a flat (horizontal) sundial for a place on Earth. It shows the dial
in the terminal and writes an A4 SVG sheet with the dial face, a gnomon to cut
out, and the adjustments needed to turn a reading into clock time. It can also
show where the shadow will fall at a moment you name, to check the dial before
you make it.

It needs only Python 3.9 or newer; nothing to install.

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --name Lisbon -o lisbon.svg
```

Latitude and longitude are in degrees, written with a compass letter or as
signed numbers (north and east positive). Run `python3 -m gnomon -h` for all
options. The terminal picture is sized to the window, so the whole dial is
still on screen when the command finishes.

## What time the dial shows

- With `--tz ZONE` the hour lines are shifted for your longitude so the dial
  reads the zone's clock. If the zone has summer time, the dial gets two rings
  of numbers: the bold inner ring is summer time, the outer ring winter time.
- With `--utc-offset HOURS` the dial reads that standard (winter) time on a
  single ring; add the hour yourself in summer time.
- With neither, the dial reads local solar time: 12 is when the sun is due
  south (or north).
- Either way the sun runs up to 16 minutes fast or slow over the year. The
  sheet has a table of the minutes to add: find the month's row, run along it
  to today's date on the scale, and read the number in that cell. A cell
  covers the days that share a number, so the table is right for every day, to
  within a minute (it is in whole minutes) and for decades.

## Checking it first

To see the dial as it will look at some moment, add `--at` with a date and a
time on your watch:

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --name Lisbon -o lisbon.svg --at 21 June 17:00
```

The terminal shows the dial with the gnomon's shadow lying on it, and below it
where the sun is, what the edge of the shadow reads on the ring of numbers in
use, how far that is from your watch, and what the sheet's table of minutes
makes of it. The same picture is written as `lisbon-shadow.svg`, beside the
sheet; the sheet itself is left alone.

The date is this year's unless a year follows the month (`21 June 2027 17:00`);
`2027-06-21T17:00` and `5pm` work too. With `--utc-offset` the time is that
standard time.

The shadow is not drawn from the hour lines. It is cast from the gnomon as cut
out, by a sun placed in the sky from the date and time (good to a few seconds
of time between 1950 and 2050), so a reading that agrees with your watch is a
real check of the layout. With the table's minutes added it should be within a
minute of your watch. The table is worked out from that same sun, so here
`--at` checks that the table is drawn and read correctly, not the astronomy
behind it. What it cannot check is your handiwork: the dial must be level,
aimed, and the gnomon upright.

## Making it

1. Print the SVG (any browser opens it). Scaling to fit the page is harmless,
   because the gnomon is on the same sheet and scales with the dial.
2. Cut out the gnomon, ideally backed with stiff card. Fold its tab and glue it
   upright on the thick line, with the dotted corner on the centre of the dial.
3. Set the dial level with the arrow pointing true north (true south in the
   southern hemisphere). The easy way needs no compass: see below.

## Aiming it

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --aim
```

This lists watch times for the rest of today (and tomorrow), each with the
printed mark the shadow should lie on at that moment, named by the ring of
numbers in use for the season. With the dial level in the sun, wait for one of
the times and turn the dial until the shadow lies on that mark. It draws
nothing and writes no file, and it relies on this computer's clock being right.

## Taking it to another computer

`--aim` reads the clock of the computer it runs on, so run it on the one you
have with you. To carry the tool as a single file:

```
python3 bundle.py            # writes dist/gnomon.pyz
```

Copy `gnomon.pyz` across and run it with the same arguments:

```
python3 gnomon.pyz 38.72N 9.14W --tz Europe/Lisbon --aim
```

## Limits

- Latitudes between 15 and 85 degrees, north or south. Nearer the equator the
  midday lines of a flat dial crowd together.
- The sheet is A4 only.

## Tests

```
python3 -m unittest
```
