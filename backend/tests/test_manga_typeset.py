"""Lettering of translated manga regions."""

import pymupdf

from app.services.manga.typeset import _layout, fits, font_size, hyphenate, letter, room, rooms

SOFT = "\u00ad"
BUBBLE = [100, 100, 300, 260]
IN_BUBBLE = {"box": [150, 150, 250, 210], "bubble": BUBBLE, "text": "CIAO A TUTTI"}
OVER_ART = {"box": [400, 400, 500, 440], "bubble": None, "text": "Intanto, alla stazione..."}


def test_room_is_inside_the_bubble_or_around_the_text():
    inside = room(IN_BUBBLE)
    assert pymupdf.Rect(BUBBLE).contains(inside) and inside.contains(IN_BUBBLE["box"])
    assert inside.width < pymupdf.Rect(BUBBLE).width * 0.8  # the oval's inscribed width
    assert room(OVER_ART) == pymupdf.Rect(396, 396, 504, 444)


def test_letter_is_fitted_centred_and_keeps_the_case():
    page = pymupdf.open().new_page(width=600, height=600)
    letter(page, IN_BUBBLE, "Hello everyone, how are you doing today?")
    words = page.get_text("words")
    assert " ".join(w[4] for w in words) == "HELLO EVERYONE, HOW ARE YOU DOING TODAY?"
    text = pymupdf.Rect(words[0][:4])
    for w in words[1:]:
        text |= pymupdf.Rect(w[:4])
    area = room(IN_BUBBLE)
    assert area.contains(text)
    assert abs((text.y0 + text.y1) / 2 - (area.y0 + area.y1) / 2) < 6  # centred

    page = pymupdf.open().new_page(width=600, height=600)
    letter(page, OVER_ART, "Meanwhile, at the station...")
    words = [w[4] for w in page.get_text("words")]
    assert words.count("Meanwhile,") == 9  # 8 white copies for the outline, then the text


def test_fits_and_the_readable_minimum():
    small = {"box": [100, 100, 160, 120], "bubble": None, "text": "OK"}
    assert fits(small, "Ok") and not fits(small, "This is far too long for so small a box " * 3)
    page = pymupdf.open().new_page(width=600, height=600)
    letter(page, small, "This is far too long for so small a box " * 3)  # still inside its room
    words = page.get_text("words")
    inside = room(small) + (-2, -2, 2, 2)  # the outline copies are 1.5 px off
    assert words and all(inside.contains(pymupdf.Rect(w[:4])) for w in words)


def test_cjk_text_falls_back_to_a_builtin_font():
    # Comic Neue is Latin only: MuPDF letters CJK with its built-in fallback (horizontal)
    for text in ("どこに手紙を置いたの？", "你把信放在哪里了？", "편지를 어디에 뒀어?"):
        page = pymupdf.open().new_page(width=600, height=600)
        letter(page, IN_BUBBLE, text)
        assert page.get_text().replace("\n", "") == text
        assert "Droid Sans Fallback Regular" in {font[3] for font in page.get_fonts()}


def _inside_oval(rect: pymupdf.Rect, bubble: list[float]) -> bool:
    cx, cy = (bubble[0] + bubble[2]) / 2, (bubble[1] + bubble[3]) / 2
    a, b = (bubble[2] - bubble[0]) / 2, (bubble[3] - bubble[1]) / 2
    return all(((x - cx) / a) ** 2 + ((y - cy) / b) ** 2 <= 1.001 for x, y in rect.quad)


def test_rooms_are_inscribed_in_the_bubble_oval():
    found = rooms(IN_BUBBLE)
    assert found[0] == room(IN_BUBBLE) and len(found) > 1
    assert all(_inside_oval(r, BUBBLE) for r in found[1:])
    assert rooms(OVER_ART) == [room(OVER_ART)]  # no bubble: only the text box


def test_a_long_word_is_hyphenated_in_a_narrow_bubble():
    narrow = {"box": [160, 150, 220, 180], "bubble": [140, 135, 240, 195], "text": "UNBELIEVABLE"}
    # at least 3 letters on each side of a break, punctuation stays with its word
    assert hyphenate("Incredibilmente, signora!", "italian") == SOFT.join(
        ["Incre", "di", "bil", "men", "te, signora!"]
    )
    assert hyphenate("Incredibilmente", "japanese") == "Incredibilmente"  # no dictionary
    plain = font_size(narrow) * _layout(narrow, "INCREDIBILMENTE", None)[2]
    hyphenated = font_size(narrow) * _layout(narrow, "INCREDIBILMENTE", "italian")[2]
    assert hyphenated > plain * 1.5

    page = pymupdf.open().new_page(width=600, height=600)
    letter(page, narrow, "incredibilmente", "italian")
    lines = page.get_text().split("\n")
    assert lines[0].endswith("-") and "".join(lines).replace("-", "") == "INCREDIBILMENTE"


def test_short_words_and_small_gains_are_never_hyphenated():
    wide = {"box": [140, 140, 260, 220], "bubble": [100, 100, 300, 260], "text": "SEE YOU AT DAWN"}
    _, text, _ = _layout(wide, "CI VEDIAMO ALL'ALBA, AGENTE", "italian")
    assert "­" not in text
