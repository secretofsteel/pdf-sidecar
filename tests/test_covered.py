"""/doc/covered-letters and /doc/without-letters (contract 6)."""

from __future__ import annotations

import json

import pymupdf
import pytest

K = (0, 0, 0)
LEVEL = 64
LINE = "The auditor met Captain Example on board."


def make(root, name, draw=None, *, rotation=0, colour=K, before=None):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    if before:
        before(page)
    page.insert_text((72, 100), LINE, fontsize=12, color=colour)
    page.insert_text((72, 116), "The next line stays as it is.", fontsize=12)
    if draw:
        draw(page, page.search_for("Captain Example")[0])
    page.set_rotation(rotation)
    path = root / name
    doc.save(str(path))
    doc.close()
    return path


def mark(kind, **colours):
    def draw(page, r):
        annot = getattr(page, kind)(r)
        annot.set_colors(**colours)
        annot.update()
    return draw


def ink(page, r):
    y, round_end = (r.y0 + r.y1) / 2, r.height / 2
    annot = page.add_ink_annot([[(r.x0 + round_end - 2, y), (r.x1 - round_end + 2, y)]])
    annot.set_border(width=r.height)
    annot.set_colors(stroke=K)
    annot.update()


def flat_pen(page, r, *, straight):
    """As a printer writes a pen's stroke: one path of short lines, or of curves."""
    shape, y, n = page.new_shape(), (r.y0 + r.y1) / 2, 12
    at = [pymupdf.Point(r.x0 + 6 + (r.width - 12) * k / n, y + (0 if straight else (-1) ** k)) for k in range(n + 1)]
    if straight:
        shape.draw_polyline(at)
    else:
        for a, b in zip(at, at[1:]):
            shape.draw_bezier(a, a + (2, 0), b - (2, 0), b)
    shape.finish(color=K, width=r.height + 2, lineCap=1, lineJoin=1, closePath=False)
    shape.commit()


def one_curve(page, r):
    shape, y = page.new_shape(), (r.y0 + r.y1) / 2
    shape.draw_bezier((r.x0 + 6, y), (r.x0 + 30, y - 1), (r.x1 - 30, y + 1), (r.x1 - 6, y))
    shape.finish(color=K, width=r.height + 2, lineCap=1, closePath=False)
    shape.commit()


def halves(page, r, at=0.5):
    """A letter has two middles, over a point apart: that of its drawing and that of its place in the line."""
    y = r.y0 + r.height * at
    page.draw_rect((r.x0, r.y0, r.x1, y), color=None, fill=K)
    page.draw_rect((r.x0, y, r.x1, r.y1), color=None, fill=K)


def two_in_one(page, r):
    shape = page.new_shape()
    shape.draw_rect(r)
    shape.draw_rect(pymupdf.Rect(300, 600, 320, 610))
    shape.finish(color=K, fill=K)
    shape.commit()


def picture(page, r):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 10))
    pix.clear_with(0)
    page.insert_image(r, pixmap=pix, keep_proportion=False)


