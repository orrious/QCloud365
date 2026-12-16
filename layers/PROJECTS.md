# Shared PostgreSQL projects

Use a trusted QGIS author and a disposable database for this prototype. QGIS saves the authoritative project as a QGZ in the native `qgis_projects` table. oneQGIS reads that table and the registered layer histories. QField can download the complete project without a desktop export.

## Manage projects in the browser

Open **Projects → Create project**. The default installation creates the native table `oneqgis_projects.qgis_projects` on startup. With an explicit `ONEQGIS_PROJECT_SCHEMAS` list, include `oneqgis_projects` to retain that target, or supply existing QGIS project tables. The dashboard needs schema usage, SELECT and the corresponding INSERT, UPDATE or DELETE permissions. It excludes project tables with row-level security. Clients still read those through the mapped user role.

Choose **Create a new project** to start empty or add registered layers. You can change these layers later through **Edit**.

Choose **Import an existing project** to upload a trusted `.qgz` or `.qgs` file or choose **Project in PostGIS**. Choose a **Source database**, a **Source schema** such as `public`, then an **Existing project**. The service looks for ordinary `qgis_projects` tables without row-level security in that database. It needs CONNECT, schema USAGE and table SELECT. Reading a source leaves its table and triggers unchanged. Only include a schema in `ONEQGIS_PROJECT_SCHEMAS` if you want oneQGIS to manage projects there in the main database.

Choose a destination schema and unused name. The copy starts its own project history and shares the registered source tables. Editing features affects all projects referencing those tables. Manage the imported layer structure in QGIS.

