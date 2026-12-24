FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY . .
RUN useradd --create-home contable && mkdir -p /datos/soportes && chown -R contable /datos
USER contable
ENV PATH="/srv/.venv/bin:$PATH" PYTHONPATH=/srv CARPETA_SOPORTES=/datos/soportes
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:crear_app --factory --host 0.0.0.0"]
