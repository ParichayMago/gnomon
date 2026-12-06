"""Write sheet shapes as a PDF, which a printer takes as it is.

A page is drawn in millimetres with y growing downward, as the shapes are laid
out. The text is set in the Helvetica every PDF viewer and printer has built
in, so no font is carried in the file; its widths are needed here only to
centre text.
"""

from __future__ import annotations

import unicodedata

from .sheet import PAGE_HEIGHT, PAGE_WIDTH, Circle, Line, Polygon, Text, Window

POINTS_PER_MM = 72 / 25.4
ARC = 0.5522847498  # how far a curve's handles reach, as a part of the radius, to draw a quarter circle

# Widths of the characters from space to tilde, in thousandths of the font size.
_REGULAR = (
    "278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 278 278 584 584 584 556 "
    "1015 667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 "
    "333 556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 "
    "556 556 333 500 278 556 500 722 500 500 500 334 260 334 584"
)
_BOLD = (
    "278 333 474 556 556 889 722 238 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 333 333 584 584 584 611 "
    "975 722 722 722 722 667 611 778 722 278 556 722 611 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 333 278 333 584 556 "
    "333 556 611 556 611 556 333 611 611 278 278 556 278 889 611 611 "
    "611 611 389 556 333 611 556 778 556 556 500 389 280 389 584"
)
WIDTHS = {
    bold: dict(zip(map(chr, range(32, 127)), map(int, table.split())))
    for bold, table in ((False, _REGULAR), (True, _BOLD))
}
for _widths in WIDTHS.values():
    _widths.update({"°": 400, "–": 556, "—": 1000})

# The built-in fonts are sure to have only the characters of this encoding. It has
# no minus sign, and a sign that went missing from the table of minutes would turn
# "subtract" into "add", so a minus is drawn as the en dash, which looks the same.
ENCODING = "cp1252"
STAND_INS = {"−": "–"}


def _printable(text: str) -> str:
    return "".join(STAND_INS.get(c, c) for c in text)


def text_width(text: str, size: float, bold: bool = False) -> float:
    """How wide the PDF's font sets a line of text, in the unit `size` is in."""
    widths = WIDTHS[bold]
    total = 0
    for c in _printable(text):
        # An accented letter is as wide as the letter under the accent.
        plain = unicodedata.normalize("NFD", c)[0]
        total += widths.get(c) or widths.get(plain) or widths["0"]
    return total * size / 1000


def _number(value: float, places: int = 3) -> str:
    text = f"{value:.{places}f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _string(text: str) -> str:
    """A line of text as a PDF string, in plain ASCII."""
    try:
        encoded = _printable(text).encode(ENCODING)
    except UnicodeEncodeError:
        missing = sorted({c for c in _printable(text) if not _encodes(c)})
        raise ValueError(
            f"a PDF's built-in font has no {' or '.join(repr(c) for c in missing)}, "
            f"which {text!r} needs; leave it out, or write an SVG instead (-o with a name ending .svg)"
        ) from None
    out = []
    for byte in encoded:
        if byte in b"\\()":
            out.append("\\" + chr(byte))
        elif 32 <= byte < 127:
            out.append(chr(byte))
        else:
            out.append(f"\\{byte:03o}")
    return f"({''.join(out)})"


def _encodes(c: str) -> bool:
    try:
        c.encode(ENCODING)
    except UnicodeEncodeError:
        return False
    return True


def _points(*points: tuple[float, float]) -> str:
    return " ".join(f"{_number(x)} {_number(y)}" for x, y in points)


def _page(shapes: list, height: float) -> str:
    """The drawing instructions for one page."""
    scale = _number(POINTS_PER_MM, 6)
    out = [
        # From here on, positions are in mm from the top left corner of the page.
        f"{scale} 0 0 -{scale} 0 {_number(height * POINTS_PER_MM)} cm",
        "1 J 1 j",
    ]
    return "\n".join(out + _draw(shapes)) + "\n"


