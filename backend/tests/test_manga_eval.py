"""Manga evaluation harness: metrics, sample pages, eval script."""

import base64
import json
from collections import Counter

import httpx
import pymupdf
import pytest

from app.core.config import settings
from app.core.fake_llm import FakeChatModel
from app.models.schemas import Transcription
from app.services.manga.detect import detect, slices
from app.services.manga.metrics import edit_distance, iou, match, rates, score_page
from app.services.manga.ocr import clean, is_sfx, looks_like_sfx, read
from app.services.manga.vision import SHEET_HEIGHT
from app.services.manga.vision import read as vision_read
from app.services.manga.vision import sheets
from scripts import manga_eval
from scripts.make_sample_manga import HEIGHT, REGIONS, WIDTH, sample_page
from scripts.manga_eval import DETECTORS, evaluate
from tests.conftest import ScriptedLLM
from tests.test_manga_regions import SAMPLE


def test_iou_and_match():
    assert iou([0, 0, 10, 10], [0, 0, 10, 10]) == 1
    assert iou([0, 0, 10, 10], [10, 0, 20, 10]) == 0
    assert round(iou([0, 0, 10, 10], [5, 0, 15, 10]), 3) == round(50 / 150, 3)
    # the better pair wins, each box is used once, weak overlaps are not matches
    pred = [[0, 0, 10, 10], [1, 0, 11, 10], [100, 100, 110, 110]]
    truth = [[1, 0, 11, 10], [50, 50, 60, 60]]
    assert match(pred, truth) == [(1, 0)]


def test_edit_distance():
    assert edit_distance("kitten", "sitting") == 3
    assert edit_distance("", "abc") == 3
    assert edit_distance("スパイ", "スパイ") == 0


def test_score_page_counts_sfx_and_cer():
    truth = [
        {"box": [0, 0, 100, 50], "kind": "dialogue", "text": "HELLO  THERE"},
        {"box": [0, 100, 100, 150], "kind": "caption", "text": "Meanwhile"},
        {"box": [200, 0, 400, 200], "kind": "sfx", "text": "BAM"},
    ]
    pred = [
        {"box": [2, 0, 100, 50], "text": "HELLO\nTHERE!"},  # one extra char
        {"box": [200, 0, 400, 200], "text": "BAM"},  # SFX kept by mistake
    ]
    counts = score_page(pred, truth)
    r = rates(counts)
    assert (counts["hits"], counts["pred"], counts["truth"]) == (1, 2, 2)
    assert r["precision"] == 0.5 and r["recall"] == 0.5 and r["sfx_included"] == 1
    assert r["cer"] == 1 / len("HELLO THERE")
    # pages add up; no SFX and no OCR text means n/a, not zero
    total = counts + score_page([], truth[:1])
    assert total["truth"] == 3
    assert rates(Counter(pred=1, hits=1, truth=1))["sfx_included"] is None


def test_sample_page_has_ground_truth():
    png, truth = sample_page()
    pix = pymupdf.Pixmap(png)
    assert (pix.width, pix.height) == (WIDTH, HEIGHT)
    assert [r["kind"] for r in truth] == ["dialogue", "dialogue", "caption", "sfx"]
    for region, (_, area, text, *_) in zip(truth, REGIONS, strict=True):
        assert pymupdf.Rect(area).contains(pymupdf.Rect(region["box"]))
        assert region["text"] == " ".join(text.split())


async def test_eval_scores_and_bootstraps(tmp_path):
    png, truth = sample_page()
    for name in ("page-2", "page-10"):
        (tmp_path / f"{name}.png").write_bytes(png)
    (tmp_path / "page-10.json").write_text(json.dumps({"boxes": truth}))

    rows, total = await evaluate(tmp_path, DETECTORS["truth"])
    assert [name for name, _ in rows] == ["page-10.png"]  # no ground truth, not scored
    assert rates(total) == {"precision": 1, "recall": 1, "sfx_included": 0, "cer": 0, "order": 1}

    async def everything(image):
        return truth

    _, total = await evaluate(tmp_path, everything)
    assert rates(total)["sfx_included"] == 1 and rates(total)["precision"] == 0.75

    rows, _ = await evaluate(tmp_path, everything, draft=everything)
    assert json.loads((tmp_path / "page-2.json").read_text())["boxes"] == truth
    assert [name for name, _ in rows] == ["page-10.png"]  # natural order, draft not scored
    rows, _ = await evaluate(tmp_path, everything)
    assert [name for name, _ in rows] == ["page-2.png", "page-10.png"]


