FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN grep -E '^(psycopg|PyYAML|pydantic)' requirements.txt > iam-requirements.txt \
    && pip install --no-cache-dir --requirement iam-requirements.txt \
    && pip check \
    && python -c "import yaml, pydantic, psycopg"
COPY portal/__init__.py portal/db.py portal/config.py portal/iam.py portal/account_removal.py portal/permissions.py portal/registry.py portal/access_help.py ./portal/
COPY config/portal.yaml ./config/
COPY iam/*.py ./iam/
USER 10001:10001
ENTRYPOINT ["python", "-IBu", "/app/iam/agent.py"]
CMD ["serve"]
