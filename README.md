# QCloud365 · One-layer proof of concept

**The tested workflow runs on stock QField 4.4.1 for Linux.** QGIS 3.40.6 gets a Browser provider. QField gets an app plugin that adds a project picker to the welcome screen using the existing `welcomeActionsContainer`. This depends on a named UI component in QField. Future versions may change it.

[Project requirements](REQUIREMENTS.md) · [Ubuntu CI](.github/workflows/qfield.yml)

## Try it on one Linux machine

**Use disposable profiles and synthetic data only.** All QCloud365 requests stay on loopback. QGIS and QField may separately use external services according to their own settings. Any local process can use this demo. It has no user authentication, TLS, per-user database roles or row-level security. Keep the service bound to 127.0.0.1. Never point the demo at a production database.

Use a running PostgreSQL instance with PostGIS available, Python 3 with psycopg2, QGIS and QField. The commands assume the PostgreSQL tools are on PATH and your local PostgreSQL role can create a database and enable PostGIS. Use normal libpq environment variables if needed. Run from this directory.

```bash
createdb qcloud365_demo
export PGDATABASE=qcloud365_demo
psql -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION postgis'
/usr/bin/python3 service.py --init seed
/usr/bin/python3 service.py
```

Run initialization once. The seed project and GeoPackage are bundled, so QGIS is unnecessary for setup. Restart the server with the same PGDATABASE and the final command. Use a new test profile if starting over with a fresh database.

1. **QGIS** — Install `dist/QCloud365-QGIS.zip` through Plugins → Manage and Install Plugins → Install from ZIP. Enable QCloud365. Expand QCloud365 in Browser and open QCloud365 demo. The demo automatically commits completed edit commands on its own working layer. Exit edit mode to receive incoming changes.
2. **QField** — Install `dist/QCloud365-QField.zip` as an app plugin in Settings → Plugins, then enable it. Choose QCloud365 projects on the welcome screen and open the demo. On subsequent launches use the cached copy. The **365** button shows status. Close forms and return to browse mode to receive incoming changes.
3. **Edit** — Change the owner or status of either existing point, or move it. Keep both attributes populated. The two applications maintain separate local working copies. No desktop export or manual transfer is needed.
4. **Offline test** — Stop the REST service. Change the owner of the left point in QField and save the form. Move the right point. Close QField. In a shell connected to the same demo database, execute the following SQL.

```sql
UPDATE qcloud365.points SET status = 'Closed' WHERE uid = '1';
DELETE FROM qcloud365.points WHERE uid = '2';
```

Restart the service and reopen the cached project. The first point should have the new owner and Closed status. The second point stays deleted. Its proposed move is preserved in the database. Check with the following queries.

```sql
SELECT uid, rev, value, actor FROM qcloud365.history ORDER BY uid, rev;
SELECT uid, base_rev, server_rev, fields, proposal FROM qcloud365.conflicts;
```

## How the prototype works

- **Project discovery** uses GET /projects and GET /QCloud365.zip. PostgreSQL holds a static starter package with two points at revision 1. Each client opens the local copy and catches up from history. The table qcloud365.points is authoritative for live features.
- **Capture** uses a PostgreSQL trigger in the same transaction as every insert, update or delete, including direct SQL. An offline device retains its latest local feature values in GeoPackage. QField stores the base revision per point in Qt Quick LocalStorage (SQLite). QGIS uses a JSON checkpoint.
- **Exchange** uses POST /sync after edits and every 900 ms while active. Each client sends two slots containing the base revision and current value. A value is [owner, status, longitude, latitude] or null for deletion. The service reads the original from history, merges independent changes and records incompatible proposals. Clients recheck local values before applying a reply. QField uses QfLayerUtils and QfFeatureModel. QGIS uses PyQGIS.
- **Scope** covers two fixed point IDs, edits and deletions. Do not add features, filter the source, change IDs or replace files. Missing rows represent deletions. The exchange uses full snapshots and a table lock, and can coalesce offline edits. It does not implement a durable per-operation queue, exactly-once replay, live project edits, conflict resolution UI, WebSockets, production authorization or the planned load targets. Network failures and rejected requests share one status. Client names are diagnostic labels.
- **Next test** uses an actual mobile device and native editing gestures. Validate app suspension, incoming edits while a form is open, and recovery after force-close. Android and iOS packaging, plugin availability and device network policies remain unverified.

## Future CAD interoperability

Decision 42 keeps bidirectional CAD synchronization in scope for later. Existing SQL writers can use tracked PostGIS tables. A future adapter can also submit edits through the service without a QGIS project or GeoPackage. Keep entity conversion and drawing state in the adapter. Keep authorization, revisions, merge rules and conflict history in the service and database.

The demo only supports two fixed points. Its full-snapshot deletion convention and XY coordinate array must stay specific to that fixture. For a drawing subset, use explicit deletions, preserve unedited attributes and unsupported geometry, and map stable drawing and entity IDs to source features. Direct SQL tracking captures committed writes. Detecting stale edits before a write requires the adapter to provide the original revision or enforce an equivalent database check.

The Ubuntu replay temporarily supplies a third label to the Python sync function, tests an independent SQL change and rolls back. The HTTP demo still accepts only its two original labels. This checks the shared path, without implementing a CAD client or assuming a particular drawing format.

## Local CI gate


Run from the extracted project directory on an x86-64 machine with Bash, Docker, curl and tar.

```bash
bash ci/ubuntu.sh
```

The command starts a temporary Ubuntu 26.04 container, verifies the stock QField 4.4.1 AppImage against its SHA-256 checksum, and runs the tests as an unprivileged account under Xvfb. Each run creates a PostgreSQL 18 cluster using a private Unix socket. No ports are published. It removes the container on exit. The first run requires internet access and downloads several hundred megabytes. Set `QFIELD_APPIMAGE` to the absolute path of an existing identical AppImage to skip that download.

A zero exit code requires all unit tests and the complete replay to pass. The replay checks the QGIS Browser and QField welcome action, two-way synchronization, offline persistence across a QField restart, direct SQL updates, independent field merging and a single stored move/delete conflict. It waits for each expected state and fails on timeout. QField runs unmodified. Test actions are injected into a temporary plugin copy. Android is outside the gate.

The optional GitHub Actions workflow in `.github/workflows/qfield.yml` invokes this same command. Its Ubuntu 24.04 runner hosts the Ubuntu 26.04 test container. No hosted runner or repository is required locally.

## Run the tests without Docker

The Linux replay requires a display, PyQGIS and a stock QField executable. It starts its own loopback service on port 8765, so stop any running demo first. It initializes a new database and keeps the results there. Use a fresh database name ending in _test on each run. Temporary client profiles are removed automatically.

```bash
/usr/bin/python3 -m unittest discover -s tests -v
createdb qcloud365_test
export PGDATABASE=qcloud365_test
psql -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION postgis'
export QFIELD=/absolute/path/to/QField.AppImage
/usr/bin/python3 tests/replay.py
```

The test uses the real QGIS Browser model and native edit commands. In a temporary profile it enables a test copy of the QField plugin with timers that activate its controls and invoke the QField feature model. It runs the application binary unchanged. It checks values through both clients and queries history and conflicts. This is API-level automation, with no touch or mouse simulation. Timeouts are defined in tests/replay.py and tests/qgis_smoke.py.

Run `python3 package.py` to regenerate the plugin archives. The optional `make_project.py` utility uses PyQGIS to rebuild the initial template in a new directory. Only use it when developing the demo.