def _draw(shapes: list) -> list[str]:
    """The instructions that draw some shapes."""
    out: list[str] = []
    pen = None
    for s in shapes:
        if isinstance(s, Line) or (isinstance(s, Circle) and not s.filled):
            dash = _number(s.width * 6) if isinstance(s, Line) and s.dashed else None
            if pen != (s.width, dash):
                pen = (s.width, dash)
                out.append(f"{_number(s.width)} w [{f'{dash} {dash}' if dash else ''}] 0 d")
        if isinstance(s, Line):
            out.append(f"{_points((s.x1, s.y1))} m {_points((s.x2, s.y2))} l S")
        elif isinstance(s, Circle):
            x, y, r, reach = s.x, s.y, s.r, s.r * ARC
            if s.filled:
                out.append("0 g")
            # Four quarter turns, each a curve to the next point round the circle.
            out += [
                f"{_points((x + r, y))} m",
                f"{_points((x + r, y + reach), (x + reach, y + r), (x, y + r))} c",
                f"{_points((x - reach, y + r), (x - r, y + reach), (x - r, y))} c",
                f"{_points((x - r, y - reach), (x - reach, y - r), (x, y - r))} c",
                f"{_points((x + reach, y - r), (x + r, y - reach), (x + r, y))} c",
                "f" if s.filled else "s",
            ]
        elif isinstance(s, Polygon):
            out.append("0.769 g" if s.shade else "0 g")
            out.append(
                f"{_points(s.points[0])} m "
                + " ".join(f"{_points(point)} l" for point in s.points[1:])
                + " f"
            )
        elif isinstance(s, Text):
            left = s.x - (text_width(s.text, s.size, s.bold) / 2 if s.anchor == "middle" else 0)
            # The page is drawn with y downward, which would set the letters upside
            # down; each line of text is turned the right way up again.
            out.append(
                f"0 g BT /{'F2' if s.bold else 'F1'} {_number(s.size)} Tf "
                f"1 0 0 -1 {_points((left, s.y + 0.35 * s.size))} Tm {_string(s.text)} Tj ET"
            )
        elif isinstance(s, Window):
            # Between q and Q: nothing shows outside the rectangle, and positions are
            # those of the enlarged drawing. Q puts the pen back as it was.
            enlarge = _number(s.scale, 6)
            out += [
                "q",
                f"{_points((s.left, s.top), (s.right - s.left, s.bottom - s.top))} re W n",
                f"{enlarge} 0 0 {enlarge} {_points(s.on_page(0, 0))} cm",
                *_draw(list(s.shapes)),
                "Q",
            ]
    return out


def to_pdf(pages: list, height: float = PAGE_HEIGHT, title: str = "Sundial") -> bytes:
    """Draw each list of shapes on a page of its own, as wide as the sheet and `height` mm tall."""
    box = f"[0 0 {_number(PAGE_WIDTH * POINTS_PER_MM)} {_number(height * POINTS_PER_MM)}]"
    first_page = 6
    kids = " ".join(f"{first_page + 2 * i} 0 R" for i in range(len(pages)))
    title_hex = ("\ufeff" + title).encode("utf-16-be").hex().upper()
    font = "<< /Type /Font /Subtype /Type1 /BaseFont /{} /Encoding /WinAnsiEncoding >>"
    objects = [
        # A viewer that heeds the preference offers to print at actual size.
        "<< /Type /Catalog /Pages 2 0 R /ViewerPreferences << /PrintScaling /None >> >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
        font.format("Helvetica"),
        font.format("Helvetica-Bold"),
        f"<< /Title <{title_hex}> /Producer (gnomon) >>",
    ]
    for i, shapes in enumerate(pages):
        drawing = _page(shapes, height)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox {box} "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
            f"/Contents {first_page + 2 * i + 1} 0 R >>"
        )
        objects.append(f"<< /Length {len(drawing)} >>\nstream\n{drawing}endstream")

    # The second line marks the file as binary for whatever carries it to the printer.
    out = bytearray(b"%PDF-1.6\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("ascii")
    table = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 5 0 R >>\n"
        f"startxref\n{table}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)
