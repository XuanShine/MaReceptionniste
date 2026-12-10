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
    && apt-get install -y --no-install-recommends fonts-liberation libreoffice-writer-nogui tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --user-group --uid 1000 app \
    && install -d -o app -g app /data

WORKDIR /app
COPY --from=build /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:${PATH}" \
    HOME=/home/app \
    TZ=Europe/Paris \
    DATABASE_URL=sqlite:////data/ma_receptionniste.db \
    FACTURES_DIR=/data/factures \
    NICEGUI_STORAGE_PATH=/data/.nicegui

USER app
EXPOSE 8080
CMD ["ma-receptionniste"]
