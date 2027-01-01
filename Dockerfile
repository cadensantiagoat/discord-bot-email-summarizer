FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
# the search model is part of the image, so the bot never downloads anything while it runs
ENV MODEL_DIR=/app/models
RUN .venv/bin/python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/app/models')" \
    && chmod -R a+rX /app/models
ENV HF_HUB_OFFLINE=1
COPY bot.py groq.py mail.py main.py rag.py sorter.py store.py ./
# profile.md and /data are mounted when it runs, so nothing private is in the image
ENV DB_PATH=/data/inbox.db PYTHONUNBUFFERED=1
USER 1000:1000
CMD [".venv/bin/python", "bot.py"]
