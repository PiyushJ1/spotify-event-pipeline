FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=UTC

# supercronic: cron for containers (job output goes to `docker compose logs`)
ENV SUPERCRONIC_URL=https://github.com/aptible/supercronic/releases/download/v0.2.52/supercronic-linux-amd64 \
    SUPERCRONIC_SHA1SUM=ceb24d8f00dd413eae87e7ff0b3b10d065acbf98
ADD ${SUPERCRONIC_URL} /usr/local/bin/supercronic
RUN echo "${SUPERCRONIC_SHA1SUM}  /usr/local/bin/supercronic" | sha1sum -c - \
    && chmod +x /usr/local/bin/supercronic

WORKDIR /app
COPY requirements.prod.txt .
RUN pip install --no-cache-dir -r requirements.prod.txt

COPY src ./src
COPY scripts ./scripts
COPY deploy ./deploy

RUN useradd --create-home app
USER app

EXPOSE 8000
CMD ["uvicorn", "src.poller.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
