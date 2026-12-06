# gnomon

Lays out a paper sundial for a place on Earth, to lie flat (a horizontal dial)
or to hang on a wall. It shows the dial in the terminal and writes a PDF to
print on A4: one page with the dial face and the adjustments needed to turn a
reading into clock time, and one with a gnomon to cut out, fold and stand on
it. It can also show where the shadow will fall at a moment you name, to check
the dial before you make it, and let you move that moment with the keys, to
watch the shadow go through the day and the year.

It needs only Python 3.9 or newer; nothing to install.

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --name Lisbon -o lisbon.pdf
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
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --name Lisbon -o lisbon.pdf --at 21 June 17:00
```

The terminal shows the dial with the gnomon's shadow lying on it, and below it
where the sun is, what the edge of the shadow reads on the ring of numbers in
use, how far that is from your watch, and what the sheet's table of minutes
makes of it. The same picture is written as `lisbon-shadow.pdf`, beside the
sheets; the sheets themselves are left alone.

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

When the sun is down, or behind the wall of a wall dial, it says so.

### Watching the shadow move

To watch the shadow go round the dial through a day, or change through the
year, give `--play` where you would give `--at`:

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --name Lisbon --play 21 June 17:00
```

The terminal shows the dial and what it reads, as `--at` does, and the keys
move the moment it is shown at. With no date and time, it starts from now.

| Key           | What it does                                                   |
|---------------|----------------------------------------------------------------|
| `←` `→`       | ten minutes earlier or later, stopping at the round times      |
| `↑` `↓`       | a day later or earlier, at the same time on your watch         |
| `PgUp` `PgDn` | a month later or earlier                                       |
| space         | runs the day, or stops whatever is running                     |
| `y`           | runs the year, or stops it                                     |
| `n`           | goes back to now                                               |
| `q`           | stops; so do Esc and Ctrl-C                                    |

The day runs from its first shadow to its last and then begins again, ten
minutes at a time. The year runs a day at a time, at the same time on your
watch. The other keys work while either runs: run the day and press `PgUp` to
see it month by month, or run the year and press `→` for a later hour.

It writes no file. When you stop, the moment you stopped at is left in the
terminal, with the `--at` to give for a PDF of it. `--play` needs a terminal
on Linux or macOS; it does not work in the Windows console.

## Making it

You need scissors and a glue stick.

1. Print both pages of the PDF on A4, each on its own sheet. Plain paper will
   do and thin card is better, but nothing thicker: the gnomon has to fold to
   a sharp edge, because that edge casts the shadow you read.
2. Check the print. Each page has a square that is 50 mm each way at full
   size. A print that came out a little small is harmless, because the gnomon
   shrinks with the dial, as long as the square is still as wide as it is tall
   and the same size on both pages. If it is not, print again at actual size
   (100%).
3. Cut out the gnomon and the prop from the second page, along the solid
   lines. Fold the gnomon in half along its long dashed line, with the
   printing on the outside, and glue the two triangles together, keeping the
   glue off the two feet. Fold the feet outward, one to each side.
4. Glue the feet to the dial with the gnomon standing along the thick line,
   the corner with the dot on the centre of the dial. Fold the prop to a right
   angle and stand it on the dial with one half flat against the gnomon: it
   holds the gnomon upright while the glue sets.
5. Set the dial level with the arrow pointing true north (true south in the
   southern hemisphere). The easy way needs no compass: see below.

The second page says all this again beside the pieces.

