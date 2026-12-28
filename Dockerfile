FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NETORCH_DATA_DIR=/data \
    NETORCH_SITE_DIR=/site

WORKDIR /app

# iputils-ping for native lightweight ICMP probing on Linux / Raspberry Pi
RUN apt-get update && apt-get install -y --no-install-recommends iputils-ping \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir ".[mcp]"

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"

ENTRYPOINT ["netorch"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8080"]
