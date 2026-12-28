FROM python:3.12-slim
COPY src/dtao_live/deploy/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore --only-binary=:all: --require-hashes -r /tmp/requirements.lock
COPY src /app/src
COPY rules /app/rules
COPY viewer /app/viewer
COPY docker/make_config.py docker/run_service.py /app/docker/
RUN chmod -R a+rX /app
RUN useradd --uid 10001 --no-create-home dtao && mkdir -p /data/work /data/out /data/status /data/facts && touch /data/work/.dtao-live-folder && chown -R dtao /data
ENV PYTHONPATH=/app/src:/app/rules DTAO_FACTS=/data/facts PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER dtao
WORKDIR /data
CMD ["python", "-u", "/app/docker/run_service.py"]
