# Local agent handoff for the private oneQGIS test instance

## A 403 at Check database

For an existing deployment, inspect the running oneQGIS image and recent Docker logs locally before changing privileges. On the database setup screen, match the request ID with the most recent `access.denied` for `/admin/database`. Never forward raw logs, cookies, passwords, keys or connection strings. This read-only example prints only diagnostic fields and assumes the app container is named `oneqgis`.

```sh
docker logs --since 1h oneqgis 2>&1 | jq -Rc 'fromjson? | select(.event=="access.denied" and .route=="/admin/database") | {request_id,status,auth,reason,setup_step,sqlstate}' | tail -1
```

- For `postgres_permission` or SQLSTATE `42501`, use the reported setup step and corresponding PostgreSQL log entry to identify the rejected operation. Check the setup account separately from the runtime login. Generated mTLS needs a setup superuser. Avoid changing HBA or granting privileges based on a generic HTTP status.
- For `setup_session`, sign in again in the wizard with the local admin password. A restart, a newer setup sign-in or the 15-minute timeout invalidates a session. If it repeats immediately, check cookie delivery, the public hostname and whether a proxy routes requests to different instances.
- For `request_origin`, compare the public URL with the forwarded Host and HTTPS protocol. For `setup_unavailable`, open the home page and check whether setup is already complete.
- Older builds omit `reason`. A denial with `auth=setup` and no SQLSTATE points to setup state or the session. A denial without `auth` indicates a host or proxy check. If no request reached oneQGIS, inspect the proxy access log.

## First-run setup and optional project maps

Use the latest validated `main` checkout. For a custom Compose stack, identify its oneQGIS service and [verify PostGIS DNS from inside that container](DATABASE.md#check-the-postgis-connection-from-oneqgis). Review [PostgreSQL authentication options](DATABASE.md#choose-runtime-authentication) first. The administrator chooses between generated or mounted certificates and an existing or new SCRAM login. Preserve the complete configuration volume. Keep keys and passwords out of chat and source control. **Leave the database and runtime login for the administrator to choose in the [PostGIS wizard](DATABASE.md).** Do not generate a new .env, run createdb or load sample data. Keep the existing private URL, nginx TLS and authentication overlays. For maps, install the [QGIS Server Plugin](QGIS-SERVER-PLUGIN.md) on the site's existing QGIS Server. Keep existing WMS services intact. Restrict the signed HTTPS endpoint to the oneQGIS app.

If this is an existing bundled installation, preserve the original Compose name, database volume and credentials. Add `-f compose.local-db.yaml` after `-f compose.yaml` for that installation. Use a separate Compose project and loopback port to test first-run setup alongside it. Do not replace a working database.

## Update the running test instance

1. Identify the checkout, Compose project name, active Compose files, environment file, database volume and private URL used by the running instance. Check `git status -sb` and `git remote get-url origin`. Preserve local edits, credentials, nginx TLS, published ports and any site-specific overrides. If the checkout has diverged, report the differences before replacing anything.
2. Verify the selected branch contains `web/welcome.html`, `web/database.html` and `compose.qgis-plugin.yaml`. Inspect local changes before updating the checkout.
3. Back up the test database before updating. The app initializes its schema on startup. Reuse the existing database, Compose project name and admin credentials. Do not remove volumes, regenerate the existing .env, or load test fixtures. If this is an older QCloud365 database with a different schema, report that mismatch before switching the deployment.
4. Rebuild with the site's original Compose project, environment file and overlays. Keep nginx TLS. Use `compose.oidc.yaml` for OpenID. Omitting it changes authentication to local device tokens. Add `compose.qgis-plugin.yaml` only after the QGIS Server Plugin is configured. Verify with `docker compose config --services` that a new external-database deployment lists only `app` with or without this overlay.
5. Check the private URL's `/ready` response. HTTP 200 with `{"setup":"database"}` means the wizard is waiting for the administrator. Share the root URL and the log event name `database.setup_required` without sharing the password. Confirm the welcome screen is the only form visible before sign-in. Set the permanent local admin password before connecting PostGIS. If setup is interrupted, resume with that password and keep the configuration volume. Existing administrators retain their credentials. After setup, expect HTTP 200 with `{}`.

## What to verify

- **Map access** Open an authorized project and an earlier revision from the timeline. Confirm that OpenID returns to that revision and reopening it reuses the browser session. Direct WMS without a bearer token should return 401. The separate QGIS Server should have no public route to oneQGIS snapshots.

- **Projects** shows a green toolbar, a lime footer and **Create project**. A fresh database shows **No projects yet**. Existing native projects should remain visible. Legacy sample rows may remain in older databases, but the dashboard should no longer show the two-point demo. Use a fresh client profile to exclude old cached downloads.
- **Project storage** defaults to `oneqgis_projects.qgis_projects`. An explicit `ONEQGIS_PROJECT_SCHEMAS` list replaces the default. If creation is unavailable, check that the list includes a writable project table without row-level security. Layer discovery uses `ONEQGIS_SCHEMAS` separately. See [project setup](../layers/PROJECTS.md).
- **Project lifecycle** Create a uniquely named disposable project, edit its title and description, and attach a registered test layer if available. Confirm the title survives a reload. Delete only the disposable project and verify the source table remains. The storage name stays reserved for history.
- **Users** Add a disposable local user or map an OpenID test subject to an already approved PostgreSQL role. Verify disabling the user revokes their session. Leave direct PostGIS login and existing database permissions unchanged. Remove only the disposable mapping. File-managed mappings remain in roles.json.
- **Plugins** Download fresh QGIS and QField installers from the dashboard for this server's URL and authentication mode. Verify a permitted project opens with a test account. Keep unsynced work in existing profiles intact.

The application change passed container checks with QGIS 3.40.15, QField 4.4.1 on Ubuntu, direct HTTPS, nginx TLS termination and Dex. GitHub Actions was manually paused. The local pre-push checks remain enabled. Offline biometric unlock and cache encryption are tracked in [issue #1](https://github.com/orrious/oneQGIS/issues/1).

Report the deployed commit, Compose service health, authentication mode, catalog contents, checks passed or skipped, and any failures with redacted logs. Keep secrets, setup passwords, private URLs and user data out of public GitHub updates.
