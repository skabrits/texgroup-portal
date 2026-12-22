FROM docker:28-cli AS engine
FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=engine /usr/local/bin/docker /usr/local/bin/docker
COPY requirements.txt .
RUN grep '^psycopg' requirements.txt > runner-requirements.txt \
    && pip install --no-cache-dir -r runner-requirements.txt \
    && pip check && docker --version
COPY runner/__init__.py runner/protocol.py runner/broker.py runner/supervisor.py ./runner/
USER 10002:10001
ENTRYPOINT ["python","-B","-m","runner.supervisor"]
