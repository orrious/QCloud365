# Project timeline and review

Rebuild the service and reinstall the two dashboard plugins. Give the service SELECT and TRIGGER on each configured qgis_projects table. History begins with the baseline when tracking starts. Only trusted project authors should be able to write native projects. Protect the database and backups as secrets. Archived native QGZ files can contain database credentials. Clients receive rewritten project XML and local layer files.

* QGIS opens **oneQGIS Timeline** as a dock on the left. Toggle it in the plugin menu. Select a row or enter a timezone-qualified time and choose **View read-only map**. This uses an independent project and map canvas so active edits remain in place.
* QField opens a left drawer through **oneQGIS → Project timeline**. Select a row and choose **View read-only snapshot**.
* In the management UI select **Project timeline** and sign in with a device token. The web view uses a separate active project WebSocket. The management password grants no project access. Choose **Live** to leave history.

Feature and project conflicts appear first. Review the original edit, current state and proposed changes before choosing **Keep current** or **Apply proposal**. The decision applies to the whole held command. Other edits keep syncing. A decision always targets the current database, never a historical package. Refresh after a stale decision. Downloading a historical project creates a detached copy without live project registration.

## Finding a change

Each active UTC date gets one row. The first page covers seven active dates. **Older** adds earlier dates to the same list. Open conflicts stay above the calendar. Expand a date to see the affected layers, actions, feature IDs, authors and times. Select an event to use its exact transaction timestamp.

Days with more than 20 changes expand by hour. Busy hours expand into 15-minute intervals starting at :00, :15, :30 and :45. The clients skip an intermediate level when it only repeats the parent. For dense intervals, **Load changes** fetches up to 200 events plus the remainder of the last transaction. Expand a layer to see the individual changes. Activity that crosses midnight appears on two dates.

## Offline playback

While connected, open a managed project and select **Cache 30 days** in the timeline. Wait for the coverage dates to appear. A successful download replaces this project's previous history window for this credential. The first available date may be later than 30 days ago if tracking began recently. **Latest** returns to the server. In a disconnected session use **Cached history** in QGIS or **Cached** in QField, using the same profile, service and credential. Select a change to fill in the exact timestamp before opening the read-only view.

QGIS stores project versions and per-feature revisions in a SQLite sidecar. It uses the working copies as schema templates for detached temporary GeoPackages. The default view uses the project design at the selected time. **Use latest cached project style** applies the configuration from the end of the downloaded interval. QField stores a project window in Qt LocalStorage and replays it into the read-only geometry preview. Neither client writes playback data into the live edit queue.

This first implementation requires a manual refresh. Pick a project with the same set of layers throughout the window. Each response supports up to 64 project versions, 10,000 feature states across all layers, and a 16 MiB combined budget for XML and feature records. Oversized requests fail without replacing the last successful download. Each refresh defaults to 30 rolling days. Select **Keep downloaded history** to request coverage from the previous start instead. The size control limits the serialized history window per project to 1–16 MiB. The server drops older transactions first and preserves a reconstruction baseline. If the baseline cannot fit, the previous download stays intact. This budget does not cover the working GeoPackage, SQLite overhead, or pending edits. Keep test data and credentials in separate protected profiles.

## API

Use the existing device Bearer credential. POST JSON to `/v2/projects/{id}/timeline`.

| Request | Result |
| --- | --- |
| `{}` | Server time, events newest first, open proposals with versions, enabled action keys |
| `{"calendar":true}` | Seven active UTC dates. Supply the returned nonempty `before` with `calendar:true` for older dates. Dense quarters carry `count`, `at`, `from` and an exclusive detail cursor `before`. |
| `{"window":{}}` | The last 30 days of authorized project definitions, baseline rows and committed feature changes |
| `{"window":{"start":"2026-12-12T00:00:00Z","end":"2026-12-13T00:00:00Z","bbox":[-76,38,-75,39]}}` | Inclusive interval, optionally filtered by WGS84 west, south, east and north. Intersecting features keep complete geometry. A `leave` ends tile membership. Only `delete` denotes deletion. |
| `{"before":"2026-12-14T09:00:00Z"}` | Older events, up to 200 plus ties at a transaction boundary |
| `{"at":"2026-12-14T09:00:00Z"}` | Read-only XML, registered layer descriptions and committed feature values in each layer's CRS |
| Same time with `"download":true` | ZIP containing History.qgs and GeoPackages |
| Same time with `"entry":"geojson/snapshot"` | Output from an enabled timeline plugin |

For a dense interval send the marker's `before` alone. Keep events at or after its `from`. For further pages use the last returned timestamp as the next exclusive cursor until the marker's count is reached. Window values are JSON text to preserve numeric precision across client runtimes. Replay by commit time, starting with the last visible revision at or before the coverage start. A null value removes the feature from that view.

Run the shared QField and web grouping checks from the repository root with `docker run --rm -v "$PWD:/src:ro" -w /src node:22-alpine node tests/timeline.cjs`. The server and its GeoJSON worker run in C++.

POST to `/v2/projects/{id}/resolve` with `id` (fresh client UUID), `proposal` (conflict ID), `version` (copy the exact value from the conflict) and `choice` (current or proposal). Retry with the same body to recover the original acknowledgment. HTTP 409 requires review. Project decisions require a configured project editor. Current grants apply to both the open project and historical layers. As elsewhere in this prototype, tables with row security are excluded.

Server plugins declare a dedicated entry with source `gis`, a unique owner and triggers `["timeline"]`. Enable it in the management dashboard. The existing container protocol receives the project ID, trigger and a source with format `project-snapshot`. The data contains the authorized snapshot at the requested time. Results are returned directly to the requester as JSON. No global publication is created. The optional GeoJSON worker demonstrates this by counting features. File encoders and CAD workflows belong in separate plugins. Only install trusted workers. The programmatic web hook `oneQGISTimeline.register({id,label,run})` passes a frozen snapshot to trusted page code and returns an unregister function.

## Limits

* This targets managed native projects. The standalone demo and individual layer sessions have no project timeline.
* A deferred trigger stamps a transaction immediately before commit. The stamp is a logical boundary, not PostgreSQL's exact WAL commit timestamp. Rolled-back events disappear. No pre-installation project history is inferred. Layer event lists follow current membership. Snapshot reconstruction checks historical membership against today's catalog. Removed or changed source schemas can prevent reconstruction.
* QGIS renders the historical project. Web and field previews show geometry and attributes with simplified styling and require a common CRS for drawing. Preview requests are limited to 10,000 features per layer. The plugin protocol limits requests and responses to 1 MiB. Full project downloads are built in memory.
* Reviews require connectivity. Clients can retry safely by UUID through REST. Native resolution buttons do not maintain an offline decision queue. Each separately held command is reviewed separately. Constraint violations that still fail remain open.
* Project archives and history grow with use. Benchmark storage, indexing, transaction stamp contention and notification bursts before deployment. No history purge or capacity guarantee is included.
