# oneQGIS · Offline PostGIS synchronization

**The tested workflow runs on stock QField 4.4.1 for Linux.** QGIS 3.40.6 gets a Browser provider. QField gets an app plugin that adds a project picker to the welcome screen using the existing `welcomeActionsContainer`. This depends on a named UI component in QField. Future versions may change it.

[Local deployment handoff](deploy/HANDOFF.md) · [Sync v2 protocol](SYNC.md) · [Project requirements](REQUIREMENTS.md) · [Ubuntu CI](.github/workflows/qfield.yml)

## Native server components

The [C++20 server](native/README.md) runs as `/app/oneqgis-server`. The configuration helper, server and optional GeoJSON worker all run without a Python interpreter. The QGIS desktop plugin and the test fixture builder use PyQGIS. QField uses QML. The Python test suite and load generator run in separate containers.

## User sign-in

[Configure OpenID Connect](deploy/OPENID.md) for QGIS, QField and the web timeline. The optional Compose overlay uses system-browser sign-in, PKCE, automatic session renewal and approved PostgreSQL roles. The base stack uses local accounts with device tokens.

## Audit logging

[Follow the application log](deploy/AUDIT.md) for JSON records on stdout, event definitions and coverage limits.

## Live synchronization

[WebSocket notifications and proxy setup](layers/NOTIFICATIONS.md) cover PostgreSQL triggers, Nginx and integration clients. The server tracks each connection’s active workspace. Clients receive notifications for the open project and its layers and catch up after reconnecting. Existing deployments need the updated proxy include for WebSocket upgrades.

## Multi-layer projects

The optional [QGIS Server Plugin](deploy/QGIS-SERVER-PLUGIN.md) adds live and historical maps. [Download the ZIP](dist/oneqgis_server.zip) to install it on your existing QGIS Server. The integration is disabled by default.

[Project timeline and conflict resolution](layers/TIMELINE.md) covers the left sidebar, read-only snapshots, review permissions and server plugin actions.

