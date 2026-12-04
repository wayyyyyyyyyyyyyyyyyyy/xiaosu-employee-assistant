FROM python:3.12-slim

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --python 3.12

COPY xiaosu ./xiaosu
COPY examples ./examples
COPY scripts ./scripts

RUN useradd -m -u 1000 user \
    && mkdir -p /app/runtime /app/logs \
    && chown -R user:user /app

USER user
ENV HOST=0.0.0.0 PORT=8765
EXPOSE 8765

CMD ["/app/.venv/bin/python", "-m", "xiaosu.web.launch"]
