"""A small client of Translatio's REST API (the routes the site uses, plus /api/harness)."""

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

IMAGES = {".png", ".jpg", ".jpeg", ".webp"}


class TranslatioError(RuntimeError):
    pass


class Translatio:
    def __init__(
        self, base_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.base_url = (
            base_url or os.environ.get("TRANSLATIO_URL") or "http://localhost:8000"
        ).rstrip("/")
        self._http = httpx.AsyncClient(
            base_url=self.base_url, timeout=httpx.Timeout(60.0, read=120.0), transport=transport
        )

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx.TransportError as e:
            raise TranslatioError(
                f"Translatio is not reachable at {self.base_url} ({e.__class__.__name__}). "
                "Start it (./run.ps1 start, or docker compose up) or set TRANSLATIO_URL."
            ) from e
        return response

    async def json(
        self, method: str, path: str, ok: tuple[int, ...] = (200,), **kwargs: Any
    ) -> Any:
        response = await self.request(method, path, **kwargs)
        if response.status_code not in ok:
            raise TranslatioError(
                f"{method} {path}: HTTP {response.status_code}: {_detail(response)}"
            )
        return response.json()

    # --- books ---

    async def books(self) -> list[dict]:
        return await self.json("GET", "/api/books")

    async def book(self, book_id: int) -> dict:
        return await self.json("GET", f"/api/books/{book_id}")

    async def progress(self, book_id: int) -> dict:
        return await self.json("GET", f"/api/books/{book_id}/progress")

    async def upload(self, path: Path) -> dict:
        if path.is_dir():  # a folder of manga pages: packed into a CBZ by the server
            pages = sorted(p for p in path.rglob("*") if p.suffix.lower() in IMAGES)
            if not pages:
                raise TranslatioError(f"{path} has no page images (.png, .jpg, .webp)")
            files = [
                ("files", (f"{path.name}/{p.relative_to(path).as_posix()}", p.read_bytes()))
                for p in pages
            ]
            return await self.json(
                "POST", "/api/upload-folder", files=files, data={"name": path.name}
            )
        with path.open("rb") as f:
            return await self.json("POST", "/api/upload", files={"file": (path.name, f)})

    async def download(self, book_id: int) -> tuple[str, bytes]:
        response = await self.request("GET", f"/api/books/{book_id}/download")
        if response.status_code != 200:
            raise TranslatioError(f"No translated file for book {book_id}: {_detail(response)}")
        disposition = response.headers.get("content-disposition", "")
        match = re.search(
            r"filename\*=utf-8''([^;]+)|filename=\"?([^\";]+)", disposition, re.IGNORECASE
        )
        name = Path(unquote(match[1] or match[2])).name if match else ""
        return name or f"translated_{book_id}", response.content

    # --- runs ---

    async def providers(self) -> list[dict]:
        return await self.json("GET", "/api/providers")

    async def harness_provider(self) -> dict:
        """The provider of type ``harness`` (created when there is none)."""
        for provider in await self.providers():
            if provider["provider_type"] == "harness":
                return provider
        return await self.json(
            "POST",
            "/api/providers",
            json={"name": "Harness (MCP)", "provider_type": "harness", "default_model": "harness"},
        )

    async def queue(self) -> dict:
        return await self.json("GET", "/api/queue")

    async def enqueue(self, book_ids: list[int], config: dict) -> dict:
        return await self.json("POST", "/api/queue", json={"book_ids": book_ids, **config})

    async def stop(self, book_id: int | None) -> dict:
        if book_id is None:
            return await self.json("POST", "/api/queue/stop")
        return await self.json("POST", f"/api/translate/{book_id}/stop")

    async def resume(self) -> dict:
        return await self.json("POST", "/api/queue/start")

    async def start_fixes(self, book_id: int, remember: bool) -> dict:
        return await self.json("POST", f"/api/books/{book_id}/fixes", json={"remember": remember})

    async def bookmarks(self, book_id: int) -> list[dict]:
        return await self.json("GET", f"/api/books/{book_id}/bookmarks")

    async def knowledge(self, kind: str, book_id: int) -> list[dict]:
        return await self.json("GET", f"/api/{kind}/{book_id}")

    async def save_entry(self, kind: str, book_id: int, entry: dict, key: str) -> dict:
        """Create the entry, or change the one with the same ``key`` field (case ignored)."""
        found = next(
            (
                e
                for e in await self.knowledge(kind, book_id)
                if str(e[key]).strip().lower() == str(entry[key]).strip().lower()
            ),
            None,
        )
        path = f"/api/{kind}/{book_id}/entry"
        if found is None:
            return await self.json("POST", path, json=entry)
        return await self.json("PUT", f"{path}/{found['id']}", json=entry)

    async def settings(self) -> dict:
        return await self.json("GET", "/api/settings")

    async def stats(self, days: int) -> dict:
        return await self.json("GET", "/api/stats", params={"days": days})

    # --- harness requests ---

    async def harness(self, book_id: int | None = None) -> dict:
        params = {"book_id": book_id} if book_id is not None else {}
        return await self.json("GET", "/api/harness", params=params)

    async def take(self, limit: int, wait: float, book_id: int | None) -> dict:
        params: dict[str, Any] = {"limit": limit, "wait": wait}
        if book_id is not None:
            params["book_id"] = book_id
        return await self.json(
            "POST", "/api/harness/next", params=params, timeout=httpx.Timeout(wait + 30.0)
        )

    async def get_request(self, request_id: str) -> dict | None:
        response = await self.request("GET", f"/api/harness/requests/{request_id}")
        return response.json() if response.status_code == 200 else None

    async def answer(self, request_id: str, result: Any) -> httpx.Response:
        return await self.request(
            "POST", f"/api/harness/requests/{request_id}/answer", json={"result": result}
        )

    async def reject(self, request_id: str, reason: str) -> httpx.Response:
        return await self.request(
            "POST", f"/api/harness/requests/{request_id}/reject", json={"reason": reason}
        )

    async def release(self, request_id: str) -> httpx.Response:
        return await self.request("POST", f"/api/harness/requests/{request_id}/release")


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except ValueError:  # not JSON
        return response.text[:300]
    return detail if isinstance(detail, str) else str(detail)