Register each PostGIS layer first. Use direct connections to [registered databases](README.md#use-additional-databases-on-the-same-postgresql-server) on this PostgreSQL server, configure any host aliases below, and remove saved passwords, authentication references, duplicate layer sources and SQL filters. Imports strip project macros and form initialization code. Only use trusted projects because expressions, actions and other references may remain. File uploads and expanded content each have a 32 MiB limit. For Nginx, allow 33 MiB on `/admin/projects/import` for the upload and metadata as in [the example](../deploy/nginx.conf).

A role used for OpenID access needs USAGE on the project schema and SELECT on its qgis_projects table as well as grants on the layers. Storage names are stable and remain reserved in the timeline after deletion. Reload the catalog if another writer updated a project before your changes were saved.

## Configure the service

1. [Register the source tables](README.md) and give the service database role schema usage and read access to the project table. To enable design sync, also grant update on its `content` and `metadata` columns.
2. In QGIS, use **Project → Save To → PostgreSQL**. Use a dedicated schema per project. Reference registered PostGIS tables directly. Use only trusted project definitions and restrict write access to the schema. Project expressions, actions and external references can affect clients.
3. Set the following variables in the deployment's private Compose environment and run `docker compose up -d --build`. Values are comma-separated. Only the project schema list has a default.

| Variable | Example | Purpose |
| --- | --- | --- |
| ONEQGIS_SCHEMAS | survey,assets | Tables eligible for registration |
| ONEQGIS_PROJECT_SCHEMAS | routes_project | Schemas to search for qgis_projects |
| ONEQGIS_PROJECT_HOSTS | db,db.example.org | Host aliases used by the source layers for this same database |
| ONEQGIS_PROJECT_EDITORS | office | Trusted device actor names permitted to change the shared design |

4. In [OIDC mode](../deploy/OPENID.md), grant the mapped role access to the project table and **every** referenced layer. For local device access, issue a device token with grants for **every** referenced layer. Grant edit access to field and office editors. Anyone with all the layer grants can read the project. The editor list controls design editing separately. Treat devices with an allowlisted actor name as trusted authors.
5. Install the updated plugins from the management UI for your HTTPS origin.

## Work with a project

In QGIS, sign in, refresh **oneQGIS** in Browser, expand the project and open the item under it. In QField, sign in from **oneQGIS projects** and choose the same project. Each managed project appears once. Reopening resumes the last working copy first so that pending changes can reach the service before an update. Both clients retain the QGIS layer IDs and original field names, tree, symbology, form configuration, relations and settings. Each source has its own GeoPackage, journal and checkpoint. Editing two layers produces separate sync requests. PostgreSQL constraints still apply, including when a child insert reaches the database before its parent.

## Automatic design changes

Authorized QGIS authors edit the project normally. The plugin listens for QGIS project, style, form and relationship change signals. When needed, it writes the managed working QGS so it can read QGIS settings and relationships. This leaves feature edit buffers alone. Each changed section gets a UUID and an entry in the working copy's `design.sqlite`. Reopen the project after restarting to resume delivery.

The service accepts edits from any authorized client. Clients [subscribe to WebSocket notifications](NOTIFICATIONS.md) for their active workspace. QGIS and QField reconcile on connection and after a matching change. QField consumes design changes and edits features. Design authoring is available through QGIS and the REST API.

The service combines edits to separate sections. Within a section, it compares the original, proposed and current XML values. Independent attributes, text and identifiable child elements can merge. Conflicting values and ambiguous lists are held for review. oneQGIS retains the proposal and original receipt. Reusing the UUID with another payload is rejected. An unresolved design conflict holds back automatic project replacement. There is no conflict resolution dialog yet.

## REST integration

Use the same HTTPS origin and bearer device token as for feature sync. Every integration can use these endpoints independently of the QGIS and QField plugins.

1. Read `GET /v2/projects`. Track each logical project by `id`. A version change signals a new definition. The `layers` array maps QGIS `mapId` values to shared layer IDs. Synchronize feature data via [the layer endpoints](README.md).
2. Send `{"known":{}}` to `POST /v2/projects/{id}/sync` for an initial design snapshot. Store the returned `base` and `xml` for each `layer` and `section`. An empty layer ID denotes a project setting. XML uses working-copy data sources. A missing section has empty XML.
3. On subsequent reads send `{"known": {"layer_id": {"renderer-v2": "stored digest"}}}` with all stored digests. Apply `changes` and `removed` before advancing your checkpoint. The response gives the latest state of changed sections and the current `version`. Refresh the catalog to discover layer membership and changes outside these sections. Pull again if the versions differ.
4. To write, send the following fields to the same endpoint. Start with the section returned by the service and change the relevant values. Persist the request before sending. Order edits to the same section by receipt.

| Field | Value |
| --- | --- |
| id | Fresh lowercase UUID for this change |
| layer | QGIS map ID or empty string |
| section | A key from the project's `bases` map |
| base | Digest at the time of editing |
| before | Original XML at the time of editing |
| xml | Proposed section XML |

A success response contains `ack` mapping the UUID to a decimal server ID, `held` and the resulting `base`. Save the receipt locally. On timeout retry the identical request. If held, retain the proposed edit and show the conflict. Pull the latest merged XML using the previous checkpoint before making further edits. The history table `oneqgis.project_history` joins `oneqgis.receipt` on `change_id` for the actor, timestamp, request and receipt. The PostgreSQL project trigger signals direct native QGIS writes. These writes do not produce oneQGIS receipts.

## Switching versions

The active copy stays open while every layer and design queue sends pending edits and checks for conflicts. This includes layers removed from the new definition. When synchronization succeeds, QGIS and QField open the updated project automatically.

- In QField, close forms and the picker and finish digitizing. The plugin checks the journal before requesting a ticket and again before import.
- In QGIS, finish feature editing and close edit mode. Changes outside the supported sections, externally modified files and legacy copies without a verified baseline may require manual review. Use the native PostgreSQL project to add or remove layers.
- If a grant is lost, synchronization fails or a conflict is recorded, the previous copy remains available. Each revision has separate working files and checkpoints. Budget space for a new download.

## Limits

- This is a full download for small projects. The source must be a QGZ containing one QGS, up to 32 MiB. Only direct, unfiltered, single-use registered vector tables in the same database are supported. Projects with missing grants or unsupported sources are omitted entirely.
- Reserve `geom`, `_qc_fid` and `qc_rev` in the attribute list. Keys are represented locally as text. Test joins and generated keys with your own data. Offline remapping of new parent and child keys across tables is unsupported.
- Embedded QGIS form widgets are supported. External UI files, custom SVGs, auxiliary databases, Python initialization and other bundled resources are outside this checkout. oneQGIS preserves other archive members on the server.
- The 64 KiB request limit includes original and proposed XML. Larger edits remain queued. Existing native QGIS writers can still overwrite the entire project when they save directly.
- Use a separate profile per identity. Revoking access blocks further transfers and leaves downloaded files on the device. Keep the service private.