COVERS = {
    "box": lambda p, r: p.draw_rect(r, color=K, fill=K),
    "dark grey box": lambda p, r: p.draw_rect(r, color=(.15,) * 3, fill=(.15,) * 3),
    "round box": lambda p, r: p.draw_rect(r + (-3, 0, 3, 0), color=K, fill=K, radius=0.2),
    "two boxes in one drawing": two_in_one,
    "thick line": lambda p, r: p.draw_line((r.x0, (r.y0 + r.y1) / 2), (r.x1, (r.y0 + r.y1) / 2), color=K, width=r.height),
    "marker": mark("add_highlight_annot", stroke=K),
    "square": mark("add_rect_annot", stroke=K, fill=K),
    "pen": ink,
    "picture": picture,
    "ground behind black letters": lambda p, r: p.draw_rect(r, color=K, fill=K, overlay=False),
}
COVERS |= {
    "pen, printed flat": lambda p, r: flat_pen(p, r, straight=True),
    "wavy pen, printed flat": lambda p, r: flat_pen(p, r, straight=False),
    "one curve, printed flat": one_curve,
    "two boxes that meet in the line": halves,
    "two boxes that meet between a letter's two middles": lambda p, r: halves(p, r, at=0.54),
}
HARMLESS = {
    "nothing": None,
    "yellow marker": lambda p, r: p.add_highlight_annot(r),
    "see-through box": lambda p, r: p.draw_rect(r, fill=K, color=None, fill_opacity=.4),
    "navy box": lambda p, r: p.draw_rect(r, color=(0, 0, .5), fill=(0, 0, .5)),
    "white box": lambda p, r: p.draw_rect(r, color=(1, 1, 1), fill=(1, 1, 1)),
    "thin line": lambda p, r: p.draw_line((r.x0, (r.y0 + r.y1) / 2), (r.x1, (r.y0 + r.y1) / 2), color=K, width=1),
    "frame": lambda p, r: p.draw_rect(r, color=K, width=1),
}


def ask(client, path, pages=(0,), level=LEVEL):
    r = client.post("/doc/covered-letters", json={"path": str(path), "pages": list(pages), "level": level})
    assert r.status_code == 200, r.text
    return r.json()["rows"]


def dark(row):
    return [c for line in row["lines"] for word in line for c in word if c["laid"] and c["dark"] >= .97]


def take_out(client, path, rows, pick=dark):
    pages = [{"page": r["page"], "boxes": [c["box"] for c in pick(r)]} for r in rows if pick(r)]
    r = client.post("/doc/without-letters", json={"path": str(path), "pages": pages})
    assert r.status_code == 200, r.text
    return pymupdf.open("pdf", r.content), int(r.headers["X-Pdf-Sidecar-Letters-Left"])


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("how", COVERS)
def test_a_covered_letter_is_found_and_can_be_taken_out(client, root, how, rotation):
    path = make(root, f"cover-{list(COVERS).index(how)}-{rotation}.pdf", COVERS[how], rotation=rotation)
    held = path.read_bytes()
    rows = ask(client, path)
    assert len(dark(rows[0])) == len("CaptainExample"), how
    clean, left = take_out(client, path, rows)
    assert left == 0
    text = clean[0].get_text()
    assert "Captain" not in text and "Example" not in text and b"Captain" not in clean.tobytes(expand=True, deflate=False)
    assert " ".join(text.split()) == "The auditor met on board. The next line stays as it is."
    before = pymupdf.open(str(path))
    assert max(abs(a - b) for a, b in zip(clean[0].get_pixmap().samples, before[0].get_pixmap().samples)) < 64   # drawn as before: the black stays
    before.close()
    assert path.read_bytes() == held


@pytest.mark.parametrize("how", HARMLESS)
def test_what_hides_nothing_dark_isnt_named(client, root, how):
    path = make(root, f"harmless-{list(HARMLESS).index(how)}.pdf", HARMLESS[how])
    assert not dark(ask(client, path)[0])


def test_white_print_on_a_black_ground_draws_no_page(client, root, monkeypatch):
    from sidecar import covered
    path = make(root, "heading.pdf", colour=(1, 1, 1), before=lambda p: p.draw_rect((60, 80, 500, 104), color=K, fill=K))
    monkeypatch.setattr(covered, "_Drawn", lambda *a: pytest.fail("the page was drawn"))
    assert ask(client, path) == [{"page": 0, "laid": [], "lines": []}]


def test_no_text_crosses_the_wire(client, root):
    path = make(root, "no-text.pdf", COVERS["box"])
    said = json.dumps(ask(client, path))
    assert not any(w in said for w in ("Captain", "Example", "auditor"))


