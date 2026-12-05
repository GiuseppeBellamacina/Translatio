"""Lettering of translated manga regions: each text fitted, centred, in its bubble's room.

The font is Comic Neue Bold (SIL OFL 1.1, app/data/fonts). The size starts from the original
letters (box area / characters) and shrinks until the text fits. In a bubble the text can take
any rectangle inscribed in the bubble's oval: wide and low for a few long lines, narrow and tall
for many short ones; the one where it comes out largest wins. Long words can be hyphenated in
the target language (soft hyphens: MuPDF breaks there only when a line needs it). Text over the
art gets a white outline so it reads on any background.
"""

import functools
import html
import math
import re
from pathlib import Path

import pymupdf
import pyphen

FONTS = Path(__file__).resolve().parents[2] / "data" / "fonts"
INSET = 0.72  # share of a bubble's box inside its oval: a little under 1/sqrt(2), for margins
OVAL = 0.94  # the oval's axes over the bubble box's: room for the outline and a margin
ANGLES = (45, 38, 52, 30, 60)  # degrees: rectangles inscribed in the oval, balanced first
SIZES = (9.0, 36.0)  # px: the font size range (below 9 only when nothing else fits)
OUTLINE = 1.5  # px of white around text over the art
GAIN = 1.03  # a later candidate must letter at least 3% larger to be preferred
HYPHEN_GAIN = 1.15  # hyphenation reads worse: only for text at least 15% larger
MIN_WORD = 8  # letters: shorter words are never hyphenated
CSS = (
    "@font-face {font-family: comic; src: url(ComicNeue-Bold.ttf);}"
    "p {font-family: comic; text-align: center; margin: 0; line-height: 1.1;}"
)
_ARCHIVE = pymupdf.Archive(str(FONTS))
_WORD = re.compile(r"[^\W\d_]+")  # letters only: punctuation never ends up on a line of its own
# target languages (as the run names them) → hyphenation dictionaries (pyphen)
_HYPHENATION = {
    "italian": "it_IT", "english": "en_US", "french": "fr", "german": "de_DE", "spanish": "es",
    "portuguese": "pt_PT", "brazilian portuguese": "pt_BR", "dutch": "nl_NL", "polish": "pl_PL",
    "russian": "ru_RU", "czech": "cs_CZ", "swedish": "sv", "danish": "da_DK", "norwegian": "nb_NO",
    "romanian": "ro_RO", "hungarian": "hu_HU", "croatian": "hr_HR", "slovenian": "sl_SI",
    "catalan": "ca", "ukrainian": "uk_UA", "greek": "el_GR", "finnish": "fi_FI",
}  # fmt: skip


def room(region: dict) -> pymupdf.Rect:
    """The default room: in a bubble, its inscribed width over the height of the inscribed
    area and the original text box; otherwise the text box, with a small margin."""
    box = pymupdf.Rect(region["box"])
    if not region.get("bubble"):
        return box + (-4, -4, 4, 4)
    bubble = pymupdf.Rect(region["bubble"])
    dx, dy = bubble.width * (1 - INSET) / 2, bubble.height * (1 - INSET) / 2
    inner = bubble + (dx, dy, -dx, -dy)
    # an oval narrows towards its top and bottom: the width stays the inscribed one
    return pymupdf.Rect(inner.x0, min(inner.y0, box.y0), inner.x1, max(inner.y1, box.y1)) & bubble


def rooms(region: dict) -> list[pymupdf.Rect]:
    """Where the translation may go, the default room first; in a bubble, also rectangles
    inscribed in its oval at several proportions, centred on the bubble."""
    default = room(region)
    if not region.get("bubble"):
        return [default]
    bubble = pymupdf.Rect(region["bubble"])
    a, b = bubble.width * OVAL / 2, bubble.height * OVAL / 2
    centre = (bubble.tl + bubble.br) / 2
    found = [default]
    for angle in ANGLES:
        half_w, half_h = a * math.cos(math.radians(angle)), b * math.sin(math.radians(angle))
        found.append(
            pymupdf.Rect(centre.x - half_w, centre.y - half_h, centre.x + half_w, centre.y + half_h)
        )
    return found


