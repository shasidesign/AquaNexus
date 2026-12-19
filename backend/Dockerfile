# Build from the repo root:  docker build -f backend/Dockerfile -t aquasentinel-api .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv
COPY ml /srv/ml
COPY backend/requirements.txt /srv/backend/requirements.txt
RUN pip install /srv/ml -r /srv/backend/requirements.txt
COPY backend /srv/backend
WORKDIR /srv/backend
RUN useradd --create-home app && chown -R app /srv
RUN mkdir -p /var/lib/aquanexus/forecast-models && chown -R app:app /var/lib/aquanexus
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1
# One worker on purpose: trained pond models are held in process memory.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
