FROM ghcr.io/tzimmesteam/deals-generator@sha256:904e45320f9e7d45f9a305b010359bf6e149b0971b38e24cabf649e59eae4d99 AS generator
FROM python:3.13-slim-bookworm AS profiles
WORKDIR /app
COPY scripts/portfolio.py scripts/portfolio.py
COPY devops/apps/portfolio.yml devops/apps/portfolio.yml
COPY devops/nomad/dashboard/profiles.py .
RUN PYTHONPATH=scripts python profiles.py

FROM golang:1.25.7-bookworm AS build
WORKDIR /src
COPY devops/nomad/dashboard/go.mod devops/nomad/dashboard/go.sum ./
RUN go mod download
COPY devops/nomad/dashboard/*.go ./
RUN CGO_ENABLED=0 go test ./... && CGO_ENABLED=0 go build -trimpath -o /dashboard .

FROM alpine:3.20
WORKDIR /app
COPY --from=profiles /app/profiles profiles
COPY --from=generator /app /usr/local/bin/deals-generator
COPY --from=build /dashboard /usr/local/bin/dashboard
ENV POSTGRES_USER=zimmes_reader \
    POSTGRES_PASSWORD=zimmes_reader \
    S3_ENDPOINT=http://minio:9000 \
    S3_REGION=us-east-1 \
    S3_ACCESS_KEY_ID=minioadmin \
    S3_SECRET_ACCESS_KEY=minioadmin \
    S3_USE_PATH_STYLE=true \
    S3_RAW_BUCKET=raw
USER 65532:65532
EXPOSE 8091
CMD ["/usr/local/bin/dashboard"]
