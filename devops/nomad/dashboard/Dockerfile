FROM ghcr.io/tzimmesteam/deals-generator@sha256:904e45320f9e7d45f9a305b010359bf6e149b0971b38e24cabf649e59eae4d99 AS generator
FROM python:3.13-slim-bookworm

RUN pip install --no-cache-dir pg8000==1.31.5 pyarrow==21.0.0
COPY --from=generator /app /usr/local/bin/deals-generator

WORKDIR /app
COPY scripts/portfolio.py scripts/portfolio.py
COPY devops/apps/portfolio.yml devops/apps/portfolio.yml
COPY devops/nomad/dashboard/server.py devops/nomad/dashboard/uploads.py ./

ENV PYTHONPATH=/app/scripts \
    PYTHONUNBUFFERED=1 \
    POSTGRES_USER=zimmes_reader \
    POSTGRES_PASSWORD=zimmes_reader \
    S3_ENDPOINT=http://minio:9000 \
    S3_REGION=us-east-1 \
    S3_ACCESS_KEY_ID=minioadmin \
    S3_SECRET_ACCESS_KEY=minioadmin \
    S3_USE_PATH_STYLE=true \
    S3_RAW_BUCKET=raw
USER 65532:65532
EXPOSE 8091
CMD ["python", "server.py"]
