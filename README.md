# oneQGIS · Offline PostGIS synchronization

**The tested workflow runs on stock QField 4.4.1 for Linux.** QGIS 3.40.6 gets a Browser provider. QField gets an app plugin that adds a project picker to the welcome screen using the existing `welcomeActionsContainer`. This depends on a named UI component in QField. Future versions may change it.

[Sync v2 protocol](SYNC.md) · [Project requirements](REQUIREMENTS.md) · [Ubuntu CI](.github/workflows/qfield.yml)

## Native server components

The [C++20 server](native/README.md) runs as `/app/oneqgis-server`. The configuration helper, server and optional GeoJSON worker all run without a Python interpreter. The QGIS desktop plugin and the standalone demo project builder use PyQGIS. QField uses QML. The Python test suite and load generator run in separate containers.

## User sign-in

[Configure OpenID Connect](deploy/OPENID.md) for QGIS, QField and the web timeline. The optional Compose overlay uses system-browser sign-in, PKCE, automatic session renewal and approved PostgreSQL roles. The base stack retains the local device-token demo.

## Audit logging

[Follow the application log](deploy/AUDIT.md) for JSON records on stdout, event definitions and coverage limits.

## Live synchronization

[WebSocket notifications and proxy setup](layers/NOTIFICATIONS.md) cover PostgreSQL triggers, Nginx and integration clients. The server tracks each connection’s active workspace. Clients receive notifications for the open project and its layers and catch up after reconnecting. Existing deployments need the updated proxy include for WebSocket upgrades.

## Multi-layer projects

[Optional QGIS Server integration plan](deploy/QGIS-SERVER-PLAN.md) records the deferred rendering proof of concept.

[Project timeline and conflict resolution](layers/TIMELINE.md) covers the left sidebar, read-only snapshots, review permissions and server plugin actions.

