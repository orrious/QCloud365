FROM ubuntu:26.04 AS compiler
WORKDIR /src
RUN apt-get update && apt-get install -y --no-install-recommends g++ python3-dev libpq-dev libboost-dev libssl-dev pybind11-dev nlohmann-json3-dev && rm -rf /var/lib/apt/lists/*
# Compile from a read-only source mount without shipping toolchains.
RUN --mount=type=bind,source=native,target=/src/native sh native/build.sh

FROM ubuntu:26.04
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-psycopg2 python3-wsproto && rm -rf /var/lib/apt/lists/*
# .dockerignore explicitly allowlists the runtime sources.
COPY --chown=10001:10001 . ./
COPY --from=compiler /src/_oneqgis.so /app/
USER 10001:10001
CMD ["python3", "service.py", "--container"]
