"""REST API routers, mounted at /api by app.main."""

from app.api.routers import books, harness, knowledge, providers, queue, settings, stats

routers = [
    providers.router,
    books.router,
    knowledge.router,
    queue.router,
    settings.router,
    harness.router,
    stats.router,
]
