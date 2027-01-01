FROM python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PROOFSEARCH_BUDGET_DB=/var/lib/proofsearch/provider-calls.sqlite3
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates openssl nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 proofsearch \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp proofsearch \
    && install -d -o proofsearch -g proofsearch -m 0700 /var/lib/proofsearch
WORKDIR /app
COPY *.py agent_weights.json ./
COPY static/ static/
COPY tests/ tests/
COPY benchmarks/ benchmarks/
COPY review/ review/
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=10s --timeout=4s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=3).close()"]
CMD ["python", "docker_server.py"]
