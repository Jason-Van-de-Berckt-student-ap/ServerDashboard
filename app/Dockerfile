# ---------------------------------------------------------------------------
# Stap 1: tools downloaden (vaste versies + checksum-controle)
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS tools

ARG TRIVY_VERSION=0.76.1
ARG TRIVY_SHA256=c7cbe3137fb8a48a17574bede3dd6beb16742d1e9772929940fc90082c39d9c0
ARG TAILWIND_VERSION=3.4.19
ARG TAILWIND_SHA256=4af3198c015616ea7d6617974ec3d70d987ecc00c1ca8463b0a30fd65cc7c06e

RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL -o /tmp/trivy.tgz \
        "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz" \
    && echo "${TRIVY_SHA256}  /tmp/trivy.tgz" | sha256sum -c - \
    && tar -xzf /tmp/trivy.tgz -C /usr/local/bin trivy \
    && rm /tmp/trivy.tgz

RUN curl -fsSL -o /usr/local/bin/tailwindcss \
        "https://github.com/tailwindlabs/tailwindcss/releases/download/v${TAILWIND_VERSION}/tailwindcss-linux-x64" \
    && echo "${TAILWIND_SHA256}  /usr/local/bin/tailwindcss" | sha256sum -c - \
    && chmod +x /usr/local/bin/tailwindcss

# CSS bouwen (i.p.v. de Tailwind Play-CDN in de browser)
WORKDIR /build
COPY tailwind.config.js ./
COPY templates ./templates
COPY static ./static
RUN tailwindcss -c tailwind.config.js -i static/css/input.css -o static/css/app.css --minify

# ---------------------------------------------------------------------------
# Stap 2: runtime
# ---------------------------------------------------------------------------
FROM python:3.12-slim

# tzdata: lokale tijd voor de geplande scan en tijdstempels (TZ in docker-compose.yml)
# apt-get upgrade: beveiligingsupdates meenemen die nog niet in de basisimage zitten
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY --from=tools /usr/local/bin/trivy /usr/local/bin/trivy

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
COPY --from=tools /build/static/css/app.css /app/static/css/app.css

# Productieserver i.p.v. de Flask-devserver.
# 1 worker: locks, caches, de scheduler en de scanstatus leven in het geheugen van dat proces.
# Threads zodat trage requests (speedtest, update-check) de rest niet blokkeren.
# Geen --access-logfile: de Claude-bot leest deze log, en User-Agent/Referer is tekst van vreemden.
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--timeout", "120", \
     "--bind", "0.0.0.0:5000", "app:app"]
