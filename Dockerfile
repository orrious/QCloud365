FROM ubuntu:26.04 AS toolchain
WORKDIR /src
RUN apt-get update && apt-get install -y --no-install-recommends g++ libpq-dev libboost-dev libssl-dev nlohmann-json3-dev libsqlite3-dev libzip-dev libpugixml-dev libcurl4-openssl-dev libwslay-dev && rm -rf /var/lib/apt/lists/*

FROM toolchain AS config-compiler
RUN --mount=type=bind,source=ci/config.cpp,target=/src/config.cpp \
    g++ -std=c++20 -Wall -Wextra -Os -static -s config.cpp -o /oneqgis-config

FROM scratch AS config
COPY --from=config-compiler /oneqgis-config /oneqgis-config
USER 10001:10001
ENTRYPOINT ["/oneqgis-config"]

FROM toolchain AS compiler
RUN --mount=type=bind,source=native,target=/src/native bash native/app/build.sh && rm -rf .build

FROM ubuntu:26.04 AS checks
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-psycopg2 python3-wsproto && rm -rf /var/lib/apt/lists/*
RUN --mount=type=bind,target=/source cp -r /source/tests /source/qgis . && chmod -R a+rX tests qgis
USER 10001:10001
CMD ["sleep","infinity"]

FROM ubuntu:26.04 AS runtime
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 libsqlite3-0 libzip5 libpugixml1v5 libcurl4t64 libwslay1 ca-certificates \
    iproute2 iputils-ping bind9-dnsutils postgresql-client-18 && rm -rf /var/lib/apt/lists/*
# The distribution ping requests CAP_NET_RAW at exec time. Strip its file
# capabilities so the app can use an unprivileged ICMP datagram socket.
RUN install -m 0755 /usr/bin/ping /usr/bin/ping.unprivileged && mv /usr/bin/ping.unprivileged /usr/bin/ping
RUN --mount=type=bind,target=/source --mount=from=compiler,source=/src,target=/build \
    install -d -m 0700 -o 10001 -g 10001 /var/lib/oneqgis && \
    cp /build/oneqgis-server /source/schema.sql /source/ci/ddl.sql . && \
    cp -r /source/layers /source/integrations /source/web /source/seed /source/qgis /source/qfield . && \
    mkdir -p extensions/qgis-server && \
    cp -r /source/extensions/qgis-server/oneqgis_server extensions/qgis-server/ && \
    chmod -R a+rX schema.sql ddl.sql layers integrations web seed qgis qfield extensions
ENV ONEQGIS_DATABASE_FILE=/var/lib/oneqgis/connection.json PGSSLROOTCERT=system
USER 10001:10001
CMD ["/app/oneqgis-server"]
