# The MCP server in a container, for a harness that starts it with docker (stdio):
#   docker compose -f docker-compose.yml -f docker-compose.mcp.yml run --rm -T mcp
FROM python:3.12-slim

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy PATH="/opt/venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY translatio_mcp ./translatio_mcp
RUN uv sync --frozen --no-dev

ENTRYPOINT ["translatio-mcp"]
