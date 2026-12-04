# Northstar internal assistant: one image, two processes (Streamlit UI + FastAPI).
# Secrets are NOT baked in: pass them at run time with --env-file .env.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /usr/local/bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    HF_HOME=/opt/hf-cache \
    PYTHONUNBUFFERED=1

WORKDIR /app

# 1. Dependencies first (cached layer). The locked torch wheel makes the image large (several GB).
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# 2. Pre-download the embedding model so the container starts without network.
RUN python -c "from sentence_transformers import SentenceTransformer; \
SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')"

# 3. Application code and the reproducible teaching data.
COPY src ./src
COPY ui ./ui
COPY app.py ./
COPY .streamlit ./.streamlit
COPY data/raw ./data/raw
COPY data/evaluation ./data/evaluation
COPY data/database/company.db ./data/database/company.db
COPY deliverables/evidence ./deliverables/evidence
RUN uv sync --frozen --no-dev

# Persistent, explicit locations (mount a volume here to keep them).
ENV INDEX_DIR=/data/index \
    GENERATED_DIR=/data/generated \
    FEEDBACK_DIR=/data/feedback
VOLUME ["/data"]

COPY docker/start.sh /usr/local/bin/start.sh
RUN chmod +x /usr/local/bin/start.sh && useradd --create-home appuser \
    && mkdir -p /data && chown -R appuser /data /app /opt/hf-cache
USER appuser

EXPOSE 8501 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["start.sh"]
