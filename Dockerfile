FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY bot.py groq.py mail.py main.py sorter.py store.py ./
# profile.md and /data are mounted when it runs, so nothing private is in the image
ENV DB_PATH=/data/inbox.db PYTHONUNBUFFERED=1
USER 1000:1000
CMD [".venv/bin/python", "bot.py"]
