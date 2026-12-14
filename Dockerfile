FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AUTO_CREATE_SCHEMA=false \
    ENABLE_BACKGROUND_WORKERS=false \
    ENABLE_AI_VOTING_WORKER=false

WORKDIR /app
RUN apt-get update \
    && apt-get install --yes --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 arena \
    && useradd --uid 10001 --gid arena --create-home arena

COPY requirements.txt ./
COPY deploy/build-constraints.txt deploy/build-constraints.txt
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir \
         --build-constraint deploy/build-constraints.txt \
         -r requirements.txt

COPY --chown=arena:arena . .
USER arena

EXPOSE 8000
# This is process liveness. The release guide checks database readiness separately.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/openapi.json', timeout=3).close()"

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
