"""Client of the manga GPU service (ml/app.py): text and bubble boxes of a page image.

The detector sees a page resized to a square of 640 px: on a webtoon strip (a page many times
taller than wide) the letters would shrink to a few pixels. Tall pages are cut into overlapping
slices about as tall as they are wide, each detected on its own; a box found in two slices
(whole in one, cut in the other, or cut in both) becomes one.
"""

import httpx
import pymupdf

from app.core.config import settings

TEXT_LABELS = {"text_bubble", "text_free"}
TALL = 2.0  # height over width: a page this tall is detected in slices
SLICE = 1.5  # a slice's height over the page width
OVERLAP = 0.5  # of the page width: shared by consecutive slices (a bubble fits whole in one)
EDGE = 3  # px: a box this close to a slice's inner cut is cut by it


def service(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    if not settings.manga_ml_url:
        raise RuntimeError("Manga mode needs the GPU service: set TRANSLATIO_MANGA_ML_URL")
    return httpx.AsyncClient(base_url=settings.manga_ml_url, timeout=600, transport=transport)


async def _detect(client: httpx.AsyncClient, image: bytes, threshold: float) -> list[dict]:
    response = await client.post("/detect", content=image, params={"threshold": threshold})
    response.raise_for_status()
    return response.json()["regions"]


def slices(width: int, height: int) -> list[tuple[int, int]]:
    """(top, bottom) of the slices of a page, top to bottom; one for a page not too tall."""
    if height <= width * TALL:
        return [(0, height)]
    size, step = round(width * SLICE), round(width * (SLICE - OVERLAP))
    tops = list(range(0, height - size, step)) + [height - size]
    return [(top, top + size) for top in tops]


def _crop(page: pymupdf.Pixmap, top: int, bottom: int) -> bytes:
    rect = pymupdf.IRect(0, top, page.width, bottom)
    part = pymupdf.Pixmap(page.colorspace, rect, page.alpha)
    part.copy(page, rect)
    return part.tobytes("png")


def _same(a: dict, b: dict) -> bool:
    """Whether two boxes from consecutive slices are one detection."""
    if a["label"] != b["label"]:
        return False
    (ax0, ay0, ax1, ay1), (bx0, by0, bx1, by1) = a["box"], b["box"]
    w, h = min(ax1, bx1) - max(ax0, bx0), min(ay1, by1) - max(ay0, by0)
    if w <= 0 or h < 0:
        return False
    smaller = min((ax1 - ax0) * (ay1 - ay0), (bx1 - bx0) * (by1 - by0))
    if smaller > 0 and w * h / smaller >= 0.6:  # the same box, or one cut out of the other
        return True
    narrower = min(ax1 - ax0, bx1 - bx0)
    # taller than the overlap: cut by both slices, the halves meet in the shared band
    return w >= narrower / 2 and a.get("_cut_bottom", False) and b.get("_cut_top", False)


def merge(found: list[list[dict]]) -> list[dict]:
    """One list of boxes from the slices' (in page pixels, top to bottom)."""
    merged: list[dict] = []
    previous: list[dict] = []
    for boxes in found:
        current = []
        for box in boxes:
            match = next((p for p in previous if _same(p, box)), None)
            if match is None:
                merged.append(box)
                current.append(box)
                continue
            m = match["box"]
            match["box"] = [
                min(m[0], box["box"][0]),
                min(m[1], box["box"][1]),
                max(m[2], box["box"][2]),
                max(m[3], box["box"][3]),
            ]
            match["score"] = max(match.get("score", 0), box.get("score", 0))
            match["_cut_bottom"] = box.get("_cut_bottom", False)
            current.append(match)
        previous = current
    for box in merged:
        box.pop("_cut_top", None)
        box.pop("_cut_bottom", None)
    return merged


async def detect(
    image: bytes, threshold: float = 0.3, transport: httpx.AsyncBaseTransport | None = None
) -> list[dict]:
    """``{"box": [x0, y0, x1, y1], "label": bubble|text_bubble|text_free, "score"}`` in pixels."""
    async with service(transport) as client:
        page = pymupdf.Pixmap(image)
        parts = slices(page.width, page.height)
        if len(parts) == 1:
            return await _detect(client, image, threshold)
        found = []
        for n, (top, bottom) in enumerate(parts):
            boxes = await _detect(client, _crop(page, top, bottom), threshold)
            for box in boxes:
                x0, y0, x1, y1 = box["box"]
                box["box"] = [x0, y0 + top, x1, y1 + top]
                box["_cut_top"] = n > 0 and y0 <= EDGE
                box["_cut_bottom"] = n < len(parts) - 1 and y1 >= bottom - top - EDGE
            found.append(boxes)
        return merge(found)
