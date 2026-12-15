# Optional read-only QGIS Server maps

Choose one deployment mode. Keep your existing project name, database, authentication and TLS options. **Plugins → QGIS Server** in oneQGIS shows the configured mode and provides the standalone installer, including when rendering is disabled.

| Mode | Compose files to add | What runs |
| --- | --- | --- |
| Disabled (default) | None | oneQGIS with sync, timeline and offline support |
| Existing server | `compose.qgis-existing.yaml` | oneQGIS calls your existing QGIS Server over private HTTPS |
| Bundled server | `compose.qgis-server.yaml` | oneQGIS starts a dedicated QGIS Server worker on an internal network |

Use only one renderer overlay. To switch away from the bundled worker, stop and remove just the `qgis-server` service using the previous Compose files. Recreate `app` with the selected files. Preserve all volumes. Remove the standalone plugin and restart the server workers if retiring the existing-server integration.

## Existing QGIS Server

Use a QGIS Server 3.40 installation with Python plugins, WMS and OGR GeoPackage support. Workers must process one request at a time. No separate oneQGIS renderer container or project publishing step is required. The plugin registers a QGIS Server API. It leaves unrelated services and access filters in place. Your ordinary WMS endpoint alone cannot accept oneQGIS snapshots.

**Trust boundary.** Each request gets a new temporary project. The plugin runs inside the host worker with its permissions. Use the bundled option if you need process isolation or if project authors, styles, expressions or other installed plugins cannot be trusted there. Restrict access to the private API even when credentials are configured.

1. Download `oneqgis_server.zip` from **Plugins → QGIS Server** or [dist](../dist/oneqgis_server.zip). Extract it under the existing worker's `QGIS_PLUGINPATH` and check that `oneqgis_server/metadata.txt` is directly inside that directory. On Docker, bind-mount the extracted directory read-only into the plugin search path. Preserve any existing plugins.
2. Generate one secret in the Compose directory, then securely copy the same file to the QGIS Server host. Keep both copies outside the plugin directory. Grant read access to the oneQGIS app (UID 10001) and QGIS worker on their respective hosts. Keep the directory private and traversable by the app.
   ```sh
   mkdir -p renderer-tls
   (umask 077 && openssl rand -hex 32 > renderer-tls/renderer.key)
   ```
3. Set `ONEQGIS_RENDERER_KEY_FILE` in the QGIS Server worker environment to its own absolute key path. Restart all workers. The plugin verifies an HMAC-SHA256 signature over the JSON body before unpacking the snapshot. It accepts a signed timestamp within 60 seconds of its clock. Replays within that interval are possible. Keep clocks synchronized and restrict network access. Do not log bodies or signatures. Rotate the key on both sides together, then restart both services.
4. Expose only the private API over HTTPS to the oneQGIS service. For Nginx, adapt the following location to your **private** TLS server block and existing FastCGI upstream. Replace the example IP with the source address of the app. Keep the existing public routes separate. Block this path on public listeners. Avoid forwarding arbitrary request URIs from a public catch-all to the private API.

   ```nginx
   location = /oneqgis/render {
       allow 192.0.2.10;
       deny all;
       if ($request_method != POST) { return 405; }
       if ($args != "") { return 400; }
       client_max_body_size 45m;
       fastcgi_cache off;
       include fastcgi_params;
       fastcgi_param HTTP_CONTENT_TYPE $content_type;
       fastcgi_pass qgis_backend;
   }
   ```

   Preserve `REQUEST_URI`, `CONTENT_LENGTH` and the `X-OneQGIS-Signature` request header. The standard FastCGI header forwarding must stay enabled. A JSON POST with no signature from an allowed address returns HTTP 403. A missing key returns 503. Do not point the app at the ordinary `/ows` URL.
5. Set `ONEQGIS_RENDERER_URL=https://maps.internal.example/oneqgis/render` in the app's Compose environment. For a different secret directory set `ONEQGIS_RENDERER_DIR`. For private trust roots place the CA bundle alongside the key and set `ONEQGIS_RENDERER_CA_FILE=/run/oneqgis/renderer/ca.crt`. The app verifies the certificate and host and does not follow redirects.
6. Start the app, retaining any other site-specific overlays. For example, with OpenID and TLS terminated by Nginx, use
   ```sh
   docker compose -f compose.yaml -f compose.oidc.yaml -f compose.qgis-existing.yaml up -d --build --wait
   ```
   Open a project and a historical revision with an authorized user. Check the normal WMS service too. If the private API is unavailable, rendering fails without falling back to an unfiltered WMS service.

