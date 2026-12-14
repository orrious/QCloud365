# QC365 native server components

The application container builds a C++20 extension with pybind11, libpq and
nlohmann/json. Rebuild the app image after changes to native code, including
when using the development Compose override. No extra service, database
migration, port or client upgrade is required. The runtime image omits the
compiler and development headers.

## Request boundary

The HTTP host authenticates the device, checks the pause switch, verifies
the live schema and grants, and locks the layer. It hands the raw request to
C++ while holding an exclusive pool lease. Both sides must link to the same
system libpq. Do not substitute a psycopg2 wheel with a bundled libpq.

The native exchange releases the Python GIL during validation, PostgreSQL
queries, conflict handling, mutation and receipt creation. It never retains
the connection pointer or commits. A failed operation returns through the
host transaction context for rollback. Only committed responses reach clients.
Timeline proposal acceptance uses the same mutation implementation. Pulls
stream JSONB values into an encoded JSON response without building Python
feature objects.

## Notifications

The PostgreSQL listener and subscription authorization stay in the host.
A native Linux eventfd wakes each affected stream. C++ waits on the socket
and eventfd, handles heartbeat deadlines and batches layer hints using the
existing 750–1250 ms window. Device revocation bypasses batching. The host
refreshes project grants and uses wsproto for WebSocket framing over the
existing socket, including direct TLS configurations.

## Verification

Run the repository Compose and Ubuntu suites in a clean checkout with
`bash ci/preflight.sh` after committing. The Ubuntu suite compiles the same
sources and runs QGIS and QField through direct TLS and nginx. See
`benchmarks/README.md` for the separate load test. The earlier point-only
HTTP prototype has a different request path and is not a performance baseline
for this implementation.
