FROM python:3.12.14-slim
WORKDIR /app

COPY requirements.lock ./
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca; fi; \
    python -m pip install --no-cache-dir --no-deps --only-binary=:all: -r requirements.lock \
    && python -m pip check

COPY code/ ./code/
COPY research/corpus/prosecuted_cases_global_v0.1.json ./research/corpus/
COPY data/cpd_profiles/ ./data/cpd_profiles/
COPY data/evidence_maps/ ./data/evidence_maps/
COPY config/watch-runtime.json ./config/
COPY deploy/launchd/org.sunlight.watch.plist ./deploy/launchd/
COPY scripts/watch_service.py scripts/run_watch_service.py scripts/watch-service scripts/install-watch scripts/uninstall-watch ./scripts/
COPY deploy/watch/Dockerfile ./deploy/watch/

ARG SUNLIGHT_BUILD_COMMIT
RUN python code/build_identity.py write --root /app \
    && mkdir -p /var/lib/sunlight /etc/sunlight

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/code
USER 1000:1000
ENTRYPOINT ["python", "-m", "watch_container"]
