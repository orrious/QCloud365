# Optional QGIS Server integration

**Decision · Deferred proof of concept**
Reviewed against oneQGIS commit `9b5cfba`. Keep oneQGIS independently deployable. Add QGIS Server for rendering when needed. No change to the current database schema, client protocol or default Compose stack is required to preserve this option. The proposed components below have not been built or tested.

## What to reuse

| Responsibility | Owner |
| --- | --- |
| Native project rendering, symbols, labels, CRS transforms, legends and layout PDFs | QGIS Server WMS GetMap, GetLegendGraphic and GetPrint |
| Feature inspection and standards-based publication | Evaluate GetFeatureInfo, WFS, WMTS and OGC API Features after the read-only pilot |
| Device authentication, grants, revision history, conflict decisions, UUID receipts and offline queues | Existing oneQGIS service and clients |
| PostgreSQL LISTEN, WebSocket subscriptions and notification batching | Existing oneQGIS service |
| Format-specific exports, including CAD | Independent oneQGIS plugins |

QGIS Server uses a request-oriented plugin API. Its server classes require process isolation for concurrent execution. Keeping persistent sockets and sync out of render workers lets the two services scale independently and isolates rendering failures.

## Implementation sequence

### 1. Isolated container and plugin

- Add a proposed `compose.qgis-server.yaml` overlay and `extensions/qgis-server/` build context. Pin a supported QGIS Server image by digest and verify its Python bindings, fonts, SVG assets and compatibility with the tested desktop version. Build and test through containers.
- Keep Nginx as TLS terminator. Route an optional authenticated map path on the same origin to an internal HTTP gateway backed by QGIS Server workers. Use FastCGI if the image exposes only an FCGI socket. Keep oneQGIS REST and WebSocket routing unchanged. Publish no new public ports. Avoid a reverse startup dependency from oneQGIS.
- Package a separate QGIS Server Python plugin with `server=True` in metadata and `serverClassFactory(serverIface)` in its initializer. Register a request filter and a `QgsAccessControlFilter`. Verify the deployment refuses requests if the authorization plugin is absent or fails to load.
- Use separate worker processes with explicit CPU, memory, connection and request limits. Start with one worker, then test at least two. Budget database sessions separately from the oneQGIS request pool.

### 2. Authorize one live map

- Reuse the [device authentication](../native/access.cpp) and [project catalog](../native/app/project.cpp) logic. Add a private authorization call for the requesting device, project ID, operation and requested layers. Require an authenticated, short-lived decision for every request. Reject missing, expired or revoked grants and fail closed if oneQGIS cannot authorize. Never put device tokens or connection strings in URLs or logs.
- Map an authorized opaque project ID to a server-controlled PostgreSQL project URI. Reject client-supplied MAP paths, data sources and external layers. Permit only GetMap and GetLegendGraphic initially. Disable WFS-T and use a dedicated read-only database role. Check every native layer connection uses that role, including embedded project connection settings.
- Use the same trusted native project in PostgreSQL as oneQGIS. Current project discovery requires access to all supported layers. Preserve that restriction. [Layer discovery](../native/catalog.cpp) excludes row-security-enabled tables. PostgreSQL RLS support and identity propagation need a separate design before claiming user-specific row access.
- Compare a two-layer reference rendering with QGIS Desktop at a fixed extent, scale, CRS and DPI. Test missing credentials, partial grants, revoked access, alternate project selection and disabled writes. Disable shared response caching for the pilot.

### 3. Render historical snapshots

- Call the existing [timeline](../layers/TIMELINE.md) endpoint with an exact UTC timestamp and `download=true`. It already produces History.qgs and GeoPackages. Recheck current permissions on historical layers. Extract only expected files into a private, request-specific directory and open the project read-only. Keep historical rendering separate from live project caches and delete temporary data on completion or failure.
- Compare maps before and after a geometry edit, deletion and style change. Confirm historical rendering never consults live source tables or mutates the working copy. Test missing fonts, external assets and unsupported sources explicitly. Add GetPrint only after checking layout dependencies and data exposure.
- Keep the existing timeline preview available when the renderer is disabled or offline. Offer native rendering through the optional integration. Keep CAD-specific behavior in the CAD plugin.

### 4. Update every worker without polling

Use [existing committed project events](../native/app/events.cpp) to signal changes. Verify a project version at request time and after a worker reconnects. Test `QgsServerInterface.removeConfigCacheEntry(path)` in each worker before the next render. Confirm the relevant Python binding and hook ordering in the pinned build. A single worker clearing its cache does not update its peers. If necessary use versioned project paths or recycle affected workers. Test style changes, layer membership changes, direct SQL edits, rollbacks and missed notifications.

Keep project configuration and rendered responses separate. If enabling a response cache later, partition by project, version, data revision, historical cutoff, rendering parameters and authorization scope. Reauthorize before serving cached content. Verify revocation cannot expose a prior image or legend.

### 5. Acceptance and rollback

1. Run the existing Ubuntu QGIS/QField replay and Compose suite with the overlay absent. Confirm no QGIS Server dependency.
2. Run separate opt-in container tests for plugin discovery, live and historical maps, permissions, stale caches and worker restarts. Verify an unavailable renderer leaves synchronization operational.
3. Repeat the [5,000-point benchmark](../benchmarks/README.md) with 100 users, 10 sustained edits per second and bursts of 50. Compare sync alone against concurrent map requests and, later, prints. Record p95/p99 write, visibility and render latency, retry counts, CPU, memory and database sessions. Require matching final state and unique receipts. Agree on latency limits before enabling the feature for users.
4. Roll back by disabling the map route and stopping only the optional services. Retain oneQGIS, its database volume and the existing client packages.

## Official references

- [Server plugins, filters and process model](https://docs.qgis.org/latest/en/docs/pyqgis_developer_cookbook/server.html)
- [PostgreSQL projects and cache strategies](https://docs.qgis.org/latest/en/docs/server_manual/config.html)
- [Server interface and cache hooks](https://api.qgis.org/api/classQgsServerInterface.html)
- [WMS rendering and printing](https://docs.qgis.org/latest/en/docs/server_manual/services/wms.html)
- [WFS transactions](https://docs.qgis.org/latest/en/docs/server_manual/services/wfs.html)