async def test_detect_client(monkeypatch):
    regions = [{"box": [1, 2, 3, 4], "label": "text_free", "score": 0.9}]

    png = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False).tobytes("png")

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/detect" and request.content == png
        return httpx.Response(200, json={"width": 8, "height": 8, "regions": regions})

    monkeypatch.setattr(settings, "manga_ml_url", "")
    with pytest.raises(RuntimeError, match="TRANSLATIO_MANGA_ML_URL"):
        await detect(png)
    monkeypatch.setattr(settings, "manga_ml_url", "http://ml:8100")
    assert await detect(png, transport=httpx.MockTransport(reply)) == regions


async def test_a_webtoon_strip_is_detected_in_slices(monkeypatch):
    """800×4000 px: slices of 1200 px every 800; each bubble found once, whole."""
    assert slices(800, 1200) == [(0, 1200)]
    assert slices(800, 4000) == [(0, 1200), (800, 2000), (1600, 2800), (2400, 3600), (2800, 4000)]
    strip = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 800, 4000), False)
    # page boxes: one inside a single slice, one in an overlap (seen whole twice), one taller
    # than the overlap (cut by one slice, whole in the next)
    truth = [[100, 100, 300, 300], [100, 850, 300, 1100], [400, 1700, 700, 2300]]
    sizes = []

    def reply(request: httpx.Request) -> httpx.Response:
        part = pymupdf.Pixmap(request.content)
        sizes.append((part.width, part.height))
        top = [0, 800, 1600, 2400, 2800][len(sizes) - 1]
        regions = []
        for x0, y0, x1, y1 in truth:
            y0, y1 = max(y0 - top, 0), min(y1 - top, part.height)
            if y0 < y1:
                regions.append({"box": [x0, y0, x1, y1], "label": "bubble", "score": 0.9})
        return httpx.Response(200, json={"regions": regions})

    monkeypatch.setattr(settings, "manga_ml_url", "http://ml:8100")
    found = await detect(strip.tobytes("png"), transport=httpx.MockTransport(reply))
    assert sizes == [(800, 1200)] * 5
    assert sorted(r["box"] for r in found) == truth
    assert all(set(r) == {"box", "label", "score"} for r in found)


def test_order_score():
    truth = [{"box": [0, i * 100, 50, i * 100 + 50], "kind": "dialogue"} for i in range(3)]
    assert rates(score_page(truth, truth))["order"] == 1
    assert rates(score_page(truth[::-1], truth))["order"] == 0
    assert rates(score_page([truth[1], truth[0], truth[2]], truth))["order"] == 0.5


async def test_drafts_list_every_region(tmp_path, monkeypatch):
    async def detected(image: bytes) -> list[dict]:
        return SAMPLE

    monkeypatch.setattr(manga_eval, "ml_detect", detected)
    (tmp_path / "page-1.png").write_bytes(sample_page()[0])
    rows, _ = await evaluate(tmp_path, DETECTORS["regions"], draft=manga_eval._all_regions)
    assert rows == []  # drafted, not scored
    boxes = json.loads((tmp_path / "page-1.json").read_text())["boxes"]
    assert [b["kind"] for b in boxes] == ["dialogue", "dialogue", "caption", "caption"]
    check = pymupdf.Pixmap(str(tmp_path / "check" / "page-1.png"))
    assert (check.width, check.height) == (WIDTH, HEIGHT)


def test_ocr_text_is_cleaned():
    assert clean("PROMES-\nSO") == "PROMESSO"
    assert clean("RIPOR - TARLA IN\nTEMPO") == "RIPORTARLA IN TEMPO"
    assert clean("Forger-sama, ＢＡＭ！") == "Forger-sama, BAM!"
    # case and apostrophe style do not count as OCR errors
    pred = [{"box": [0, 0, 10, 10], "text": "Perche’ sei"}]
    truth = [{"box": [0, 0, 10, 10], "kind": "dialogue", "text": "PERCHE' SEI"}]
    assert rates(score_page(pred, truth))["cer"] == 0


