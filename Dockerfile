# The bot's production image: Render builds it from GitHub. Two stages:
#   1. build: uv installs the dependencies into /app/.venv (with the build tools).
#   2. final: just Python + the .venv. No uv, no tests, no data, no secrets (see .dockerignore).
# Secrets arrive as environment variables on start, never inside the image.

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.8 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# pymupdf 2.x brings its "AI layout" (onnxruntime, numpy, networkx: ~150 MB). Finora reads PDFs by the
# position of the words and never uses it, so it is left out (the tests pass without it).
ARG NO_LAYOUT="--no-install-package onnxruntime --no-install-package numpy --no-install-package networkx \
    --no-install-package pymupdf-layout --no-install-package pymupdf4llm --no-install-package flatbuffers"

# Dependencies first: this layer is reused while uv.lock does not change (faster builds).
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project $NO_LAYOUT
COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable $NO_LAYOUT

FROM python:3.12-slim
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin finora
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PORT=8080
USER finora
EXPOSE 8080
CMD ["python", "-m", "finora.bot", "--webhook"]
