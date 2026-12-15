# oneQGIS native server components

The application container builds a C++20 extension with Boost.Beast, pybind11, libpq, OpenSSL and
nlohmann/json. Rebuild the app image after changes to native code, including
when using the development Compose override. Use a fresh oneQGIS database
and matching plugins. The runtime image omits the
compiler and development headers.

## Request boundary

The native router matches methods and paths, extracts project and layer
references, and supplies redacted audit labels, upload limits, authentication
challenges and response headers. The C++ listener uses Boost.Beast for HTTP
headers and OpenSSL for direct TLS 1.2 or newer. Behind nginx it checks the
configured Host and forwarded HTTPS scheme. C++ dispatches a fixed set of
application callbacks and releases the GIL during network I/O. The existing
Python entry point loads the extension and supplies application,
XML, packaging, plugin and WebSocket protocol callbacks.

Each listener allows 256 concurrent connections, including WebSockets and
dashboard streams. At capacity it closes additional connections. Each HTTP
response closes the connection. Handshakes and request headers share a
15-second deadline and a command body gets a separate 15 seconds. Request
headers are limited to 32 KiB. Send command uploads with Content-Length.
Chunked uploads are unsupported. Bounded command uploads finish before the host
borrows a database connection. Registered layer sync resolves the authorized
layer and executes the command in one native call.

The C++ request pool controls admission, authorization, pause checks, commit
and rollback. Readiness checks, registered layer sync and download tickets
for layers and the demo use explicit libpq transactions. For remaining callbacks the pool
opens a psycopg2 cursor and commits or rolls back through the same driver.
WebSocket authorization borrows from the same pool. The driver still creates
and resets connections for both paths. Pool slots are released before replies,
external timeline actions or long-lived notification sessions.
C++ verifies bearer credentials and download tickets and checks the live
layer definition, triggers and grants before and after locking the table.
Each sync lookup scopes discovery to the registered PostgreSQL relation.
Catalog listing and automatic registration still scan approved schemas.
The extension and psycopg2 must use the same system libpq. Do not install a
psycopg2 wheel with its own bundled libpq.

The current credential adapter preserves existing token digests and device
grants for compatibility. It does not implement OpenID Connect or enforce
per-user PostgreSQL roles. Registration still excludes RLS-enabled tables.

The native exchange releases the Python GIL during validation, PostgreSQL
queries, conflict handling, mutation and receipt creation. The sync engine never retains
the connection pointer. A failed operation rolls back in the request pool. Only committed responses reach clients.
Timeline proposal acceptance uses the same mutation implementation. Pulls
stream JSONB values into an encoded JSON response without building Python
feature objects.

## Timeline and review

C++ reads project history, previews and pending proposals using the authorized
project and layer IDs. A grouped proposal reads current and base revisions in
one query in proposal order. Resolution locks source keys in sorted order and
uses the same mutation code as layer sync. The host checks permissions and
versions, merges project XML and builds historical packages.

Feature commands, project edits and decisions share UUID locks and receipt
checks. A retry by the same actor with the same request returns the original
acknowledgment before checking the current version. The decision, timeline
event and notification commit with the mutations.

## Administration

C++ reads the project settings, counters, latest revisions and recent conflicts
in one PostgreSQL snapshot. It adds the device and layer catalogs on the same
transaction. The host supplies active connections and plugin status. Settings
updates use PostgreSQL character counts and the existing commit boundary.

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
