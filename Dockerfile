FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Create a non-root user for running the watcher service
RUN useradd --create-home --shell /bin/sh watcher

COPY pyproject.toml README.md config.yaml ./
COPY src ./src

RUN pip install --no-cache-dir . && \
    mkdir -p /app/data && \
    chown -R watcher:watcher /app

USER watcher

ENTRYPOINT ["infer-watcher"]
CMD ["run"]
