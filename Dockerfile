FROM ubuntu:26.04
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-psycopg2 python3-wsproto && rm -rf /var/lib/apt/lists/*
COPY --chown=10001:10001 service.py journal.py engine.py transport.py access.py admin.py schema.sql package.py ./
COPY --chown=10001:10001 layers/ layers/
COPY --chown=10001:10001 integrations/ integrations/
COPY --chown=10001:10001 web/ web/
COPY --chown=10001:10001 seed/ seed/
COPY --chown=10001:10001 tests/ tests/
COPY --chown=10001:10001 qgis/ qgis/
COPY --chown=10001:10001 qfield/ qfield/
USER 10001:10001
CMD ["python3", "service.py", "--container"]
