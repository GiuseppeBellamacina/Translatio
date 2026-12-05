"""OCR of manga text regions through the GPU service (ml/app.py), and the cleanup of its lines."""

import base64
import re
import unicodedata

import httpx

from app.services.manga.detect import service

ENGINES = ("manga-ocr", "easyocr", "doctr")
LANGUAGE_CODES = {"english": "en", "japanese": "ja", "italian": "it", "french": "fr"}
LANGUAGE_CODES |= {"german": "de", "spanish": "es", "portuguese": "pt", "korean": "ko"}
# a word hyphenated at a line end: "PROMES-\nSO", or "RIPOR - TARLA" once the OCR joined lines
_HYPHEN = re.compile(r"(\w)(?:-\n\s*| ?- +)(\w)")


def is_sfx(text: str) -> bool:
    """A sound effect, as the vision OCR marks them: the whole text in square brackets."""
    text = text.strip()
    return len(text) > 2 and text.startswith("[") and text.endswith("]")


# Lettered sound effects in English, Italian and Japanese romaji (a local OCR does not mark
# them): only free text made of these, or of a word stretched or repeated, is taken for one
ONOMATOPOEIA = set("""
    BAM BANG BLAM BOOM BOOOM BONK BUMP BUZZ CHOMP CLACK CLANG CLANK CLAP CLICK CLINK CLOMP
    CRACK CRASH CREAK CRUNCH DING DONG DRIP FLAP FLASH FWIP FWOOSH GASP GLUG GULP HUFF KNOCK
    PANT PLOP POP POW RATTLE RING RIIING RIP RUMBLE RUSTLE SHAKE SHING SHUFFLE SIGH SLAM SLAP
    SLICE SLINK SLIP SLURP SMACK SMASH SNAP SNIFF SNIP SNORE SPLASH SPLAT SQUEAK STAB STOMP SWISH
    SWOOSH TAP THUD THUMP THWACK TICK TOCK TOSS TWANG VROOM WHACK WHAM WHAP WHIRR WHOOSH WHUMP
    WOOSH YANK ZAP ZING ZIP ZOOM ZZZ BEEP BLIP KABOOM KA-BOOM TA-DA
    SBAM SBANG SDENG SKRASH TONF TUMP STUMP SLAM SGNAP GNAM SLURP SOB STRAP ZAC ZAP FIUU BUM PUM
    TOC TIC TAC DLIN DLON DRIIN ETCIU ETCIÙ CIAF SPLAT CRAC CRUNCH SNIF ARGH UGH MMH
    DOKI GOGO GOGOGO ZAWA BAN DON DOSUN GATA KACHA PIKU BIKU SHIIN GASHAN PACHI PON JII NIKO
    BAKI DOGA GOSHI ZUN DOOON GOGOGOGO SUTA TATATA PATA PERA KIRA GYU BURU FURA
    """.split())
_STRETCHED = re.compile(r"([^\W\d_])\1{2,}")  # AAAH, ZZZZ, HMMMM, FWOOOSH
_REPEATED = re.compile(r"^([^\W\d_]{1,4})\1+$")  # HAHAHA, DOKIDOKI, GOGOGO
_KATAKANA = re.compile(r"^[\u30a0-\u30ffー]+$")
_PUNCTUATION = re.compile(r"[^\w\s'-]+")


def looks_like_sfx(text: str, kind: str) -> bool:
    """A sound effect lettered as free text ("TOSS", "DING DONG", "SNIIIFF"): never dialogue,
    only a few short words, each a known onomatopoeia, stretched or repeated."""
    if kind == "dialogue":
        return False
    words = _PUNCTUATION.sub(" ", unicodedata.normalize("NFKC", text)).upper().split()
    if not words or len(words) > 3 or sum(len(w) for w in words) > 20:
        return False

    def sound(word: str) -> bool:
        return (
            word in ONOMATOPOEIA
            or bool(_STRETCHED.search(word))
            or bool(_REPEATED.match(word))
            or bool(_KATAKANA.match(word) and len(word) <= 6)
        )

    return all(sound(w) for w in words)


def clean(text: str) -> str:
    """One line: hyphenated words joined, fullwidth forms folded ("ＢＡＭ！" → "BAM!")."""
    return " ".join(_HYPHEN.sub(r"\1\2", unicodedata.normalize("NFKC", text)).split())


async def read(
    image: bytes,
    boxes: list[list[float]],
    engine: str,
    language: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """The text of each box of the page; ``language`` is a code such as en, ja, it."""
    payload = {"image": base64.b64encode(image).decode(), "boxes": boxes}
    async with service(transport) as client:
        response = await client.post(
            "/ocr", json=payload, params={"engine": engine, "lang": language}
        )
        response.raise_for_status()
        return [clean(t) for t in response.json()["texts"]]
