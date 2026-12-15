# QGIS Server Plugin

oneQGIS works without QGIS Server. The optional plugin adds live project maps, read-only timeline maps and WMS to an existing QGIS Server. **Plugins → QGIS Server Plugin** in oneQGIS shows whether the integration is configured and provides the ZIP.

## Enable the plugin

Keep your existing project name, database, authentication and TLS options. The example `compose.qgis-plugin.yaml` adds settings and a read-only secret directory to the oneQGIS app. You continue to operate your own QGIS Server.

Use QGIS Server 3.40 with Python plugins, WMS and OGR GeoPackage support. Workers must process one request at a time. The plugin registers a private API and leaves unrelated services and access filters in place. The ordinary WMS endpoint alone cannot accept oneQGIS snapshots.

**Trust boundary.** Each request gets a new temporary project. The plugin runs with the QGIS Server process permissions. Only enable it for trusted project, style and expression authors. Restrict network access to the private API.

1. Download `oneqgis_server.zip` from **Plugins → QGIS Server Plugin** or [dist](../dist/oneqgis_server.zip). Extract it under the existing worker's `QGIS_PLUGINPATH` and check that `oneqgis_server/metadata.txt` is directly inside that directory. On Docker, bind-mount the extracted directory read-only into the plugin search path. Preserve any existing plugins.
2. Generate one secret in the Compose directory, then securely copy the same file to the QGIS Server host. Keep both copies outside the plugin directory. Grant read access to the oneQGIS app (UID 10001) and QGIS worker on their respective hosts. Keep the directory private and traversable by the app.
   ```sh
   mkdir -p qgis-server-tls
   (umask 077 && openssl rand -hex 32 > qgis-server-tls/plugin.key)
   ```
3. Set `ONEQGIS_QGIS_SERVER_KEY_FILE` in the QGIS Server worker environment to its own absolute key path. Restart all workers. The plugin verifies an HMAC-SHA256 signature over the JSON body before unpacking the snapshot. It accepts a signed timestamp within 60 seconds of its clock. Replays within that interval are possible. Keep clocks synchronized and restrict network access. Do not log bodies or signatures. Rotate the key on both sides together, then restart both services.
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
5. Set `ONEQGIS_QGIS_SERVER_URL=https://maps.internal.example/oneqgis/render` in the app's Compose environment. For a different secret directory set `ONEQGIS_QGIS_SERVER_DIR`. For private trust roots place the CA bundle alongside the key and set `ONEQGIS_QGIS_SERVER_CA_FILE=/run/oneqgis/qgis-server/ca.crt`. The app verifies the certificate and host and does not follow redirects.
6. Start the app, retaining any other site-specific overlays. For example, with OpenID and TLS terminated by Nginx, use
   ```sh
   docker compose -f compose.yaml -f compose.oidc.yaml -f compose.qgis-plugin.yaml up -d --build --wait
   ```
   Open a project and a historical revision with an authorized user. Check the normal WMS service too. If the private API is unavailable, rendering fails without falling back to an unfiltered WMS service.

## Example for a containerized QGIS Server

Merge this fragment into your existing QGIS Server Compose project. Substitute your current service name and plugin directory. This example assumes the worker already searches `/srv/qgis/plugins` through `QGIS_PLUGINPATH`. Keep the worker's other environment settings and mounts. Ensure the worker user can read the key.

```yaml
services:
  qgis-server:
    environment:
      ONEQGIS_QGIS_SERVER_KEY_FILE: /run/secrets/oneqgis-plugin.key
    volumes:
      - ./oneqgis_server:/srv/qgis/plugins/oneqgis_server:ro
      - ./secrets/plugin.key:/run/secrets/oneqgis-plugin.key:ro
```

## Disable the plugin

Omit `compose.qgis-plugin.yaml` and recreate the app with your other Compose files. To uninstall the plugin from QGIS Server, remove the `oneqgis_server` directory, remove its private proxy route and restart the QGIS Server workers. Keep the database and configuration volumes.

## Open a project

Use **Open map** in Projects or **Open live map** or **Open historical map** on the timeline. Share the browser URL. The project UUID is also in the authenticated `GET /v2/projects` catalog.

- `/maps/<uuid>` opens a live, read-only preview. The active project WebSocket requests a fresh render on project and layer changes.
- `/maps/<uuid>?at=2026-01-02T15:04:05.123456Z` pins the project design and feature data to the chosen UTC instant. Use the timeline link to preserve the exact timestamp.
- In OpenID mode the browser uses a same-origin Secure, HttpOnly session cookie. A missing or expired session starts the existing authorization code and PKCE flow through `/signin` and returns to the project and revision. No additional callback registration is needed. A timeline login also opens a map session. Sign-out revokes that oneQGIS session. The admin login grants no map access. Without OpenID the viewer prompts for an issued oneQGIS token.
- WMS clients use `/maps/<uuid>/wms` with an `Authorization: Bearer` header on every request. Missing or expired credentials produce HTTP 401. No browser cookies or sign-in redirects are used for WMS. Include `AT` as an encoded UTC timestamp for history. Use the layer names from GetCapabilities. The supported WMS 1.3.0 subset is GetCapabilities, GetMap and GetLegendGraphic. PNG maps support up to 2048 × 2048 pixels. Client-supplied project paths, external styles, WFS and writes are rejected.

## Data and trust boundaries

The C++ app checks the caller's current permissions and reads the PostgreSQL project and authorized features in one transaction. The historical path uses the same snapshot code as timeline downloads. Current PostgreSQL grants and row policies apply to both in OpenID mode. Restricted projects use the existing sanitized layer definitions, which can omit styling. Encrypted-only projects cannot be materialized. The database connection is released before rendering.

The app sends a filtered project and local feature tables to the QGIS Server Plugin. It never forwards user credentials. The plugin reconstructs an isolated project with read-only OGR layers, symbols and labels. It skips private journals, macros, external sources and joins. The browser receives an image.

The preview fits visible features in Web Mercator. Custom fonts, remote assets, layouts and complex layer dependencies can differ from QGIS Desktop. Each request materializes the authorized tables, even for small map extents. The plugin accepts up to 32 visible layers, 32 MiB compressed and 96 MiB expanded. Test representative projects and concurrency before enabling this on large installations. Synchronization and the original timeline preview remain available if QGIS Server is offline.

## Verification

`bash ci/ubuntu.sh` installs the ZIP on a FastCGI worker and verifies request signatures through HTTPS. It checks live and historical maps, OpenID, PostgreSQL grants and row policies, and compares the ordinary WMS response before and after using the plugin.

## Before a larger rollout

Compare layouts, fonts and expression behavior with representative QGIS Desktop projects. Benchmark simultaneous rendering and sync with 100 active users on one layer, 10 sustained edits per second and bursts of 50. Measure render latency, database connection use, memory, synchronization delay and retry counts. Keep any future PDF or feature-query endpoints behind the same authorization boundary. CAD exports remain independent timeline plugins.

## Official references

- [Server plugins, filters and process model](https://docs.qgis.org/latest/en/docs/pyqgis_developer_cookbook/server.html)
- [PostgreSQL projects and cache strategies](https://docs.qgis.org/latest/en/docs/server_manual/config.html)
- [Server interface and cache hooks](https://api.qgis.org/api/classQgsServerInterface.html)
- [WMS rendering and printing](https://docs.qgis.org/latest/en/docs/server_manual/services/wms.html)
- [WFS transactions](https://docs.qgis.org/latest/en/docs/server_manual/services/wfs.html)