async def test_ocr_client(monkeypatch):
    def reply(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url.params["engine"] == "easyocr" and request.url.params["lang"] == "it"
        assert base64.b64decode(body["image"]) == b"png" and body["boxes"] == [[1, 2, 3, 4]]
        return httpx.Response(200, json={"texts": ["CIAO-\nNE"]})

    monkeypatch.setattr(settings, "manga_ml_url", "http://ml:8100")
    texts = await read(b"png", [[1, 2, 3, 4]], "easyocr", "it", httpx.MockTransport(reply))
    assert texts == ["CIAONE"]


def test_vision_sheets_number_every_box():
    png, truth = sample_page()
    found = sheets(png, [t["box"] for t in truth] * 6)  # 24 boxes: more than one sheet
    assert sum(count for _, count in found) == 24 and len(found) > 1
    for image, _ in found:
        assert pymupdf.Pixmap(image).height <= SHEET_HEIGHT


async def test_vision_read_retries_a_wrong_count(monkeypatch):
    png, truth = sample_page()
    llm = ScriptedLLM()
    llm.handlers[Transcription] = lambda text, call: Transcription(
        texts=["WHERE DID YOU PUT THE LET-\nTER?"] * (1 if call == 1 else 2)
    )
    monkeypatch.setattr(settings, "chain_retries", 2)
    texts = await vision_read(png, [t["box"] for t in truth[:2]], llm)
    assert texts == ["WHERE DID YOU PUT THE LETTER?"] * 2
    assert len(llm.calls_for(Transcription)) == 2
    # the fake provider answers one text per box
    assert await vision_read(png, [t["box"] for t in truth], FakeChatModel()) == ["BAU"] * 4


async def test_vision_read_falls_back_to_single_boxes(monkeypatch):
    png, truth = sample_page()
    llm = ScriptedLLM()
    # a model that always returns one text too many on a sheet of several boxes
    llm.handlers[Transcription] = lambda text, call: Transcription(
        texts=[] if "Boxes: 1." in text else ["A"] * 5
    )
    monkeypatch.setattr(settings, "chain_retries", 1)
    with pytest.raises(ValueError):
        await vision_read(png, [truth[0]["box"]], llm)
    llm.handlers[Transcription] = lambda text, call: Transcription(texts=["A", "B"])
    assert await vision_read(png, [truth[0]["box"]], llm) == ["A B"]  # lines of one box
    llm.handlers[Transcription] = lambda text, call: Transcription(
        texts=["A"] if "Boxes: 1." in text else ["A"] * 5
    )
    assert await vision_read(png, [t["box"] for t in truth], llm) == ["A"] * 4


def test_sound_effects_in_brackets():
    assert is_sfx("[SLINK]") and is_sfx(" [DING DONG] ")
    assert not is_sfx("EHI!") and not is_sfx("[") and not is_sfx("[nota] e altro")


def test_lettered_sound_effects_are_recognised_without_the_vision_ocr():
    for text in ("TOSS", "DING DONG!", "SNIIIFF", "HAHAHA", "ドキドキ", "TOC TOC", "POW! WHAM!"):
        assert looks_like_sfx(text, "caption"), text
    assert not looks_like_sfx("BAM!", "dialogue")  # what a character says stays
    for text in ("Intanto, alla stazione...", "MEANWHILE...", "NO!", "THE END", "2020", "1000"):
        assert not looks_like_sfx(text, "caption"), text


def test_a_box_cut_by_both_slices_is_joined():
    from app.services.manga.detect import merge

    upper = {"box": [100, 500, 300, 1200], "label": "bubble", "score": 0.8, "_cut_bottom": True}
    lower = {"box": [110, 800, 290, 1500], "label": "bubble", "score": 0.9, "_cut_top": True}
    other = {"box": [500, 800, 700, 900], "label": "bubble", "score": 0.9}
    assert merge([[upper], [lower, other]]) == [
        {"box": [100, 500, 300, 1500], "label": "bubble", "score": 0.9},
        other,
    ]
