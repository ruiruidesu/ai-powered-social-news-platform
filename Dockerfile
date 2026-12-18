# Backend image: API, orchestrator, collector and writer (one image, a different command each).
# The studio (Dreamina and publishing in your own Edge) is not in here: it runs on your computer.
FROM python:3.14-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Dependencies first, so code changes reuse this layer. Playwright's own Chromium (with the system
# libraries it needs) takes the place of Edge for the writer's headless screenshots.
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && python -m playwright install --with-deps --only-shell chromium \
 && rm -rf /var/lib/apt/lists/*

COPY alembic.ini ./
COPY ai_power_social_news_platform ./ai_power_social_news_platform

# Run as an ordinary user; state/ (assets, renders) is a volume owned by that user.
RUN useradd --create-home --uid 10001 desk && mkdir -p /app/state && chown desk:desk /app/state
USER desk

ARG GIT_SHA=""
ENV NEWSDESK_GIT_SHA=${GIT_SHA}

EXPOSE 8000
CMD ["python", "-m", "ai_power_social_news_platform.api", "--host", "0.0.0.0", "--behind-proxy"]