[Set up PostgreSQL project synchronization](layers/PROJECTS.md). Open the same version in QGIS and QField with its symbology, forms, relationships and settings. Authorized design edits sync automatically from QGIS. [Any authorized REST client](layers/PROJECTS.md#rest-integration) can read changes and submit edits with retry protection. Each layer synchronizes edits independently. Clients automatically open a new project revision after pending edits have synchronized and editing has stopped.

## Registered PostGIS layers

[Configure automatic discovery and synchronize additional layers](layers/README.md). The administrator’s schema scan identifies layers with row-level security. [OpenID mode](deploy/OPENID.md) evaluates current PostgreSQL permissions and policies for each user. In **Device access**, select the registered layers to grant when issuing a token. Each layer opens as its own local project.

- **QGIS** — Sign in, refresh **oneQGIS** in Browser and expand a registered layer to download it. Open the project underneath it. You can also choose **Plugins → oneQGIS → Open registered layer…**. After refresh, cached projects open directly.
- **QField** — Open **oneQGIS projects**, sign in and choose a layer. A cached entry can reopen offline. Use **oneQGIS** to sign in again after restarting.

Both clients download a GeoPackage on first use and exchange changes through the layer API thereafter. Use a separate profile per person and service. Back up working copies and checkpoints together. See [client limitations](layers/README.md#client-working-copies) before testing.

## Service plugins

[Install the GeoJSON example or build a new plugin](extensions/README.md). Each worker runs in a separate container. Use **Service plugins** in the management dashboard to enable an entry point, run it and download its latest result. The base stack ships with no workers enabled.

## HTTPS with Docker Compose

**[Use an existing Nginx reverse proxy](deploy/README.md)** by setting `PUBLIC_URL=https://gis.example.org` in `.env` and including [the proxy location](deploy/nginx.conf) in your TLS server block. Your certificates stay on Nginx. For direct HTTPS, [mount your certificate chain and key](deploy/README.md#direct-https-with-mounted-pem-files) with `compose.tls.yaml`.

Use the plugin ZIPs from the authenticated management dashboard for HTTPS. The files in `dist/` target the loopback address. Keep the prototype on a trusted network. See the [production readiness checklist](deploy/READINESS.md) before using real data.

## Run locally

Use Docker Compose v2 and a reachable PostgreSQL 16+ server with PostGIS available. The wizard offers [generated or mounted client certificates and existing or new SCRAM logins](deploy/DATABASE.md#choose-runtime-authentication) over verified TLS. The [database wizard](deploy/DATABASE.md) configures the connection. For an existing bundled deployment, keep the `compose.local-db.yaml` overlay and the original volume.

```bash
docker compose up --build --wait -d
docker compose logs --no-color app | grep setup_required | tail -1
```

1. Open [oneQGIS setup](http://127.0.0.1:8765/). On the welcome screen, sign in as **admin** using the latest `setup_password` from the app logs. The password works once and expires after 15 minutes.
2. Replace the temporary password with a permanent local **admin** password. The PostGIS wizard opens automatically.
3. Enter the PostGIS host, database and runtime role. Supply a separate PostgreSQL setup login and password. Keep **Maintenance database** set to `postgres` unless you need another existing database. Select **Check database**, review the changes and initialize. A preconfigured connection skips this screen.
4. Sign in with the new password. If the database already has a oneQGIS administrator, its existing password remains in effect.

Before changing the password, restart the app for a new temporary password if needed. After the change, resume interrupted setup with your new password. Setup sessions last 15 minutes. The configuration volume holds a salted verifier until the connection is saved. After setup PostgreSQL holds the verifier. A database without a verifier requires first-time setup, including installations previously configured through the environment. Restrict log access and complete setup promptly.

## Manage the server

A new installation has an empty catalog. The validation suites load the two-point project from `tests/fixtures` only after startup. Updating an older installation preserves its database and downloaded files. The old sample is excluded from the catalog. A previously paused service stays paused.

- **Projects** creates native PostgreSQL projects. The default schema is `oneqgis_projects`. To use existing storage, see [Project schemas](layers/PROJECTS.md). Edit the display title, description or selected registered layers. A project's storage name is permanent because the name and schema identify its timeline and cached copies. Deleting a project leaves its source tables and audit history intact. Use a new storage name for a replacement project.
- **Create project** offers a new project or an [import](layers/PROJECTS.md#manage-projects-in-the-browser) from a QGIS file or a project already in PostGIS.
- **PostGIS layers → Add layers** lets administrators choose a database and schema on the same PostgreSQL server. Combine live layers from different databases in a project. **Scan approved schemas** lists what was scanned and why tables were skipped. [Source database permissions and examples](layers/README.md#use-additional-databases-on-the-same-postgresql-server)
- **Users** adds local users or maps OpenID subjects to [approved PostgreSQL roles](deploy/OPENID.md). Disable a user to revoke active sessions. Local users need an issued device token with grants for all project layers. Keep the local HTTP service on loopback.
- **Plugins** provides the QGIS and QField installers for this server and the service plugin controls.
- **Settings** changes the catalog name or pauses synchronization. Direct database changes still enter history while paused.

## Try the clients

Install the ZIPs from **Plugins** on the dashboard. In QGIS use **Plugins → Manage and Install Plugins → Install from ZIP**, then **Plugins → oneQGIS → Sign in**. Refresh oneQGIS in Browser. In QField install the app plugin through **Settings → Plugins**, enable it and open **oneQGIS projects** from the welcome screen. Sign in and choose a project or registered layer. Use separate profiles per person and server.

## How the prototype works

- **Shared projects** use GET /v2/projects. An empty server returns an empty list. The legacy two-point endpoints require an explicitly loaded validation fixture.
- **Capture** uses a PostgreSQL trigger in the same transaction as every insert, update or delete, including direct SQL. An offline device retains its latest local feature values in GeoPackage. QField stores the base revision per point in Qt Quick LocalStorage (SQLite). QGIS uses a SQLite queue. Both clients store local UUIDs and server-issued IDs.
- **Exchange** uses [incremental sync](SYNC.md) for changes, explicit deletes, server receipts and revision-based pulls. Retries of a committed command return its original IDs. Independent fields merge, and conflicts are recorded for review.
- **Scope** includes versioned multi-layer working copies, standalone registered layers and the test-only replay fixture. Production authorization and the planned load targets remain open.
- **Next test** uses an actual mobile device and native editing gestures. Validate app suspension, incoming edits while a form is open, and recovery after force-close. Android and iOS packaging, plugin availability and device network policies remain unverified.

## Future CAD interoperability

Decision 42 keeps bidirectional CAD synchronization in scope for later. Existing SQL writers can use tracked PostGIS tables. A future adapter can also submit edits through the service without a QGIS project or GeoPackage. Keep entity conversion and drawing state in the adapter. Keep authorization, revisions, merge rules and conflict history in the service and database.

The validation fixture uses two fixed points and a fixture-specific XY coordinate array. For a drawing subset, use explicit deletions, preserve unedited attributes and unsupported geometry, and map stable drawing and entity IDs to source features. Direct SQL tracking captures committed writes. Detecting stale edits before a write requires the adapter to provide the original revision or enforce an equivalent database check.

The native database test temporarily supplies a third label to the C++ test fixture sync function, tests an independent SQL change and rolls back. The HTTP fixture still accepts only its two original labels. This checks the shared path, without implementing a CAD client or assuming a particular drawing format.

## Local CI gate


Run from the extracted project directory on an x86-64 machine with Bash, Docker, curl and tar.

```bash
bash ci/ubuntu.sh
```

The command starts a temporary Ubuntu 26.04 container, verifies the stock QField 4.4.1 AppImage against its SHA-256 checksum, and runs the tests as an unprivileged account under Xvfb. Each run creates a PostgreSQL 18 cluster using a private Unix socket. No ports are published. It removes the container on exit. The first run requires internet access and downloads several hundred megabytes. Set `QFIELD_APPIMAGE` to the absolute path of an existing identical AppImage to skip that download.

A zero exit code requires all unit tests and the complete replay to pass. The replay checks the QGIS Browser, QField welcome action, two-way synchronization, offline restart, direct SQL updates, independent field merging and a single stored move/delete conflict. It registers a projected trail layer at runtime, verifies both generated working copies and tests offline merging, database-assigned keys and cross-client deletion. It waits for each expected state and fails on timeout. QField runs unmodified. Test actions are injected into a temporary plugin copy. Android is outside the gate.

The optional GitHub Actions workflow in `.github/workflows/qfield.yml` invokes this same command. Its Ubuntu 24.04 runner hosts the Ubuntu 26.04 test container. No hosted runner or repository is required locally.

## Container development

Rebuild the application after C++ changes. The development override mounts the web UI, client plugin sources and schema scripts. The following commands build the stack and export client installers configured for its public origin.

```bash
docker compose -f compose.yaml -f compose.dev.yaml up --build --wait -d
docker compose exec app /app/oneqgis-server --packages
docker compose exec -T app tar -C /app/dist -cf - oneQGIS-QField.zip oneQGIS-QGIS.zip | tar -C dist -xf -
docker compose down
```

The Ubuntu test container runs the actual QGIS Browser model, native edit commands and stock QField using a temporary plugin copy. The Compose CI job tests the dashboard API, access controls and synchronization settings. The installed plugins run inside their respective GIS clients.

## Checking a commit before pushing

Run `bash ci/preflight.sh` to test HEAD in a temporary checkout. This runs the same Compose and Ubuntu QField suites as GitHub Actions. It uses a separate database, temporary credentials and a dynamically allocated port. Set `QFIELD_APPIMAGE` to an absolute path to reuse a local QField 4.4.1 AppImage. The Ubuntu test verifies its checksum.

To enable the optional pre-push check in a clone without existing hooks, run `git config --local core.hooksPath ci`. The hook checks each outgoing branch tip and reuses the result when the exact commit already passed locally. If you already have a pre-push hook, integrate `ci/pre-push` into it instead. GitHub runs both jobs independently on every push.
