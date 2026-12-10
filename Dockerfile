FROM ghcr.io/astral-sh/uv:0.13.3 AS uv

FROM python:3.12-slim-trixie AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY src/ src/
COPY templates/factures/facture_hotel.odt templates/factures/devis_hotel.odt templates/factures/avoir_hotel.odt templates/factures/
COPY templates/factures/exemple_contexte.json templates/factures/
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --user-group --uid 1000 app \
    && install -d -o app -g app /data

WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app alembic/ alembic/
COPY --chown=app:app scripts/ scripts/

ENV PATH="/app/.venv/bin:${PATH}" \
    HOME=/home/app \
    TZ=Europe/Paris

USER app
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"]
CMD ["ma-receptionniste"]
