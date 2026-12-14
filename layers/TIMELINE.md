# Project timeline and review

Rebuild the service and reinstall the two dashboard plugins. Give the service SELECT and TRIGGER on each configured qgis_projects table. History begins with the baseline when tracking starts. Only trusted project authors should be able to write native projects. Protect the database and backups as secrets. Archived native QGZ files can contain database credentials. Clients receive rewritten project XML and local layer files.

* QGIS opens **oneQGIS Timeline** as a dock on the left. Toggle it in the plugin menu. Select a row or enter a timezone-qualified time and choose **View read-only map**. This uses an independent project and map canvas so active edits remain in place.
* QField opens a left drawer through **oneQGIS → Project timeline**. Select a row and choose **View read-only snapshot**.
* In the management UI select **Project timeline** and sign in with a device token. The web view uses a separate active project WebSocket. The management password grants no project access. Choose **Live** to leave history.

Feature and project conflicts appear first. Review the original edit, current state and proposed changes before choosing **Keep current** or **Apply proposal**. The decision applies to the whole held command. Other edits keep syncing. A decision always targets the current database, never a historical package. Refresh after a stale decision. Downloading a historical project creates a detached copy without live project registration.

## API

Use the existing device Bearer credential. POST JSON to `/v2/projects/{id}/timeline`.

| Request | Result |
| --- | --- |
| `{}` | Server time, events newest first, open proposals with versions, enabled action keys |
| `{"before":"2026-12-14T09:00:00Z"}` | Older events, up to 200 plus ties at a transaction boundary |
| `{"at":"2026-12-14T09:00:00Z"}` | Read-only XML, registered layer descriptions and committed feature values in each layer's CRS |
| Same time with `"download":true` | ZIP containing History.qgs and GeoPackages |
| Same time with `"entry":"geojson/snapshot"` | Output from an enabled timeline plugin |

POST to `/v2/projects/{id}/resolve` with `id` (fresh client UUID), `proposal` (conflict ID), `version` (copy the exact value from the conflict) and `choice` (current or proposal). Retry with the same body to recover the original acknowledgment. HTTP 409 requires review. Project decisions require a configured project editor. Current grants apply to both the open project and historical layers. As elsewhere in this prototype, tables with row security are excluded.

Server plugins declare a dedicated entry with source `gis`, a unique owner and triggers `["timeline"]`. Enable it in the management dashboard. The existing container protocol receives the project ID, trigger and a source with format `project-snapshot`. The data contains the authorized snapshot at the requested time. Results are returned directly to the requester as JSON. No global publication is created. The optional GeoJSON worker demonstrates this by counting features. File encoders and CAD workflows belong in separate plugins. Only install trusted workers. The programmatic web hook `oneQGISTimeline.register({id,label,run})` passes a frozen snapshot to trusted page code and returns an unregister function.

## Limits

* This targets managed native projects. The standalone demo and individual layer sessions have no project timeline.
* A deferred trigger stamps a transaction immediately before commit. The stamp is a logical boundary, not PostgreSQL's exact WAL commit timestamp. Rolled-back events disappear. No pre-installation project history is inferred. Layer event lists follow current membership. Snapshot reconstruction checks historical membership against today's catalog. Removed or changed source schemas can prevent reconstruction.
* QGIS renders the historical project. Web and field previews show geometry and attributes with simplified styling and require a common CRS for drawing. Preview requests are limited to 10,000 features per layer. The plugin protocol limits requests and responses to 1 MiB. Full project downloads are built in memory.
* Reviews require connectivity. Clients can retry safely by UUID through REST. Native resolution buttons do not maintain an offline decision queue. Each separately held command is reviewed separately. Constraint violations that still fail remain open.
* Project archives and history grow with use. Benchmark storage, indexing, transaction stamp contention and notification bursts before deployment. No history purge or capacity guarantee is included.
