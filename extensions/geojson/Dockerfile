FROM ubuntu:26.04 AS compiler
RUN --mount=type=bind,source=worker.cpp,target=/worker.cpp \
    apt-get update && apt-get install -y --no-install-recommends g++ libboost-dev nlohmann-json3-dev && \
    g++ -std=c++20 -O2 -pthread /worker.cpp -o /worker
FROM ubuntu:26.04
COPY --from=compiler /worker /worker
USER 10001:10001
CMD ["/worker"]
