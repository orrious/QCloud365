# Shared PostgreSQL projects

Use a trusted QGIS author and a disposable database for this prototype. QGIS saves the authoritative project as a QGZ in the native `qgis_projects` table. QCloud365 reads that table and the registered layer histories. QField can download the complete project without a desktop export.

## Configure the service

1. [Register the source tables](README.md) and give the service database role schema usage and read access to the project table. To enable publishing, also grant update on its `content` and `metadata` columns.
2. In QGIS, use **Project → Save To → PostgreSQL**. Use a dedicated schema per project. Reference registered PostGIS tables directly. Use only trusted project definitions and restrict write access to the schema. Project expressions, actions and external references can affect clients.
3. Set the following variables in the deployment's private Compose environment and run `docker compose up -d --build`. Values are comma-separated and empty by default.

| Variable | Example | Purpose |
| --- | --- | --- |
| QC365_SCHEMAS | survey,assets | Tables eligible for registration |
| QC365_PROJECT_SCHEMAS | routes_project | Schemas to search for qgis_projects |
| QC365_PROJECT_HOSTS | db,db.example.org | Host aliases used by the source layers for this same database |
| QC365_PROJECT_EDITORS | office | Trusted device actor names permitted to publish project sections |

4. Issue a device token with grants for **every** referenced layer. Grant edit access to field and office editors. Anyone with all the layer grants can read the project. The editor list controls design publication separately. Treat devices with an allowlisted actor name as trusted authors.
5. Install the updated plugins from the management UI for your HTTPS origin.

## Work with a project

In QGIS, sign in, refresh **QCloud365** in Browser, expand the project and open the item under it. In QField, sign in from **QCloud365 projects** and choose the same version. Both clients retain the QGIS layer IDs and original field names, tree, renderer, form configuration, relations and settings. Each source has its own GeoPackage, journal and checkpoint. Editing two layers produces separate sync requests. PostgreSQL constraints still apply, including when a child insert reaches the database before its parent.

In QGIS, save local design edits, then choose **Plugins → QCloud365 → Publish project section…**. Select one section at a time. For example, `renderer-v2` controls symbology, `fieldConfiguration` controls widgets, `attributeEditorForm` controls form layout and `relations` contains project relationships. Publish each affected section. Zoom, current extent, layer visibility and temporary filters are excluded. Publishing locks the project row, compares the section to the downloaded baseline and updates only that section. A conflicting edit returns HTTP 409. Open the newest revision, compare both copies and reapply the desired change. An offline author can save locally and publish after reconnecting.

## Automatic project updates

Both clients check the catalog on connection and every 30 seconds while a shared project is open. When the project changes, the current copy stays active while every layer sends its pending edits and checks for conflicts. This includes layers removed from the new definition. Once all layers are synchronized, the client opens the new revision automatically. Each revision retains its own working files and checkpoints.

- In QField, close forms and the project picker and finish digitizing. The plugin checks each GeoPackage journal before requesting a download and again before starting the import.
- In QGIS, finish editing and close edit mode. Unsaved project changes, a locally saved project definition or a working copy created before version 0.5 prevent automatic switching. Publish any desired design changes and open the latest entry in Browser manually in these cases.
- If synchronization fails, a grant is lost or a conflict is recorded, the previous copy remains available. Review any outstanding changes before manually switching. The previous revision stays on disk even after a successful update.

Feature changes use the same registered layer history across versions and projects. Project updates download a complete working copy. Budget local space for both revisions.

## Limits

- This is a full download for small projects. The source must be a QGZ containing one QGS, up to 32 MiB. Only direct, unfiltered, single-use registered vector tables in the same database are supported. Projects with missing grants or unsupported sources are omitted entirely.
- Reserve `geom`, `_qc_fid` and `qc_rev` in the attribute list. Keys are represented locally as text. Test joins and generated keys with your own data. Offline remapping of new parent and child keys across tables is unsupported.
- Embedded QGIS form widgets are supported. External UI files, custom SVGs, auxiliary databases, Python initialization and other bundled resources are outside this checkout. Publishing preserves other archive members on the server.
- The 64 KiB request limit applies to each published section. Conflicts are checked per XML section. Use the authoritative QGIS project to add or remove layers. Existing native QGIS writers can still overwrite the entire project when they save directly.
- Use a separate profile per identity. Revoking access blocks further transfers and leaves downloaded files on the device. Keep the service private.
