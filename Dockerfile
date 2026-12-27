# One file, four images: api, mcp, web and migrate. Each contains only the code it needs.
# The sha256 pins the exact base image, so a rebuild cannot silently change it.
FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
# The images never install anything while running, and pip brings its own outdated libraries.
RUN useradd --uid 10001 --create-home app && pip uninstall --yes --quiet --root-user-action=ignore pip

FROM base AS packages
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --compile-bytecode --no-cache

# The code belongs to root and the app runs as "app", so a break-in cannot change the code.
FROM base AS runtime
COPY --from=packages /app/.venv .venv
USER app

FROM runtime AS api
COPY api api
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=3)"]
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM runtime AS mcp
COPY shared shared
COPY mcp_server mcp_server
ENV MCP_HOST=0.0.0.0
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:9000/health', timeout=3)"]
CMD ["python", "-m", "mcp_server.server"]

FROM runtime AS web
COPY .streamlit .streamlit
COPY shared shared
COPY agent agent
COPY ui ui
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8765/_stcore/health', timeout=3)"]
CMD ["streamlit", "run", "ui/app.py", "--server.address=0.0.0.0", "--server.headless=true"]

# Runs once before the others start, then stops. Also holds the sample data.
FROM runtime AS migrate
COPY alembic.ini alembic.ini
COPY migrations migrations
COPY shared shared
COPY api api
COPY agent agent
COPY mcp_server mcp_server
CMD ["python", "migrations/run.py"]
