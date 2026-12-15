# Local agent handoff for the private oneQGIS test instance

The deployment task may still be called **Deploy private QCloud365 test instance**. The repository is [orrious/oneQGIS](https://github.com/orrious/oneQGIS). Use `main` containing application commit `7167c37` from `feature/empty-start-qgis-theme`. This update adds the QGIS Server-style catalog, native PostgreSQL project management and a Users tab. It does not require QGIS Server.

## Update the running test instance

1. Identify the checkout, Compose project name, active Compose files, environment file, database volume and private URL used by the running instance. Check `git status -sb` and `git remote get-url origin`. Preserve local edits, credentials, nginx TLS, published ports and any site-specific overrides. If the checkout has diverged, report the differences before replacing anything.
2. Fetch and verify the release. From a clean checkout tracking this repository, run the following.

   ```sh
   git fetch origin main
   git switch main
   git merge --ff-only origin/main
   git merge-base --is-ancestor 7167c37 HEAD
   git rev-parse --short HEAD
   ```

3. Back up the test database before updating. The app initializes its schema on startup. Reuse the existing database, Compose project name and admin credentials. Do not remove volumes, regenerate the existing .env, or load test fixtures. If this is an older QCloud365 database with a different schema, report that mismatch before switching the deployment.
4. Rebuild the app using the existing Compose invocation and its original flags. For example, on a default local deployment with a healthy database, run the following.

   ```sh
   docker compose up -d --build --wait --no-deps app
   docker compose ps
   ```

   Keep all active overlays. In particular, an [OpenID deployment](OPENID.md) needs `-f compose.yaml -f compose.oidc.yaml` plus its existing overrides. Omitting the OpenID overlay changes authentication to local device tokens. Leave the [nginx reverse proxy](README.md) in place. Check the private URL's `/ready` endpoint for HTTP 200.

## What to verify

- **Projects** shows a green toolbar, a lime footer and **Create project**. A fresh database shows **No projects yet**. Existing native projects should remain visible. Legacy sample rows may remain in older databases, but the dashboard should no longer show the two-point demo. Use a fresh client profile to exclude old cached downloads.
- **Project storage** defaults to `oneqgis_projects.qgis_projects`. An explicit `ONEQGIS_PROJECT_SCHEMAS` list replaces the default. If creation is unavailable, check that the list includes a writable project table without row-level security. Layer discovery uses `ONEQGIS_SCHEMAS` separately. See [project setup](../layers/PROJECTS.md).
- **Project lifecycle** Create a uniquely named disposable project, edit its title and description, and attach a registered test layer if available. Confirm the title survives a reload. Delete only the disposable project and verify the source table remains. The storage name stays reserved for history.
- **Users** Add a disposable local user or map an OpenID test subject to an already approved PostgreSQL role. Verify disabling the user revokes their session. Leave direct PostGIS login and existing database permissions unchanged. Remove only the disposable mapping. File-managed mappings remain in roles.json.
- **Plugins** Download fresh QGIS and QField installers from the dashboard for this server's URL and authentication mode. Verify a permitted project opens with a test account. Keep unsynced work in existing profiles intact.

The application change passed container checks with QGIS 3.40.15, QField 4.4.1 on Ubuntu, direct HTTPS, nginx TLS termination and Dex. GitHub Actions was manually paused. The local pre-push checks remain enabled. Offline biometric unlock and cache encryption are tracked in [issue #1](https://github.com/orrious/oneQGIS/issues/1).

Report the deployed commit, Compose service health, authentication mode, catalog contents, checks passed or skipped, and any failures with redacted logs. Keep secrets, setup passwords, private URLs and user data out of public GitHub updates.
