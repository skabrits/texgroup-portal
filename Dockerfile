FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
        libreoffice-writer poppler-utils fonts-liberation2 fonts-crosextra-carlito fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 portal \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /app portal \
    && install -d -o portal -g portal -m 0750 /data /data/runner \
    && install -d -m 0755 /app/install
COPY requirements.txt .
RUN pip install --no-cache-dir --requirement requirements.txt && pip check
COPY portal/ ./portal/
COPY migrations/ ./migrations/
COPY config/ ./config/
COPY adapters/ ./adapters/
COPY runner/ ./runner/
COPY examples/ ./examples/
COPY ops/filesnapshot.py ./ops/filesnapshot.py
COPY --chmod=0444 compose.yaml compose.iam.yaml compose.runner.yaml compose.telegram.yaml .env.example ops/texgroup-install.py ./install/
COPY --chmod=0444 config/portal.yaml ./install/demo.yaml
COPY --chmod=0444 tests/access_probe.py ./install/access_probe.py
COPY --chmod=0444 ops/safari-flow.html ./install/safari-flow.html
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "portal.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
