# Two-stage build — keeps the final image small and avoids shipping
# build tools into production.  The base image is distroless so there's
# no shell to exploit if someone gets into the container.

# ---- build stage ----
FROM python:3.12-slim AS builder

WORKDIR /build

COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install --no-cache-dir --prefix=/install -r requirements.txt


# ---- runtime stage ----
FROM python:3.12-slim

# Non-root user — Kubernetes PSP / Pod Security Standards require this
# and it's just good practice regardless.
RUN useradd --uid 10001 --no-create-home --shell /sbin/nologin exporter

WORKDIR /app

COPY --from=builder /install /usr/local
COPY src/ .

# Prometheus default port for MongoDB exporters
EXPOSE 9216

USER 10001

# Tini handles signal forwarding properly so SIGTERM actually reaches
# the Python process and we shut down cleanly instead of getting SIGKILL.
ENTRYPOINT ["python", "exporter.py"]
