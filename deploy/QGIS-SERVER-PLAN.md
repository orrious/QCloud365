# Optional read-only QGIS Server maps

Add `compose.qgis-server.yaml` to the oneQGIS deployment. Keep all existing overlays, the same project name, hostname, environment and volumes. For a new installation with [OpenID](OPENID.md) behind nginx, use the following after configuring your identity provider.

```sh
docker compose -f compose.yaml -f compose.oidc.yaml -f compose.qgis-server.yaml up -d --build --wait
```

Follow [database setup](DATABASE.md) for a new instance or a deployment using the bundled database. Keep nginx forwarding HTTP and WebSocket upgrades to the oneQGIS app. The optional worker is a separate QGIS Server installation with a Python server plugin. It has no published port, PostgreSQL credentials or OAuth tokens. Leave a separate standalone QGIS Server independent. Do not publish copies of protected projects through its /ows/ endpoint.

## Open a project

Use **Open map** in Projects or **Open live map** or **Open historical map** on the timeline. Share the browser URL. The project UUID is also in the authenticated `GET /v2/projects` catalog.

- `/maps/<uuid>` opens a live, read-only preview. The active project WebSocket requests a fresh render on project and layer changes.
- `/maps/<uuid>?at=2026-01-02T15:04:05.123456Z` pins the project design and feature data to the chosen UTC instant. Use the timeline link to preserve the exact timestamp.
- In OpenID mode the browser uses a same-origin Secure, HttpOnly session cookie. A missing or expired session starts the existing authorization code and PKCE flow through `/signin` and returns to the project and revision. No additional callback registration is needed. A timeline login also opens a map session. Sign-out revokes that oneQGIS session. The admin login grants no map access. Without OpenID the viewer prompts for an issued oneQGIS token.
- WMS clients use `/maps/<uuid>/wms` with an `Authorization: Bearer` header on every request. Missing or expired credentials produce HTTP 401. No browser cookies or sign-in redirects are used for WMS. Include `AT` as an encoded UTC timestamp for history. Use the layer names from GetCapabilities. The supported WMS 1.3.0 subset is GetCapabilities, GetMap and GetLegendGraphic. PNG maps support up to 2048 × 2048 pixels. Client-supplied project paths, external styles, WFS and writes are rejected.

## Data and trust boundaries

The C++ app checks the caller's current permissions and reads the PostgreSQL project and authorized features in one transaction. The historical path uses the same snapshot code as timeline downloads. Current PostgreSQL grants and row policies apply to both in OpenID mode. Restricted projects use the existing sanitized layer definitions, which can omit styling. Encrypted-only projects cannot be materialized. The database connection is released before rendering.

Each render sends a fresh, filtered project and local feature tables over the internal Docker network. The app never forwards user credentials. The renderer reconstructs an isolated project with read-only OGR layers, symbols and labels. It skips private journals, macros, external sources and joins. The browser receives an image. No public project file, second publishing step or shared image cache is involved. The renderer needs trusted project authors, including authors of expressions and symbology. Use only the isolated network and temporary filesystem from the overlay.

The preview fits visible features in Web Mercator. It is not a full desktop project renderer. Custom fonts, remote assets, layouts and complex layer dependencies can differ. Each request materializes the authorized tables, even for small map extents. The renderer accepts at most 32 visible layers, 32 MiB compressed and 96 MiB expanded. Test representative projects and concurrency before enabling this on large installations. Renderer failure leaves synchronization and the original timeline preview available.

## Verification

`bash ci/ubuntu.sh` exercises direct TLS, OpenID sign-in and browser return, PostgreSQL grants and row policies, live and historical rendering after feature and style edits, and QGIS and QField replay. `bash ci/qgis-server.sh` is an additional optional Compose test for a clean disposable checkout. It uses a generated fixture, stops the renderer and checks the app health. To disable maps remove the maps overlay, recreate the app with the remaining overlays and stop the renderer. Preserve database and configuration volumes.


## Before a larger rollout

Compare layouts, fonts and expression behavior with representative QGIS Desktop projects. Benchmark simultaneous rendering and sync with 100 active users on one layer, 10 sustained edits per second and bursts of 50. Measure render latency, database connection use, memory, synchronization delay and retry counts. Keep any future PDF or feature-query endpoints behind the same authorization boundary. CAD exports remain independent timeline plugins.

## Official references

- [Server plugins, filters and process model](https://docs.qgis.org/latest/en/docs/pyqgis_developer_cookbook/server.html)
- [PostgreSQL projects and cache strategies](https://docs.qgis.org/latest/en/docs/server_manual/config.html)
- [Server interface and cache hooks](https://api.qgis.org/api/classQgsServerInterface.html)
- [WMS rendering and printing](https://docs.qgis.org/latest/en/docs/server_manual/services/wms.html)
- [WFS transactions](https://docs.qgis.org/latest/en/docs/server_manual/services/wfs.html)
