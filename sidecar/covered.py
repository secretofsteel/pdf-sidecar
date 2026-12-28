"""Letters that a page still holds and nobody can see, because something dark lies on them (contract 6).

A PDF keeps its text layer when somebody paints over it: the page shows a black box, and every text call still gives the words
out.  Two calls live here:

* ``covered_letters`` says, for each page, which letters stand in a dark place and what was laid there.  Facts only: how dark
  the place is, how solid the thing is, how much of the page it takes.  **No text crosses the wire**, only places.  What counts as
  blacked out is the caller's to decide.
* ``without_letters`` answers a copy of the document without the letters at the places the caller names.  Nothing else on the
  page is drawn differently, and the file itself is never written.

Both are called with ``handles.FITZ_LOCK`` held, like everything in ``engine``.
"""

from __future__ import annotations

import logging
from typing import Any

import pymupdf

from .errors import DocumentFault, fault_detail

LOGGER = logging.getLogger("sidecar")

DPI = 144
# A rule of a table is no cover.  Points.
THINNEST = 3.0
# A place, or a thing's box, is a dark one from here on.  How dark it has to be to count as covered is the caller's to say.
HALF = 0.5
# Marks that can hide what is under them; a link, a text note or a form field can't.
MARKS = {
    pymupdf.PDF_ANNOT_FREE_TEXT, pymupdf.PDF_ANNOT_LINE, pymupdf.PDF_ANNOT_SQUARE, pymupdf.PDF_ANNOT_CIRCLE,
    pymupdf.PDF_ANNOT_POLYGON, pymupdf.PDF_ANNOT_POLY_LINE, pymupdf.PDF_ANNOT_HIGHLIGHT, pymupdf.PDF_ANNOT_UNDERLINE,
    pymupdf.PDF_ANNOT_SQUIGGLY, pymupdf.PDF_ANNOT_STRIKE_OUT, pymupdf.PDF_ANNOT_REDACT, pymupdf.PDF_ANNOT_STAMP,
    pymupdf.PDF_ANNOT_INK,
}
_LAST = 10**9          # a mark is drawn after the whole page


def _inside(box, x: float, y: float) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _laid(page: pymupdf.Page, level: int) -> list[tuple[int, str, tuple[float, float, float, float]]]:
    """What is laid on the page and could hide a letter: (place in the drawing order, kind, box).  Cheap: nothing is drawn."""
    out: list[tuple[int, str, tuple]] = [
        (_LAST, "mark", tuple(a.rect)) for a in (page.annots() or ()) if a.type[0] in MARKS
    ]
    dark = level / 255.0
    for d in page.get_cdrawings():
        seq, fill, line = d.get("seqno", 0), d.get("fill"), d.get("color")
        if fill is not None and max(fill) <= dark:
            boxes = [tuple(d["rect"])]
            if len(d["items"]) > 1:       # one drawing can hold many boxes
                for it in d["items"]:
                    if it[0] == "re":
                        boxes.append(tuple(it[1]))
                    elif it[0] == "qu":
                        boxes.append(tuple(pymupdf.Quad(it[1]).rect))
            out += [(seq, "fill", b) for b in dict.fromkeys(boxes) if min(b[2] - b[0], b[3] - b[1]) >= THINNEST]
        width = d.get("width") or 0.0
        if line is not None and max(line) <= dark and width >= THINNEST:
            h = width / 2
            for it in d["items"]:
                if it[0] != "l":
                    continue
                (x0, y0), (x1, y1) = it[1], it[2]
                x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
                if y1 - y0 < 0.5:
                    y0, y1 = y0 - h, y1 + h
                elif x1 - x0 < 0.5:
                    x0, x1 = x0 - h, x1 + h
                out.append((seq, "line", (x0, y0, x1, y1)))
    if page.get_images():
        # A picture over more than half of the page is a scan or a title page's photo; to find that out by drawing it takes half a second.
        area = abs(page.rect.get_area())
        out += [
            (i, "image", tuple(b)) for i, (kind, b) in enumerate(page.get_bboxlog())
            if kind in ("fill-image", "fill-imgmask") and min(b[2] - b[0], b[3] - b[1]) >= THINNEST
            and (b[2] - b[0]) * (b[3] - b[1]) <= HALF * area
        ]
    return out


