FROM python:3.12-slim
# tesseract: OCR for scanned pages (app.v2.ocr_layer). LibreOffice Writer: Word files uploaded
# instead of a PDF are converted with their own look (app.convert), with metric-compatible fonts.
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
        libreoffice-writer-nogui fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH"
COPY . .
RUN useradd --create-home app && chown -R app /app
USER app
# Default: the background worker (applies pending migrations first). The API uses the same
# image with its own start command (railway.json), which also migrates before it deploys.
# A host running the API from this image overrides the command (see railway.json).
CMD ["sh", "-c", "python -m app.cli migrate && exec python -m app.cli worker"]