[Set up PostgreSQL project synchronization](layers/PROJECTS.md). Open the same version in QGIS and QField with its symbology, forms, relationships and settings. Authorized design edits sync automatically from QGIS. [Any authorized REST client](layers/PROJECTS.md#rest-integration) can read changes and submit edits with retry protection. Each layer synchronizes edits independently. Clients automatically open a new project revision after pending edits have synchronized and editing has stopped.

## Registered PostGIS layers

[Configure automatic discovery and synchronize additional layers](layers/README.md). The administrator’s schema scan identifies layers with row-level security. [OpenID mode](deploy/OPENID.md) evaluates current PostgreSQL permissions and policies for each user. In **Device access**, select the registered layers to grant when issuing a token. Each layer opens as its own local project. The original two-point demo remains available separately.

- **QGIS** — Sign in, refresh **oneQGIS** in Browser and expand a registered layer to download it. Open the project underneath it. You can also choose **Plugins → oneQGIS → Open registered layer…**. After refresh, cached projects open directly.
- **QField** — Open **oneQGIS projects**, sign in and choose a layer. A cached entry can reopen offline. Use **oneQGIS** to sign in again after restarting.

Both clients download a GeoPackage on first use and exchange changes through the layer API thereafter. Use a separate profile per person and service. Back up working copies and checkpoints together. See [client limitations](layers/README.md#client-working-copies) before testing.

## Service plugins

[Install the GeoJSON example or build a new plugin](extensions/README.md). Each worker runs in a separate container. Use **Service plugins** in the management dashboard to enable an entry point, run it and download its latest result. The base stack ships with no workers enabled.

## HTTPS with Docker Compose

**[Use an existing Nginx reverse proxy](deploy/README.md)** by setting `PUBLIC_URL=https://gis.example.org` in `.env` and including [the proxy location](deploy/nginx.conf) in your TLS server block. Your certificates stay on Nginx. For direct HTTPS, [mount your certificate chain and key](deploy/README.md#direct-https-with-mounted-pem-files) with `compose.tls.yaml`.

Use the plugin ZIPs from the authenticated management dashboard for HTTPS. The files in `dist/` target the loopback demo. Keep the prototype on a trusted network. See the [production readiness checklist](deploy/READINESS.md) before using real data.

## Run the local HTTP demo

Use Docker with Compose v2 on Linux. Start in the repository root. No host Python or database installation is needed.

```bash
sh ci/config.sh
docker compose up --build --wait -d
```

Run the configuration script once. It builds a small C++ container to generate separate PostgreSQL passwords for the database owner and application role. The script creates a local, Git-ignored `.env` file with owner-only permissions and refuses to overwrite it. Keep this file with your deployment.

The database initializes its roles only on the first start. The default Compose project is `oneqgis`. PostgreSQL uses database `oneqgis`, schema `oneqgis`, and application role `oneqgis_app`. Data persists in `oneqgis_pgdata` with no published database port. The configuration variables use the `ONEQGIS_` prefix.

On first start, retrieve the temporary setup password from Docker logs on a trusted terminal.

```bash
docker compose logs --no-color app | grep admin.setup_required | tail -1
```

Open [oneQGIS management](http://127.0.0.1:8765/). Enter the latest `setup_password` and choose a new password for **admin**. Sign in with your new password. The temporary password expires in 15 minutes and works only for setup. If it expires, run `docker compose restart app` and check the logs again.

PostgreSQL stores the salted password verifier. Restarting or replacing the container with the same database preserves it. There is no administrator password setting in Compose. A database without a verifier requires first-time setup, including installations previously configured through the environment. Restrict log access and complete setup promptly.

Use the dashboard to inspect changes and conflicts, set the catalog name or pause synchronization. Existing cached projects keep their local names. Direct database changes still enter history while paused.

**Local proof of concept only.** Use synthetic data and disposable profiles. The local demo uses HTTP Basic authentication on loopback. The service requires a device token for client access. Each token covers the demo and any selected layers. Keep separate profiles per person. Cached copies survive sign-out and revocation.

## Try the clients

Use **Device access** in the dashboard to issue one token per person and device. Enter a short unique ID for the actor, select **Allow edits** for editors and store the token securely when it appears. Readers may pull updates. The service rejects their edits. A token expires after 30 days and can be revoked immediately. The dashboard never retrieves its plaintext again. The plugins hold the token in memory for the current session. Re-enter it after a restart to resume synchronization.

Install both version 0.9.0 plugins from this server’s dashboard using fresh client profiles. This release starts with a new database and separate offline stores. It does not import previous deployments, credentials or pending edits.

1. **QGIS** — Install `oneQGIS-QGIS.zip` through Plugins → Manage and Install Plugins → Install from ZIP. Enable oneQGIS. Choose Plugins → oneQGIS → Sign in and paste the token. Refresh and expand oneQGIS in Browser and open oneQGIS demo. Completed commands enter the local queue immediately. QGIS controls when the working layer is saved. Exit edit mode to receive incoming changes.
2. **QField** — Install `oneQGIS-QField.zip` as an app plugin in Settings → Plugins, then enable it. Choose oneQGIS projects on the welcome screen, enter the token and open the demo. On subsequent launches use the cached copy. The **oneQGIS** button shows status and lets you sign in again. Close forms and return to browse mode to receive incoming changes.
3. **Edit** — Change the owner or status of either existing point, or move it. Keep both attributes populated. The two applications maintain separate local working copies. No desktop export or manual transfer is needed.
4. **Offline test** — Run `docker compose stop app`. Change the owner of the left point in QField and save the form. Move the right point. Close QField. In `docker compose exec db psql -U oneqgis_app -d oneqgis`, execute the following SQL.

```sql
UPDATE oneqgis.points SET status = 'Closed' WHERE uid = '1';
DELETE FROM oneqgis.points WHERE uid = '2';
```

Run `docker compose start app` and reopen the cached project. The first point should have the new owner and Closed status. The second point stays deleted. Its proposed move is preserved in the database. Check with the following queries.

```sql
SELECT uid, rev, value, actor FROM oneqgis.history ORDER BY uid, rev;
SELECT uid, base_rev, server_rev, fields, proposal FROM oneqgis.conflicts;
```

## How the prototype works

- **Shared projects** use GET /v2/projects. The original demo uses GET /projects and GET /oneQGIS.zip. PostgreSQL holds a static starter package with two points at revision 1. Each client opens the local copy and catches up from history. The table oneqgis.points is authoritative for live features.
- **Capture** uses a PostgreSQL trigger in the same transaction as every insert, update or delete, including direct SQL. An offline device retains its latest local feature values in GeoPackage. QField stores the base revision per point in Qt Quick LocalStorage (SQLite). QGIS uses a SQLite queue. Both clients store local UUIDs and server-issued IDs.
- **Exchange** uses [incremental sync](SYNC.md) for changes, explicit deletes, server receipts and revision-based pulls. Retries of a committed command return its original IDs. Independent fields merge, and conflicts are recorded for review.
- **Scope** includes versioned multi-layer working copies, standalone registered layers and the original two-point demo. Production authorization and the planned load targets remain open.
- **Next test** uses an actual mobile device and native editing gestures. Validate app suspension, incoming edits while a form is open, and recovery after force-close. Android and iOS packaging, plugin availability and device network policies remain unverified.

## Future CAD interoperability

Decision 42 keeps bidirectional CAD synchronization in scope for later. Existing SQL writers can use tracked PostGIS tables. A future adapter can also submit edits through the service without a QGIS project or GeoPackage. Keep entity conversion and drawing state in the adapter. Keep authorization, revisions, merge rules and conflict history in the service and database.

The demo only supports two fixed points. Its XY coordinate array is specific to the fixture. For a drawing subset, use explicit deletions, preserve unedited attributes and unsupported geometry, and map stable drawing and entity IDs to source features. Direct SQL tracking captures committed writes. Detecting stale edits before a write requires the adapter to provide the original revision or enforce an equivalent database check.

The native database test temporarily supplies a third label to the C++ demo sync function, tests an independent SQL change and rolls back. The HTTP demo still accepts only its two original labels. This checks the shared path, without implementing a CAD client or assuming a particular drawing format.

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
