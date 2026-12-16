# The API image for Cloud Run (step 13): system J′, the int8 MiniLM and Qdrant Cloud.
# No torch: onnxruntime and tokenizers only. Build with `make image`.

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never HF_HOME=/app/.hf
WORKDIR /app
# The dependencies from uv.lock first: this layer is reused while only src/ changes
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-editable --no-install-project --extra cloud --extra tracing
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable --extra cloud --extra tracing
COPY data/processed/chunks.jsonl data/processed/chunks.jsonl
# The model at its pinned Hub commit, and every passage's vector in .cache/embeddings:
# the in-process search when Qdrant fails starts without embedding the corpus. The Hub
# writes some cache files readable by their owner only: make them readable by all.
RUN .venv/bin/python -m actwise.retrieval.index --embedder ft-int8 --cache-only \
    && chmod -R a+rX .hf

FROM python:3.12-slim
ARG APP_VERSION=dev
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PROFILE=cloud APP_VERSION=$APP_VERSION \
    HF_HOME=/app/.hf HF_HUB_OFFLINE=1
RUN useradd --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY --from=build /app/.hf .hf
COPY --from=build /app/data data
# Writable: the model replies are cached under .cache/llm
COPY --from=build --chown=app /app/.cache .cache
USER app
CMD ["sh", "-c", "exec uvicorn actwise.api.app:app --host 0.0.0.0 --port ${PORT:-8080}"]
