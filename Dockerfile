# Imagen del bot para producción: Render la construye desde GitHub. Dos etapas:
#   1. build: uv instala las dependencias en /app/.venv (con las herramientas de compilación).
#   2. final: solo Python + el .venv. Sin uv, sin tests, sin datos, sin secretos (ver .dockerignore).
# Los secretos llegan como variables de entorno al arrancar, nunca dentro de la imagen.

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.8 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# pymupdf 2.x trae su "layout con IA" (onnxruntime, numpy, networkx: ~150 MB). Finora lee los
# PDFs por posición de las palabras y nunca lo usa: se queda fuera (los tests pasan sin él).
ARG NO_LAYOUT="--no-install-package onnxruntime --no-install-package numpy --no-install-package networkx \
    --no-install-package pymupdf-layout --no-install-package pymupdf4llm --no-install-package flatbuffers"

# Primero solo las dependencias: esta capa se reusa mientras no cambie uv.lock (builds más rápidos).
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
