FROM python:3.14-slim AS base
WORKDIR /app
ENV PYTHONUNBUFFERED=1 TZ=Asia/Shanghai
# playwright 的 node 驱动需要 libatomic1（slim 镜像里没有）
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && playwright install --with-deps chromium
COPY *.py ./
COPY collectors ./collectors
COPY templates ./templates
COPY static ./static
COPY omp ./omp
COPY data/exchange_terms.json /app/default_terms.json
RUN python -B -c "import pipeline, newsflash, worker, weekly, export_xlsx; assert pipeline.REGISTRY"
EXPOSE 8800
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8800"]

FROM base AS research
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      amd64) arch=x64; sha=41b67a43f18a7cd33cc0dd772a4fa042cd20ab6c57e6bd451ff6dbe55a7978d8 ;; \
      arm64) arch=arm64; sha=afd6884b192290d02ff79008e891cabee326dea23e853af549aff8ce88064566 ;; \
      *) exit 1 ;; esac && \
    python -c "import urllib.request; urllib.request.urlretrieve('https://github.com/can1357/oh-my-pi/releases/download/v18.2.0/omp-linux-$arch','/usr/local/bin/omp')" && \
    echo "$sha  /usr/local/bin/omp" | sha256sum -c - && chmod 0555 /usr/local/bin/omp && omp --version