def font_size(region: dict) -> float:
    """About the original letters' size: the box's area shared by its characters."""
    box = pymupdf.Rect(region["box"])
    size = 1.2 * (box.get_area() / max(len(region["text"]), 1)) ** 0.5
    return min(max(size, SIZES[0]), SIZES[1])


def _lettering(region: dict, text: str) -> str:
    letters = [c for c in region["text"] if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) > len(letters) / 2:
        return text.upper()  # all-caps lettering (a local OCR may read it in mixed case)
    return text


@functools.cache
def _dictionary(language: str | None) -> pyphen.Pyphen | None:
    code = _HYPHENATION.get((language or "").strip().lower())
    return pyphen.Pyphen(lang=code, left=3, right=3) if code else None


def hyphenate(text: str, language: str | None) -> str:
    """``text`` with soft hyphens in its long words, where ``language`` breaks them."""
    dictionary = _dictionary(language)
    if dictionary is None:
        return text
    return " ".join(
        (
            dictionary.inserted(word, hyphen="­")
            if sum(c.isalpha() for c in word) >= MIN_WORD
            # a word with its punctuation: the dictionary splits only the letters
            else word
        )
        for word in text.split(" ")
    )


def _body(size: float, text: str) -> str:
    return f'<p style="font-size:{size:.1f}px">{html.escape(text)}</p>'


def _measure(rect: pymupdf.Rect, body: str, scale_low: float) -> tuple[float, float]:
    """(height left, scale) once ``body`` fits ``rect`` shrunk at most to ``scale_low``;
    the height is -1 when it does not fit."""
    scratch = pymupdf.open()
    probe = scratch.new_page(width=rect.x1 + 1, height=rect.y1 + 1)
    return probe.insert_htmlbox(rect, body, css=CSS, archive=_ARCHIVE, scale_low=scale_low)


def _layout(region: dict, text: str, language: str | None) -> tuple[pymupdf.Rect, str, float]:
    """The room, the text (hyphenated or not) and the scale where it letters largest."""
    size = font_size(region)
    texts = [text]
    if (hyphenated := hyphenate(text, language)) != text:
        texts.append(hyphenated)
    best: tuple[pymupdf.Rect, str, float] | None = None
    for candidate in texts:
        gain = GAIN if candidate is text else HYPHEN_GAIN
        for rect in rooms(region):
            _, scale = _measure(rect, _body(size, candidate), 0)
            if best is None or scale > best[2] * gain:
                best = (rect, candidate, scale)
    assert best is not None
    return best


def fits(region: dict, text: str, language: str | None = None) -> bool:
    """Whether ``text`` fits the region's room at the smallest readable size."""
    _, _, scale = _layout(region, _lettering(region, text), language)
    return font_size(region) * scale >= SIZES[0] - 0.05


def letter(page: pymupdf.Page, region: dict, text: str, language: str | None = None) -> None:
    """Write ``text`` for ``region`` on ``page``, fitted and centred in the best room: shrunk
    down to the smallest readable size, and further only when it still does not fit.
    ``language``: the target language, for hyphenation."""
    rect, text, scale = _layout(region, _lettering(region, text), language)
    body = _body(font_size(region), text)
    scale_low = max(scale - 0.005, 0)  # what the measure found, with a hair of slack
    spare, _ = _measure(rect, body, scale_low)  # the unused height centres it
    rect += (0, max(spare, 0) / 2, 0, max(spare, 0) / 2)
    if not region.get("bubble"):
        halo = body.replace("<p ", '<p class="halo" ')
        css = CSS + "p.halo {color: white;}"
        for dx, dy in ((-1, -1), (-1, 1), (1, -1), (1, 1), (-1, 0), (1, 0), (0, -1), (0, 1)):
            shift = (dx * OUTLINE, dy * OUTLINE, dx * OUTLINE, dy * OUTLINE)
            page.insert_htmlbox(rect + shift, halo, css=css, archive=_ARCHIVE, scale_low=scale_low)
    page.insert_htmlbox(rect, body, css=CSS, archive=_ARCHIVE, scale_low=scale_low)
