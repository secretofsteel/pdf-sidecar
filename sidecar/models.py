"""Request models.

Validation here is the 422 half of the fault taxonomy: anything the engine
would mis-handle is refused before it reaches MuPDF, loudly, as a contract
fault rather than as a mystery 500 or — worse — a wrong answer.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# The client windows every multi-page request at 32 (SIDECAR_PAGE_WINDOW), and
# /doc/page-data's contract caps it explicitly.  Enforcing it server-side too
# makes an unbounded, minutes-long worker hold structurally impossible rather
# than merely conventional.
MAX_PAGES_PER_REQUEST = 32

# Negative indices are refused because pymupdf accepts them and wraps
# Python-style: doc[-1] silently returns the LAST page.  A client bug would
# then get a confident wrong answer instead of an error.
PageIndex = Annotated[int, Field(ge=0)]


class _Body(BaseModel):
    # Reject unknown fields: a caller sending a kwarg this contract does not
    # define has diverged from it, and silently ignoring the field is how a
    # contract drifts.
    model_config = ConfigDict(extra="forbid")


class DocBody(_Body):
    path: str = Field(min_length=1)


class PageBody(DocBody):
    page: PageIndex


class PagesBody(DocBody):
    pages: list[PageIndex] = Field(min_length=1, max_length=MAX_PAGES_PER_REQUEST)


class SearchBody(DocBody):
    needles: list[str] = Field(min_length=1)
    page_order: list[PageIndex] = Field(min_length=1, max_length=MAX_PAGES_PER_REQUEST)
    quads: bool = True


class PageDataBody(DocBody):
    pages: list[PageIndex] = Field(min_length=1, max_length=MAX_PAGES_PER_REQUEST)
    parts: list[
        Literal[
            "text", "blocks", "dict_blocks", "tables",
            "clusters", "drawings", "images", "scan",
        ]
    ] = Field(min_length=1)


class PageWordsOcrBody(PageBody):
    """`/doc/page-words-ocr` — Tesseract words for one page.

    Both extra fields are bounded at the FIELD, which is what keeps their 422
    detail field-shaped rather than model-level:

    * `dpi` — OCR renders the page to a bitmap first, so this is an allocation
      knob, not a quality knob. 1200 dpi on an A4 page is a 1.75 GB pixmap
      inside a worker that holds the GIL for the whole call.
    * `language` — a Literal rather than a free string because MuPDF answers a
      mistyped language code and a MISSING traineddata file with the same
      `FzErrorLibrary code=3`. A typo would be indistinguishable from a broken
      deployment, so only the file this service ships with is accepted.
    """

    dpi: int = Field(ge=72, le=600)
    language: Literal["eng"]


class CoveredLettersBody(PagesBody):
    # A dot is dark when none of its three colours is over this.
    level: int = Field(ge=0, le=255)


class LettersOnPage(_Body):
    page: PageIndex
    boxes: list[Annotated[list[float], Field(min_length=4, max_length=4)]] = Field(min_length=1)


class WithoutLettersBody(DocBody):
    pages: list[LettersOnPage] = Field(min_length=1)

    @model_validator(mode="after")
    def _each_page_once(self) -> "WithoutLettersBody":
        if len({p.page for p in self.pages}) != len(self.pages):
            raise ValueError("a page is named twice")
        return self


class RenderBody(PageBody):
    clip: list[float] | None = Field(default=None, min_length=4, max_length=4)
    matrix: list[float] | None = Field(default=None, min_length=6, max_length=6)
    dpi: int | None = Field(default=None, gt=0)


class ToMarkdownBody(DocBody):
    """The eight kwargs the app passes today, typed and required.

    Strictness is not hygiene here: pymupdf4llm 0.2.9 SWALLOWS an unknown kwarg
    with only a stdout warning and returns silently different markdown, so a
    typo on the caller's side would otherwise be invisible.
    """

    write_images: bool
    image_path: str
    image_format: str
    dpi: int = Field(gt=0)
    image_size_limit: float
    force_text: bool
    table_strategy: str
    page_separators: bool


class Annotation(_Body):
    page: PageIndex
    # Flat 8 floats per quad, in ul, ur, ll, lr order.  Reconstructed as four
    # point pairs — pymupdf.Quad rejects a flat sequence of 8.
    quads: list[Annotated[list[float], Field(min_length=8, max_length=8)]] | None = None
    rects: list[Annotated[list[float], Field(min_length=4, max_length=4)]] | None = None
    color: Annotated[list[float], Field(min_length=3, max_length=3)] = [1.0, 0.92, 0.23]
    opacity: float = Field(default=0.4, ge=0.0, le=1.0)
    # Contract 4: "highlight" (the default, every existing caller) or "frame" — a rectangle outline
    # with no fill, for marking a picture's box without tinting it. A frame takes rects only.
    style: Literal["highlight", "frame"] = "highlight"
    width: float = Field(default=1.5, gt=0.0, le=20.0)


class PageRange(_Body):
    """An inclusive, 0-based window of SOURCE pages to excerpt.

    A nested model rather than two flat fields, so ``extra='forbid'`` reaches
    inside it: a caller sending ``{"start": 3, "stop": 5}`` is refused rather
    than silently served the single page 3.
    """

    start: PageIndex
    end: PageIndex

    @model_validator(mode="after")
    def _window_is_well_formed(self) -> "PageRange":
        """The two rules that need only start and end, so they live here.

        Both are cross-field and therefore model-level; they report under
        ``"page_range: Value error, ..."`` while the `ge=0` field rule reports
        under ``"page_range.start: ..."``. That is the shape, not a bug to
        chase into a field validator — the status and the ``contract`` slug
        are what a caller branches on.
        """
        if self.start > self.end:
            raise ValueError(f"start {self.start} is after end {self.end}")
        if self.end - self.start + 1 > MAX_PAGES_PER_REQUEST:
            raise ValueError(
                f"{self.end - self.start + 1} pages requested, at most "
                f"{MAX_PAGES_PER_REQUEST} per request"
            )
        return self


class AnnotateBody(DocBody):
    # An EMPTY list is legal and must stay so: the caller re-saves the document
    # unconditionally after annotating, so every request whose anchors all
    # failed to resolve arrives here with nothing to highlight and still
    # expects a valid PDF back. Refusing it would turn "we could not locate
    # that citation" into a service error.
    annotations: list[Annotation]
    garbage: int = 3
    deflate: bool = True
    # Absent = the whole document, which is what every caller sent before
    # contract 2 and what a document with optional-content layers still sends.
    page_range: PageRange | None = None

    @model_validator(mode="after")
    def _annotations_are_inside_the_window(self) -> "AnnotateBody":
        """The third request-decidable rule — here because it needs both fields.

        Its detail reads ``": Value error, <message>"`` with an empty field
        path, being a rule about the body rather than about one field of it.

        The FOURTH rule, ``end < page_count``, is not decidable here at all:
        pydantic never opens the document, and ``insert_pdf`` does not refuse
        a past-the-end range — it CLAMPS, so ``8..12`` on a ten-page document
        would come back as one plausible page with nothing anywhere reporting
        a problem. That one lives in ``engine.annotate``.
        """
        window = self.page_range
        if window is None:
            return self
        for item in self.annotations:
            if not window.start <= item.page <= window.end:
                raise ValueError(
                    f"page_range: annotation page {item.page} is outside "
                    f"{window.start}..{window.end}"
                )
        return self