def test_the_facts_of_what_lies_there(client, root):
    path = make(root, "facts.pdf", COVERS["box"])
    row = ask(client, path)[0]
    (thing,) = row["laid"]
    assert thing["kind"] == "fill" and thing["solid"] >= .97 and 0 < thing["of_page"] < .01
    assert [len(w) for line in row["lines"] for w in line] == [3, 7, 3, 7, 7, 2, 6]
    assert all(c["letter"] for w in row["lines"][0][:-1] for c in w) and not row["lines"][0][-1][-1]["letter"]


def test_a_box_between_two_dots_is_solid(client, root):
    """Its edges are drawn grey, wherever it begins: that says nothing about how solid it is."""
    for n in range(8):
        path = make(root, f"edge-{n}.pdf", lambda p, r: p.draw_line((r.x0, 97 + n * .07), (r.x1, 97 + n * .07), color=K, width=8.2))
        row = ask(client, path)[0]
        assert [t["solid"] for t in row["laid"]] == [1.0], n


def test_a_slanted_word_over_the_text_is_not_solid(client, root):
    def example(page, _r):
        at = pymupdf.Point(60, 300)
        shape = page.new_shape()
        for x in (0, 60, 120):
            shape.draw_polyline([at + (x, 0), at + (x + 200, -260), at + (x + 230, -260), at + (x + 30, 0), at + (x, 0)])
        shape.finish(color=None, fill=K)
        shape.commit()
    row = ask(client, make(root, "slanted.pdf", example))[0]
    assert all(t["solid"] < .7 for t in row["laid"])


def test_a_word_in_a_form_field_goes_too(client, root):
    def field(page, r):
        w = pymupdf.Widget()
        w.field_name, w.field_type, w.field_value, w.rect = "master", pymupdf.PDF_WIDGET_TYPE_TEXT, "Hidden", pymupdf.Rect(72, 200, 172, 216)
        page.add_widget(w)
        annot = page.add_rect_annot(w.rect)
        annot.set_colors(stroke=K, fill=K)
        annot.update()
    path = make(root, "field.pdf", field)
    rows = ask(client, path)
    assert len(dark(rows[0])) == len("Hidden")
    clean, left = take_out(client, path, rows)
    assert left == 0 and " ".join(clean[0].get_text().split()) == f"{LINE} The next line stays as it is."


