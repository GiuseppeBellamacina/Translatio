"""Execution statistics across runs: tokens, calls, time and cost, for API and harness runs."""

from collections import defaultdict
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import Book, TranslationJob
from app.jobs import jobs
from app.services.usage import combine

router = APIRouter()


@router.get("/stats")
async def usage_stats(days: int = 30, db: AsyncSession = Depends(get_db)):
    """Every run started in the last ``days`` days (0: all) added up: in all, API runs and
    harness runs apart, per day, per book, and the latest runs. Runs in progress count live."""
    query = select(TranslationJob, Book.filename).join(Book, Book.id == TranslationJob.book_id)
    since = datetime.utcnow() - timedelta(days=days) if days > 0 else None
    if since is not None:
        query = query.where(TranslationJob.started_at >= since)
    found = (await db.execute(query.order_by(TranslationJob.started_at.desc()))).all()

    runs = []
    for job, filename in found:
        stats = job.stats
        live = jobs.runner.usage.get(job.book_id)
        if job.status == "running" and live is not None:
            stats = live.to_dict(jobs.runner.prices)
        if stats:
            runs.append((job, filename, stats))

    daily: dict[str, list[dict]] = defaultdict(list)
    books: dict[int, dict] = {}
    for job, filename, stats in runs:
        daily[job.started_at.date().isoformat()].append(stats)
        entry = books.setdefault(
            job.book_id, {"book_id": job.book_id, "filename": filename, "s": []}
        )
        entry["s"].append(stats)

    def totals(group: list[dict]) -> dict:
        return combine(group)["totals"]

    harness = [s for job, _, s in runs if job.provider == "harness"]
    api = [s for job, _, s in runs if job.provider != "harness"]
    return {
        "days": days,
        "runs": len(runs),
        "all": combine(s for _, _, s in runs),
        "api": combine(api) if api else None,
        "harness": combine(harness) if harness else None,
        "daily": [{"date": day, **totals(group)} for day, group in sorted(daily.items())],
        "books": sorted(
            (
                {"book_id": b["book_id"], "filename": b["filename"], "runs": len(b["s"])}
                | totals(b["s"])
                for b in books.values()
            ),
            key=lambda b: -(b["input_tokens"] + b["output_tokens"]),
        ),
        "recent": [
            {
                "job_id": job.id,
                "book_id": job.book_id,
                "filename": filename,
                "provider": job.provider,
                "model": job.model,
                "status": job.status,
                "started_at": job.started_at.isoformat() if job.started_at else None,
                "completed_at": job.completed_at.isoformat() if job.completed_at else None,
                "totals": stats["totals"],
                "harness": stats.get("harness"),
                "elapsed": stats.get("elapsed"),
            }
            for job, filename, stats in runs[:20]
        ],
    }
