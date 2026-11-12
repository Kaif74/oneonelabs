FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /uvx /bin/

COPY pyproject.toml uv.lock README.md ./
ARG INSTALL_AUDIO=false
# Optional release identity reported by `python -m app.diagnostics`.
ARG ONEONE_BUILD_VERSION=""
ARG ONEONE_BUILD_COMMIT=""
ENV ONEONE_BUILD_VERSION=${ONEONE_BUILD_VERSION} \
    ONEONE_BUILD_COMMIT=${ONEONE_BUILD_COMMIT}
RUN if [ "$INSTALL_AUDIO" = "true" ]; then \
      uv sync --frozen --no-dev --no-install-project --extra audio; \
    else uv sync --frozen --no-dev --no-install-project; fi

COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
COPY entrypoint.sh ./
RUN chmod +x entrypoint.sh

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

ENTRYPOINT ["./entrypoint.sh"]
