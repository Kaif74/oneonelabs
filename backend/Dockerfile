FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /uvx /bin/

# The backup command deliberately shells out to PostgreSQL's own client tools,
# so the released application image can create and restore custom-format dumps.
# The Compose database is PostgreSQL 16, so install the matching major from the
# PostgreSQL APT repository; newer clients can emit settings an older server
# cannot replay.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        | gpg --dearmor -o /usr/share/keyrings/pgdg.gpg \
    && . /etc/os-release \
    && echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] http://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-16 \
    && apt-get purge -y --auto-remove curl gnupg \
    && rm -rf /var/lib/apt/lists/*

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
