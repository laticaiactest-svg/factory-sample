# The preview image of the notes app. Build from the repo root: docker build -f apps/notes-api/Dockerfile .
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.7 /uv /usr/local/bin/
WORKDIR /app
COPY . .
RUN uv sync --frozen --no-dev --package notes-api
EXPOSE 8000
CMD ["uv", "run", "--no-sync", "uvicorn", "notes_api.app:app", "--host", "0.0.0.0", "--port", "8000"]
