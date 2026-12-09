# syntax=docker/dockerfile:1
# One image for any combination of the three packages.
#   docker build -t fair-ledger .                                       # all three
#   docker build --build-arg PACKAGES="ledger_core points_predict" .    # core + points only
# Pick the app at run time with FLE_APP (default: ledger_core.app:app).

FROM python:3.12-slim AS build
ARG PACKAGES="ledger_core points_predict licensed_gaming"
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY ledger_core/ ledger_core/
COPY points_predict/ points_predict/
COPY licensed_gaming/ licensed_gaming/
RUN python -m venv /opt/venv \
 && for p in $PACKAGES; do /opt/venv/bin/pip install "./$p"; done

FROM python:3.12-slim
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FLE_APP=ledger_core.app:app \
    FLE_AUTO_CREATE_SCHEMA=false \
    FLE_MIGRATE_ON_START=true \
    PORT=8000
COPY --from=build /opt/venv /opt/venv
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/entrypoint.sh \
 && useradd --system --uid 10001 --no-create-home app
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz', timeout=2)"
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