To get SVG files instead, give `-o` a name ending `.svg`: the dial goes in
that file and the gnomon's page in a second one beside it, with `-gnomon`
added to the name (a wall dial's two pages in `-gnomon` and `-gnomon-2`). Print the PDF if you can: a browser that prints an SVG may
add margins and a scale of its own.

## Aiming it

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --aim
```

This lists watch times for the rest of today (and tomorrow), each with the
printed mark the shadow should lie on at that moment, named by the ring of
numbers in use for the season. With the dial level in the sun, wait for one of
the times and turn the dial until the shadow lies on that mark. It draws
nothing and writes no file, and it relies on this computer's clock being right.

## A dial for a wall

Where a sill loses the sun, a wall may keep it. Add `--wall` with the way the
wall faces and the sheet is for a dial that hangs flat against that wall:

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --name Lisbon --wall 225 -o lisbon-wall.pdf
```

The way a wall faces is the compass bearing of a line pointing straight out of
it, in degrees clockwise from true north: 225 for a wall that faces south-west.
A compass point such as `SW` or `south-west` works too, for a first look.

The dial is made and read like the flat one, and `--at` checks it in the same
way. What differs:

- The face is a frame, not a circle, with the numbers round its edge. On a
  wall the hours crowd together about the gnomon, so the centre is set off
  toward a corner, where those hours get the longest lines and their numbers
  the most room. For a wall that faces south-west it is near the top left, and
  the afternoon hours fan out across the sheet.
- The half and quarter hours are whole lines too, starting further from the
  centre than the hour lines, so that a shadow which ends short of the numbers
  can be read where it ends.
- The gnomon is longer than a flat dial's and has a sheet to itself, so the
  PDF has three pages: the dial, the steps with the prop, and the gnomon.
  Winter shadows are the short ones on a wall, and the gnomon is made long
  enough for the shortest of the year to reach the numbers along every line,
  if the face has room for one so long. In Lisbon, on a wall that faces
  south-west, it is 13 cm long and stands 8 cm out. Print it on thin card.
- The arrow points straight up, not north. Hang the dial flat on the wall with
  the arrow at the top and a plumb line (a thread with a weight on it) lying
  along one side of the frame.
- The thick line for the gnomon slants, and the gnomon is glued along it
  standing straight out from the dial, dot on the centre as before. Glue it
  with the dial lying flat on a table.
- Summer time is the bold outer ring of numbers and winter time the inner one,
  the other way round from the flat dial. A high summer sun rakes down a wall
  and throws long shadows on it; the low winter sun meets it squarely and
  throws short ones.
- There are lines only for the hours when the sun can be in front of the wall.

### A dial to read from across the room

On one sheet the dial is about 17 cm wide and its numbers 4 mm tall, which is
for reading at arm's length. Add `--sheets` with a number of sheets and the
face is enlarged to the biggest those sheets of A4 make, printed in pieces to
trim and glue together:

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --name Lisbon --wall 225 --sheets 6 -o lisbon-wall.pdf
```

For a wall dial:

| `--sheets` | across by down | dial | numbers |
|------------|----------------|-------|---------|
| 2          | 2 by 1         | 26 cm | 6 mm    |
| 4          | 2 by 2         | 35 cm | 9 mm    |
| 6          | 3 by 2         | 51 cm | 13 mm   |
| 12         | 4 by 3         | 69 cm | 17 mm   |
| 20         | 5 by 4         | 86 cm | 21 mm   |

Those are the numbers worth asking for: with one in between, gnomon uses the
sheets that make a difference and says so. Everything on the face grows
together, lines as well as numbers. Good eyesight can just make out numbers
4 or 5 mm tall from three metres, and three or four times that is comfortable:
from a chair three metres away 13 mm will do and 17 mm is easy.

The PDF then has:

- First, a sheet to keep: the steps for joining the pieces, a plan of them,
  and the notes and table of minutes at their usual size.
- The face, a sheet for each piece, named by row and place (`A1`, `A2`, ...
  along the top row). Each shows again the last 5 mm of the sheet before it
  and of the sheet above. Cut off its margin on those sides, along the printed
  lines, and glue it over them with the cut edge on the short marks in their
  margins: left to right along each row, then each row over the one above.
- Last, a sheet of steps for the gnomon with its prop, and the gnomon on a
  sheet to itself. Print that one on thin card: paper is too limp at this
  size.

The gnomon is still folded from one sheet, so it cannot grow as the face
does, and gnomon says what part of its full length it is. A flat dial's is
whole on six sheets, or within a tenth of it. A wall dial's is long to begin
with and stands out from the wall, so it is kept modest: on six sheets in
Lisbon it is 16 cm long and stands 11 cm out, 43% of the length that dial has
room for. The dial reads the same with it, because the angles are the same,
but the shadow is that much shorter and in winter ends well short of the
frame. So on a wall dial the hours are numbered a second time along their
lines, each just beyond where the shortest shadow of the year ends on it.
Those numbers show the time of the frame's inner band, which is winter time.
In midwinter the shadow ends beside its number; later in the year it lies
across the numbers on its way to the frame.

`--at` draws the shadow of the gnomon you will have if you give it the same
`--sheets`.

It works for a flat dial too, and is written as a PDF only.

### Finding which way the wall faces

A wall cannot be turned to suit its dial, so the dial is laid out to suit the
wall, and it is only as good as the bearing you give: each degree out costs a
few minutes, more at some hours than others. "Roughly south-west" is not near
enough. The sun and a box will measure it:

1. Stand a box (a shoe box will do) on something level, with one face flat
   against the wall, while the sun is on the wall.
2. Beside the box its shadow on the wall ends in an upright edge. Measure how
   far the box stands out from the wall, and how far that edge is from the
   side of the box, both in the same unit. Note which side of the box the
   shadow is on as you face the wall, and the time on your watch to the minute.
3. Give `--measure-wall` the two lengths and the side, and `--at` the time:

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --measure-wall 120 85 left --at 6 December 14:30
```

It prints the bearing to give `--wall`. Measure again at another time of day
before you print: the two answers should agree to within a degree.

Once the dial hangs, `--aim` (with the same `--wall`) lists watch times for
today and the mark the shadow should lie on at each. Here it is a check: if
the shadow is off the marks, the dial is not plumb or the bearing is wrong.

### Letting the dial measure the wall

A dial that hangs plumb and still reads wrong has measured its wall: how far
out it is at a known moment says which way the wall really faces. Read the
time at the edge of the shadow on the ring of numbers in use, before adding
the minutes from the sheet's table, and note the time on your watch. Then give
`--wall` the bearing that dial was laid out for, `--showed` the time it
showed and `--at` the time on your watch:

```
python3 -m gnomon 38.72N 9.14W --tz Europe/Lisbon --wall 225 --showed 15:32 --at 6 December 15:30
```

It says what the dial would have shown on the wall it was laid out for, how
far out it was, and the bearing to give `--wall` for the next dial. It also
says how far a minute's slip in the reading moves that bearing: about a third
of a degree for a low winter sun, more for a high summer one, when the
reading depends less on the wall.

This blames the whole error on the bearing. A dial that hangs out of plumb,
or a gnomon that leans, is out by minutes too, and passes for a wall that
faces another way: on a south-west wall in Lisbon, each degree out of plumb
passes for about half a degree of bearing in midwinter, one at the equinoxes
and up to three in midsummer. So check the frame against a plumb line first,
and prefer a winter reading. Reading the dial at two or three times of day
guards against a slip in one of them (the answers should agree to within a
degree), but it will not show up a dial that hangs slightly out of plumb.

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

- A flat dial needs a latitude between 15 and 85 degrees, north or south.
  Nearer the equator its midday lines crowd together.
- A wall dial needs a wall that does not face too nearly due east or west,
  where the gnomon would lie almost flat against it: in Lisbon, one facing
  within 70 degrees of due north or south. Outside the range for your
  latitude, gnomon says what the range is. Very near the equator a wall
  facing squarely north or south is ruled out instead.
- The wall must be upright, and a wall that faces away from the midday sun
  gets only the early and late hours of summer.
- The pages are A4 only.
- The PDF is set in the fonts every viewer and printer has built in, which
  have the letters of western European languages. For a `--name` with others,
  gnomon says so; an SVG takes any name.

## Tests

```
python3 -m unittest
```
