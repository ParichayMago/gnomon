# gnomon

Lays out a flat (horizontal) sundial for a place on Earth. It shows the dial
in the terminal and writes an A4 SVG sheet with the dial face, a gnomon to cut
out, and the adjustments needed to turn a reading into clock time.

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
  sheet has a table of minutes to add for each half month.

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
