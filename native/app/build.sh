#!/bin/bash
set -euo pipefail
mkdir -p .build
flags=(-std=c++20 -Wall -Wextra -pthread -I/usr/include/postgresql "${OPT:--O2}")
if [[ ${REPLAY:-} == 1 ]]; then flags+=(-DONEQGIS_REPLAY); fi
if [[ ! -f .build/flags || "$(cat .build/flags)" != "${flags[*]}" ]]; then
    printf "%s" "${flags[*]}" >.build/flags
fi
objects=()
for source in native/{access,admin,catalog,channel,http,sync,timeline}.cpp native/app/*.cpp; do
  obj=".build/$(basename "$source").o"
  objects+=("$obj")
  if [[ ! -f "$obj" || .build/flags -nt "$obj" || tests/native_checks.hpp -nt "$obj" || "$source" -nt "$obj" ]] || find native -name '*.hpp' -newer "$obj" -print -quit | grep -q .; then
    g++ "${flags[@]}" -c "$source" -o "$obj"
  fi
done
g++ -pthread "${objects[@]}" -lpq -lssl -lcrypto -lsqlite3 -lzip -lpugixml -lcurl -lwslay -o oneqgis-server
