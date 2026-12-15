# Live notifications

oneQGIS keeps one PostgreSQL LISTEN connection per service process. Transactional triggers call `pg_notify` when a tracked table, project or conflict changes. A rollback produces no message. Connected applications keep a WebSocket open while a managed project or standalone layer is active. The service looks up membership and grants before routing any hints.

## Upgrading an installation

- Update the app and both plugin packages. The QGIS 3 client needs the matching Qt WebSockets Python binding (`python3-pyqt5.qtwebsockets` on Ubuntu with Qt 5). Stock QField 4.4.1 on Ubuntu includes the QML module.
- For Nginx, update the [proxy include](../deploy/nginx.conf) and reload the proxy. The upgrade needs HTTP/1.1 and the Upgrade and Connection headers. Deploy with WSS on the same HTTPS origin as the REST API. Only the local demo uses WS.
- Grant the service role `TRIGGER` on each native `qgis_projects` table to detect changes from direct PostgreSQL writers. Restart the app to install the hooks. oneQGIS API writes also signal changes directly.
- New Compose databases install [the DDL event trigger](../ci/ddl.sql) on first initialization. To enable automatic discovery on an existing Compose database, run `docker compose exec -T db psql -v ON_ERROR_STOP=1 -U postgres -d oneqgis < ci/ddl.sql` once as a database administrator. This is optional for existing registered layers. Without event-trigger privileges, restart or scan after changes to the schema. Keep elevated privileges out of the service account.

## Connecting an integration

Open `wss://your-host/v2/events`. Send exactly one JSON text frame immediately after the handshake. Authenticate with the same device token used for REST. Keep it out of URLs and logs.

| Open workspace | First frame |
| --- | --- |
| Managed project | `{"token":"…","project":"project UUID"}` |
| Standalone registered layer | `{"token":"…","layer":"layer UUID"}` |
| Demo | `{"token":"…","demo":true}` |

Send the logical project ID from the catalog. The server derives its registered layers and checks access to all of them. The same token may have multiple connections with independent active workspaces. Close the socket when closing a project. Open a new socket for the next one.

| Received text frame | Client action |
| --- | --- |
| `{"type":"access"}` | Recheck the current PostgreSQL grants and visibility of known features. A notification alone never authorizes cache deletion. |
| `{"type":"ready"}` | Reconcile the open workspace from durable local checkpoints, including outstanding edits. |
| `{"type":"layer","layer":"UUID"}` | Synchronize that layer using its incremental REST endpoint. |
| `{"type":"projects","project":"UUID"}` | Check the active project's version and reconcile the design and membership. |
| `{"type":"demo"}` | Synchronize the open demo. |
| `{"type":"settings"}` | Reconcile after a service pause or resume. |

Hints carry no feature data or project XML. Repeated hints can coalesce. Do not treat a hint as a revision or a receipt. PostgreSQL notifications are transient. Always catch up after receiving `ready`, including after a service restart. A PostgreSQL listener failure closes affected sockets, so the same recovery path applies.

The server sends a WebSocket ping every eight seconds and expects a pong before the next ping. Normal WebSocket libraries answer automatically. Clean closes release subscriptions immediately. Silent network failures take up to about 16 seconds to detect. Retry a broken socket with backoff. Check grants and credentials on close code 1008.

The management dashboard shows online devices and their open workspaces on this service instance. Its authenticated event stream is separate from the client WebSocket. Presence is in memory and is not a durable audit log.

## Connection and refresh limits

The service shares up to 12 PostgreSQL sessions per process across REST requests and short WebSocket authorization and project refresh operations. Set `ONEQGIS_POOL_SIZE` in Compose to change it. Leave room for the dedicated LISTEN connection, background tasks, database administration and other replicas. After 3.5 seconds without capacity a request receives HTTP 503. Retry writes with their original change UUID. Each session is reset before reuse. Idle WebSockets hold no database session.

On the first layer notification each subscription schedules a single flush 750–1,250 ms later. Randomized deadlines spread requests across the window. Repeated changes cannot postpone it. Each affected layer still in the active workspace gets one hint. Clients use the existing incremental pull and may skip intermediate values while fetching the latest state. Ready, project changes, disconnects and permission invalidation bypass the delay. Local edit submission remains immediate. Idle subscriptions do not poll.

See the [container benchmark](../benchmarks/README.md) to reproduce the load test.
