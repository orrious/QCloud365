# oneQGIS native runtime

Docker compiles the standalone C++20 server with Boost.Beast, OpenSSL,
libpq, SQLite, libzip, pugixml, libcurl, wslay and nlohmann/json.
The image starts `/app/oneqgis-server` directly. It carries the QGIS plugin
sources for download. Only the desktop client executes PyQGIS code.

The separate Docker target `config` runs a static [C++20 helper](../ci/config.cpp)
as an unprivileged user. [The setup script](../ci/config.sh) disables networking
and Docker log capture for this container. The bundled database owner's password uses 24
bytes from Linux `getrandom`, encoded as 48 hexadecimal characters. The
`--test-secret` option supplies a disposable password for the CI setup test.
The server generates its own temporary administrator password on first start. Runtime PostgreSQL connections require [mutual TLS](../deploy/DATABASE.md#runtime-certificate).

## Process and connection lifecycle

The executable installs the schema under a PostgreSQL advisory lock,
registers eligible layers and project triggers, starts LISTEN and the plugin
dispatcher, then accepts HTTP connections. Health checks use `--health`.
The deployment supports direct TLS 1.2 or newer and nginx TLS termination.
The proxy must supply the configured Host and the HTTPS scheme.

The server accepts 256 simultaneous connections including dashboard and
WebSocket streams. It closes additional connections at capacity and closes
each HTTP connection after the response. Handshakes and headers share a
15-second deadline. The body gets a separate 15 seconds. Headers are
limited to 32 KiB, commands to 64 KiB and settings to 2 KiB. Supply
Content-Length for uploads. Chunked requests are unsupported.

## Database and sync

The libpq request pool defaults to 12 slots and waits up to 3.5 seconds.
A lease opens a transaction, applies local timeouts and rolls back on
failure. DISCARD ALL clears session state before reuse. Unusable connections
are discarded. The notification listener and plugin dispatcher keep their
own sessions. WebSocket authorization releases its lease before streaming.

Requests check the live layer definition, triggers and grants before
and after locking a table. All edits in one command commit together.
Feature edits, project changes and review decisions share UUID locks and
actor-bound receipts. Responses and administrative audit records follow
commit. The [OpenID Connect overlay](../deploy/OPENID.md) authenticates people and
maps users and groups to PostgreSQL roles. The base stack uses local users and device tokens.
Both configurations exclude RLS-enabled tables.

## Working copies and history

The initial download and historical export paths generate SQLite GeoPackages
in memory from authorized PostGIS history. Native project XML keeps forms,
relationships and styles, replaces database URIs with relative paths and
adds private local journals. Subsequent sync transfers deltas and receipts.
Timeline previews use the selected transaction boundary. A grouped review
reads the base and current revisions together and locks keys in sorted order.

## Notifications and extensions

PostgreSQL notifications wake affected clients through eventfd. The server
batches layer hints for 750–1250 ms and immediately handles revocation.
Project changes refresh the authorized subscription. wslay handles WebSocket
framing on the native channel. The optional GeoJSON worker runs as an
independent C++ container without database credentials. Only installed
manifest entries can select a worker. Network calls run outside transactions.

## Verification

Run `bash ci/preflight.sh` on a clean commit. Compose tests the deployment
image from a separate checks container. The Ubuntu replay build includes
test-only failure injection and contract checks via ONEQGIS_REPLAY.
It runs stock QGIS and QField over direct TLS and nginx. The release build
omits the test commands and injection hooks.