@pytest.mark.parametrize("a_tag_for_each_word", [True, False])
def test_a_tags_own_text_is_not_called_gone(client, root, a_tag_for_each_word):
    """Word processors write a word twice: as letters, and as the text of the tag around them.  A tag over several words stays when its letters
    go; the service must not say that nothing is left."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 400), "The master is ", fontsize=11)
    parts = [("Captain ", 180), ("Example", 221)] if a_tag_for_each_word else [("Captain Example", 180)]
    stream = "".join(f"/Span <</ActualText ({t})>> BDC BT /helv 11 Tf 1 0 0 1 {x} 442 Tm ({t}) Tj ET EMC\n" for t, x in parts)
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, stream.encode())
    doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{c} 0 R" for c in [*page.get_contents(), xref]) + "]")
    doc[0].draw_rect((178, 388, 270, 404), color=K, fill=K)
    path = root / f"tag-{a_tag_for_each_word}.pdf"
    doc.save(str(path))
    rows = ask(client, path)
    assert len(dark(rows[0])) >= 14
    clean, left = take_out(client, path, rows)
    text = clean[0].get_text()
    assert (left == 0) == ("Captain" not in text and "Example" not in text)
    assert left == 0 if a_tag_for_each_word else left > 0


def test_a_word_that_also_stands_elsewhere_may_stay_there(client, root):
    path = make(root, "twice.pdf", lambda p, r: (p.insert_text((72, 300), "Captain Example signed.", fontsize=12), COVERS["box"](p, r)))
    clean, left = take_out(client, path, ask(client, path))
    assert left == 0 and clean[0].get_text().count("Captain Example") == 1


def test_a_plan_of_three_metres_is_drawn_within_bounds(client, root, monkeypatch):
    from sidecar import covered
    sizes, real = [], covered._Drawn

    class Seen(real):
        def __init__(self, *a):
            super().__init__(*a)
            sizes.append(self.width * self.height)
    monkeypatch.setattr(covered, "_Drawn", Seen)
    doc = pymupdf.open()
    page = doc.new_page(width=8504, height=2835)
    page.insert_text((72, 100), LINE, fontsize=12)
    page.draw_rect(page.search_for("Captain Example")[0], color=K, fill=K)
    page.insert_text((8000, 2700), "Hidden", fontsize=12)
    page.draw_rect(page.search_for("Hidden")[0], color=K, fill=K)
    path = root / "plan.pdf"
    doc.save(str(path))
    rows = ask(client, path)
    assert sizes and sizes[0] <= covered.PIXELS * 1.01 and len(dark(rows[0])) == len("CaptainExampleHidden")


def test_the_marks_own_note_goes(client, root):
    def marker(page, r):
        annot = page.add_highlight_annot(r)
        annot.set_colors(stroke=K)
        annot.set_info(content="Captain Example")
        annot.update()
    path = make(root, "note.pdf", marker)
    clean, _ = take_out(client, path, ask(client, path))
    assert [a.info["content"] for a in clean[0].annots()] == [""]


def test_a_page_that_fails_is_a_row_of_its_own(client, root):
    path = make(root, "short.pdf", COVERS["box"])
    rows = ask(client, path, pages=[0, 7])
    assert dark(rows[0]) and rows[1]["page"] == 7 and "error" in rows[1]


@pytest.mark.parametrize("body, status", [
    ({"pages": [], "level": 64}, 422), ({"pages": [0], "level": 256}, 422), ({"pages": [0]}, 422), ({"pages": list(range(33)), "level": 64}, 422),
])
def test_a_wrong_question_is_refused(client, root, body, status):
    path = make(root, "wrong.pdf")
    assert client.post("/doc/covered-letters", json={"path": str(path), **body}).status_code == status


def test_a_wrong_order_is_refused(client, root):
    path = make(root, "wrong2.pdf")
    box = [1, 2, 3, 4]
    for pages, status in (([], 422), ([{"page": 0, "boxes": []}], 422), ([{"page": 0, "boxes": [[1, 2, 3]]}], 422),
                          ([{"page": 0, "boxes": [box]}, {"page": 0, "boxes": [box]}], 422), ([{"page": 9, "boxes": [box]}], 400)):
        assert client.post("/doc/without-letters", json={"path": str(path), "pages": pages}).status_code == status, pages


def test_both_stay_inside_the_allowed_folders(client, tmp_path_factory):
    outside = make(tmp_path_factory.mktemp("outside"), "x.pdf", COVERS["box"])
    assert client.post("/doc/covered-letters", json={"path": str(outside), "pages": [0], "level": 64}).status_code == 403
    assert client.post("/doc/without-letters", json={"path": str(outside), "pages": [{"page": 0, "boxes": [[1, 2, 3, 4]]}]}).status_code == 403


def test_a_scan_with_its_text_is_not_drawn(client, root, monkeypatch):
    """The page is one picture over the text a reader put there, so nothing that could hide a letter lies there."""
    from sidecar import covered

    def scan(page, _r):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 140))
        pix.clear_with(255)
        pix.set_rect(pymupdf.IRect(10, 10, 60, 50), K)
        page.insert_image(page.rect, pixmap=pix)
    path = make(root, "scan.pdf", scan)
    monkeypatch.setattr(covered, "_Drawn", lambda *a: pytest.fail("the page was drawn"))
    assert ask(client, path) == [{"page": 0, "laid": [], "lines": []}]


def test_a_light_picture_measures_no_letter(client, root, monkeypatch):
    from sidecar import covered

    def light(page, r):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 10))
        pix.clear_with(200)
        page.insert_image(r, pixmap=pix, keep_proportion=False)
    path = make(root, "light.pdf", light)
    monkeypatch.setattr(covered, "_lines", lambda page: pytest.fail("the letters were measured"))
    assert ask(client, path) == [{"page": 0, "laid": [], "lines": []}]
