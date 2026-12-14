#!/bin/sh
set -eu
g++ -std=c++20 -O2 -Wall -Wextra -fPIC -fvisibility=hidden -shared \
    $(python3-config --includes) -I/usr/include/postgresql native/*.cpp -pthread -lpq -lssl -lcrypto -o _oneqgis.so
