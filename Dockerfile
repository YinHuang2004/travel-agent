# ---- 构建 ----
FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim AS builder
WORKDIR /app

# 先拷依赖清单（利用 Docker 层缓存）
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

# ---- 运行 ----
FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY . .

ENV PATH="/app/.venv/bin:$PATH"
ENV UV_LINK_MODE=copy

# BGE-M3 模型目录由 volume 挂载（镜像不含 2.3GB 权重）
EXPOSE 8200
CMD ["uvicorn", "app.web.main:app", "--host", "0.0.0.0", "--port", "8200"]