class _Drawn:
    """The page as it is seen, and how much of a place on it is dark."""

    def __init__(self, page: pymupdf.Page, level: int, clip: pymupdf.Rect) -> None:
        self._turn = page.rotation_matrix          # text and drawings stand in the unrotated page, the picture doesn't
        self._zoom = DPI / 72
        pix = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csRGB, alpha=False, clip=(clip * self._turn).normalize())
        self._x, self._y, self.width, self.height = pix.x, pix.y, pix.width, pix.height
        self._stride = pix.stride
        # A dot is dark when all its three colours are: 1 for each colour that is.
        self._dots = pix.samples.translate(bytes(1 if v <= level else 0 for v in range(256)))

    def share(self, box) -> float:
        r = (pymupdf.Rect(box) * self._turn).normalize()
        z = self._zoom
        x0, x1 = round(r.x0 * z) - self._x, round(r.x1 * z) - self._x
        y0, y1 = round(r.y0 * z) - self._y, round(r.y1 * z) - self._y
        x0, y0 = min(max(x0, 0), self.width - 1), min(max(y0, 0), self.height - 1)
        x1, y1 = min(max(x1, x0 + 1), self.width), min(max(y1, y0 + 1), self.height)
        dark, rows = 0, range(y0, y1, max(1, (y1 - y0) // 100))       # of a large box, a hundred lines are enough
        for y in rows:
            line = self._dots[y * self._stride + x0 * 3:y * self._stride + x1 * 3]
            red, green, blue = (int.from_bytes(line[n::3], "little") for n in range(3))
            dark += (red & green & blue).bit_count()
        return dark / (len(rows) * (x1 - x0))


def _drawn_letters(page: pymupdf.Page, level: int) -> list[tuple[float, float, int, bool]]:
    """The letters as they are drawn: centre, place in the drawing order, and whether the letter itself is dark."""
    out = []
    for span in page.get_texttrace():
        colour = span.get("color")
        dark = bool(colour) and max(_rgb(colour)) * 255 <= level
        for ch in span["chars"]:
            b = ch[3]
            if ch[0] > 32:
                out.append(((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, span["seqno"], dark))
    return out


def _hides(seq: int, kind: str, letter: tuple[float, float, int, bool]) -> bool:
    """Can this thing hide that letter?  When it was drawn later; or when a dark letter stands on a dark shape."""
    return seq > letter[2] or (letter[3] and kind != "image")


def _rgb(colour) -> tuple[float, ...]:
    if len(colour) == 4:
        c, m, y, k = colour
        return tuple((1 - v) * (1 - k) for v in (c, m, y))
    return tuple(colour)


def _nearest(grid, x: float, y: float) -> tuple[float, float, int, bool] | None:
    near = [
        (abs(c[0] - x) + abs(c[1] - y), c)
        for i in (-1, 0, 1) for j in (-1, 0, 1)
        for c in grid.get((int(x // 6) + i, int(y // 6) + j), ())
    ]
    return min(near)[1] if near else None


def _lines(page: pymupdf.Page):
    """The text's lines, each a list of words, each a list of characters: runs without a blank.  Not MuPDF's word boxes: the
    box of a slanted word holds half the page."""
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            words: list[list[dict]] = [[]]
            for span in line["spans"]:
                for ch in span["chars"]:
                    if ch["c"].strip():
                        words[-1].append(ch)
                    elif words[-1]:
                        words.append([])
            yield line["dir"], [w for w in words if w]


def _page_row(page: pymupdf.Page, level: int) -> dict[str, Any]:
    empty: dict[str, Any] = {"laid": [], "lines": []}
    laid = _laid(page, level)
    if not laid:
        return empty
    # Nearly every page ends here or above, and nothing was drawn: a logo or the dark ground of a table's heading hides nothing.
    letters = _drawn_letters(page, level)
    laid = [t for t in laid if any(_inside(t[2], c[0], c[1]) and _hides(t[0], t[1], c) for c in letters)]
    if not laid:
        return empty
    bounds = page.rect * page.derotation_matrix
    bounds.normalize()
    clip = pymupdf.Rect()
    for _, _, box in laid:
        clip |= pymupdf.Rect(box)
    clip = (clip + (-2, -2, 2, 2)) & bounds
    if clip.is_empty:
        return empty
    drawn, area = _Drawn(page, level, clip), abs(bounds.get_area()) or 1.0
    # What is mostly paper goes before any letter is measured.  Only a mark may be thin in a large box: a pen's line.
    # Without the outermost half point: a box's edge falls between two dots and is drawn grey, a tenth of a low box.
    solid = {t: drawn.share((t[2][0] + 0.5, t[2][1] + 0.5, t[2][2] - 0.5, t[2][3] - 0.5)) for t in laid}
    laid = [t for t in laid if t[1] == "mark" or solid[t] >= HALF]
    if not laid:
        return empty
    grid: dict[tuple[int, int], list] = {}
    for c in letters:
        grid.setdefault((int(c[0] // 6), int(c[1] // 6)), []).append(c)
    lines = []
    for (dx, _dy), words in _lines(page):
        row, any_covered = [], False
        for word in words:
            chars = []
            for ch in word:
                x0, y0, x1, y1 = ch["bbox"]
                w, h = x1 - x0, y1 - y0
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                over: list[int] = []
                share = 0.0
                if any(_inside(b, cx, cy) for _, _, b in laid):
                    # The whole place across the line, side bearings and all: a printed letter always leaves light there.
                    place = (x0, y0 + 0.2 * h, x1, y1 - 0.2 * h) if abs(dx) > 0.7 else (x0 + 0.2 * w, y0, x1 - 0.2 * w, y1)
                    share = drawn.share(place)
                    if share > HALF:
                        at = _nearest(grid, cx, cy)
                        over = [
                            n for n, (seq, kind, b) in enumerate(laid)
                            if _inside(b, cx, cy) and at is not None and _hides(seq, kind, at)
                        ]
                any_covered = any_covered or bool(over)
                chars.append({"box": [x0, y0, x1, y1], "letter": ch["c"].isalnum(), "dark": round(share, 3), "laid": over})
            row.append(chars)
        if any_covered:
            lines.append(row)
    if not lines:
        return empty
    return {
        "laid": [
            {"kind": kind, "box": list(b), "solid": round(solid[seq, kind, b], 3),
             "of_page": round(max(0.0, (b[2] - b[0]) * (b[3] - b[1])) / area, 3)}
            for seq, kind, b in laid
        ],
        "lines": lines,
    }


def covered_letters(doc: pymupdf.Document, pages: list[int], level: int) -> list[dict[str, Any]]:
    """One row per requested page, in request order.  A page that fails is an error row, as in ``/doc/text-pages``."""
    rows: list[dict[str, Any]] = []
    for pno in pages:
        try:
            page = doc[pno]
            rows.append({"page": pno, **_page_row(page, level)})
        except Exception as exc:
            rows.append({"page": pno, "error": fault_detail(exc)})
    return rows


# ------------------------------------------------------------ /doc/without-letters


def _spot(box) -> pymupdf.Rect:
    """The middle of a letter's place.  MuPDF takes every character that a redaction touches, so the whole place would take a
    neighbour with it."""
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    w, h = max(0.2, (box[2] - box[0]) * 0.1), max(0.2, (box[3] - box[1]) * 0.1)
    return pymupdf.Rect(x - w, y - h, x + w, y + h)


def _take_out(page: pymupdf.Page, boxes: list[list[float]]) -> int:
    """Takes the letters out and answers how many are still there."""
    for box in boxes:
        page.add_redact_annot(_spot(box), fill=False, cross_out=False)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE, text=pymupdf.PDF_REDACT_TEXT_REMOVE
    )
    centres = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in boxes]
    held = [
        ch["bbox"] for _, words in _lines(page) for word in words for ch in word
    ]
    return sum(any(abs((b[0] + b[2]) / 2 - x) < 0.3 and abs((b[1] + b[3]) / 2 - y) < 0.3 for b in held) for x, y in centres)


def without_letters(path: str, wanted: dict[int, list[list[float]]]) -> tuple[bytes, int]:
    """A copy of the document without the letters at the places named, and how many of them it still gives out (0, or the
    caller mustn't use it).  On a private handle.

    A mark's own note goes too: some programs keep the marked words in it.  Letters that stand in a form field or a text box are
    no part of the page's content; when some are left, the document's marks and fields become part of the page and the letters
    are taken out once more."""
    try:
        doc = pymupdf.open(path)
    except Exception as exc:
        raise DocumentFault(fault_detail(exc)) from exc
    try:
        try:
            left = 0
            for pno, boxes in wanted.items():
                page = doc[pno]
                for annot in page.annots() or ():
                    if any(annot.rect.contains(_spot(b)) for b in boxes):
                        for key in ("Contents", "RC"):
                            doc.xref_set_key(annot.xref, key, "null")
                left += _take_out(page, boxes)
            if left:
                doc.bake()
                held = doc.tobytes()          # opened anew: the open pages don't know yet that the fields are theirs
                doc.close()
                doc = pymupdf.open("pdf", held)
                left = sum(_take_out(doc[pno], boxes) for pno, boxes in wanted.items())
            return doc.tobytes(garbage=3, deflate=True), left
        except DocumentFault:
            raise
        except Exception as exc:
            raise DocumentFault(fault_detail(exc)) from exc
    finally:
        doc.close()
