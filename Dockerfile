# Backend image for Cloud Run (D29, docs/DEPLOYMENT.md step 4).
#
# Built from the repository root, not from backend/, because the backend
# reads evaluation/gold_standard through a path three folders up
# (app/core/memory_bank.py and app/evaluation/scoring.py). The layout below
# keeps that path intact: /srv/backend/app and /srv/evaluation/gold_standard.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# Dependencies first, so a code change does not reinstall them (D30)
COPY backend/requirements.lock backend/requirements.lock
RUN pip install -r backend/requirements.lock

COPY backend/app backend/app
COPY evaluation/gold_standard evaluation/gold_standard

# No .env is copied. Settings come from Cloud Run environment variables and
# Secret Manager, and the service runs as an unprivileged user.
RUN useradd --create-home --uid 10001 app
USER app

WORKDIR /srv/backend
# Cloud Run sets PORT
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}
