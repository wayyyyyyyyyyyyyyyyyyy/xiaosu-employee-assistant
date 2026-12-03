FROM python:3.12-slim

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --python 3.12

COPY xiaosu ./xiaosu
COPY examples ./examples
COPY scripts ./scripts

ENV HOST=0.0.0.0 PORT=8765
EXPOSE 8765

CMD ["uv", "run", "--no-sync", "python", "-m", "xiaosu.web.launch"]
