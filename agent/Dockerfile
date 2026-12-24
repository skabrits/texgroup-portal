FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check
COPY service.py extract.py llama.py ./
USER 10001:10001
EXPOSE 8010
CMD ["python", "-m", "uvicorn", "service:app", "--host", "0.0.0.0", "--port", "8010", "--no-access-log", "--limit-concurrency", "8"]
