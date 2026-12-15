FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    qgis-server-wms=3.40.15+dfsg-1 python3-qgis=3.40.15+dfsg-1 fonts-dejavu-core gunicorn && \
    rm -rf /var/lib/apt/lists/*
ENV HOME=/tmp QT_QPA_PLATFORM=offscreen PYTHONDONTWRITEBYTECODE=1 QGIS_SERVER_LOG_LEVEL=2
WORKDIR /srv
COPY --chmod=644 gateway.py ./
COPY --chown=10001:10001 oneqgis_server ./oneqgis_server
USER 10001:10001
CMD ["gunicorn", "--bind=0.0.0.0:8767", "--workers=2", "--no-control-socket", "--worker-class=sync", "--timeout=30", "--limit-request-line=4608", "--max-requests=200", "gateway:application"]