## Bundled QGIS Server

For a new installation with [OpenID](OPENID.md) behind Nginx, use the following after configuring your identity provider.

```sh
docker compose -f compose.yaml -f compose.oidc.yaml -f compose.qgis-server.yaml up -d --build --wait
```

The bundled worker has no published port, PostgreSQL credentials or OAuth tokens. Only the app and worker should join the internal maps network. Never proxy its private HTTP endpoint. Follow [database setup](DATABASE.md) for a new instance.

## Open a project

Use **Open map** in Projects or **Open live map** or **Open historical map** on the timeline. Share the browser URL. The project UUID is also in the authenticated `GET /v2/projects` catalog.

- `/maps/<uuid>` opens a live, read-only preview. The active project WebSocket requests a fresh render on project and layer changes.
- `/maps/<uuid>?at=2026-01-02T15:04:05.123456Z` pins the project design and feature data to the chosen UTC instant. Use the timeline link to preserve the exact timestamp.
- In OpenID mode the browser uses a same-origin Secure, HttpOnly session cookie. A missing or expired session starts the existing authorization code and PKCE flow through `/signin` and returns to the project and revision. No additional callback registration is needed. A timeline login also opens a map session. Sign-out revokes that oneQGIS session. The admin login grants no map access. Without OpenID the viewer prompts for an issued oneQGIS token.
- WMS clients use `/maps/<uuid>/wms` with an `Authorization: Bearer` header on every request. Missing or expired credentials produce HTTP 401. No browser cookies or sign-in redirects are used for WMS. Include `AT` as an encoded UTC timestamp for history. Use the layer names from GetCapabilities. The supported WMS 1.3.0 subset is GetCapabilities, GetMap and GetLegendGraphic. PNG maps support up to 2048 × 2048 pixels. Client-supplied project paths, external styles, WFS and writes are rejected.

## Data and trust boundaries

The C++ app checks the caller's current permissions and reads the PostgreSQL project and authorized features in one transaction. The historical path uses the same snapshot code as timeline downloads. Current PostgreSQL grants and row policies apply to both in OpenID mode. Restricted projects use the existing sanitized layer definitions, which can omit styling. Encrypted-only projects cannot be materialized. The database connection is released before rendering.

Each render sends a fresh, filtered project and local feature tables to the selected renderer. The app never forwards user credentials. The renderer reconstructs an isolated project with read-only OGR layers, symbols and labels. It skips private journals, macros, external sources and joins. The browser receives an image. No public project file, second publishing step or shared image cache is involved. The renderer needs trusted project authors, including authors of expressions and symbology. For the bundled mode, retain the isolated network and temporary filesystem from the overlay.

The preview fits visible features in Web Mercator. It is not a full desktop project renderer. Custom fonts, remote assets, layouts and complex layer dependencies can differ. Each request materializes the authorized tables, even for small map extents. The renderer accepts at most 32 visible layers, 32 MiB compressed and 96 MiB expanded. Test representative projects and concurrency before enabling this on large installations. Renderer failure leaves synchronization and the original timeline preview available.

## Verification

`bash ci/ubuntu.sh` exercises direct TLS, OpenID sign-in and browser return, PostgreSQL grants and row policies, live and historical rendering after feature and style edits, and QGIS and QField replay. `bash ci/qgis-server.sh` is an additional optional Compose test for a clean disposable checkout. It uses a generated fixture, stops the renderer and checks the app health. The Ubuntu suite also installs the standalone ZIP on a FastCGI worker, verifies request signatures through HTTPS, runs the map tests and compares the ordinary WMS response before and after rendering. Preserve database and configuration volumes.


## Before a larger rollout

Compare layouts, fonts and expression behavior with representative QGIS Desktop projects. Benchmark simultaneous rendering and sync with 100 active users on one layer, 10 sustained edits per second and bursts of 50. Measure render latency, database connection use, memory, synchronization delay and retry counts. Keep any future PDF or feature-query endpoints behind the same authorization boundary. CAD exports remain independent timeline plugins.

## Official references

- [Server plugins, filters and process model](https://docs.qgis.org/latest/en/docs/pyqgis_developer_cookbook/server.html)
- [PostgreSQL projects and cache strategies](https://docs.qgis.org/latest/en/docs/server_manual/config.html)
- [Server interface and cache hooks](https://api.qgis.org/api/classQgsServerInterface.html)
- [WMS rendering and printing](https://docs.qgis.org/latest/en/docs/server_manual/services/wms.html)
- [WFS transactions](https://docs.qgis.org/latest/en/docs/server_manual/services/wfs.html)
