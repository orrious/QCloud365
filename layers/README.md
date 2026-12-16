# Registered PostGIS layers

oneQGIS can track tables in additional schemas of its connected PostgreSQL database. Registration leaves the table and its application columns in place. Plugin version 0.3 lets each device choose which registered layers to download. Only explicitly granted layers appear in the online catalog.

## Use additional databases on the same PostgreSQL server

Open **PostGIS layers → Add layers** and select **Source database** before selecting **Source schema**. Each database has its own `public` schema. The picker uses PostgreSQL's database list and the runtime login's CONNECT privilege. A listed database still needs to accept that login through its own matching `pg_hba.conf` rule and have PostGIS installed in `public`. The server uses the configured host, port, login, TLS verification and certificate or SCRAM credentials. No setup password is retained.

For example, to use both `Fellsmere.public.roads` and `Appenine.public.roads`, select and add each table separately. Then choose both in **Projects → Create project** or **Edit**. The project definition lives in the managed destination database. Edits and direct SQL writes stay in the original databases. Each source owns the triggers, history, notifications and retry receipts for its layers. A command is atomic within its source database. A project download reads each source separately and cannot guarantee a single instant across databases.

### Database administrator checklist

1. Check CONNECT for the service login and any mapped PostgreSQL roles. If a certificate rule is limited to the oneQGIS database, add matching rules for the source databases with the same client network restrictions and authentication method. Reload the configuration. Do not change the authentication method for unrelated clients.
2. Allow USAGE on the source schema and SELECT and TRIGGER on each table for the service. For edits, grant the relevant table and sequence privileges to the writing role. The role used for OpenID access also needs CONNECT, USAGE and SELECT. The service checks grants on each source.
3. The first link requires a private `oneqgis` schema for history. The DBA can create an empty schema owned by the service login in each source, avoiding a database-wide CREATE grant. If the service already has CREATE it can create this schema during registration. Do not share an existing installation's schema.

Example for a DBA connected to **one** source database, assuming the runtime role is `oneqgis_app`, the database is named `Fellsmere` and the table is `public.roads`. Adjust for the actual names and grants.

```sql
GRANT CONNECT ON DATABASE "Fellsmere" TO oneqgis_app;
CREATE SCHEMA oneqgis AUTHORIZATION oneqgis_app;
GRANT USAGE ON SCHEMA public TO oneqgis_app;
GRANT SELECT, TRIGGER ON public.roads TO oneqgis_app;
```

Browsing never installs tracking objects. Linking individual tables records a baseline and installs tracking triggers. If the source commits and the catalog connection drops, select the same table and retry to reuse its UUID. Whole-schema automatic registration is limited to the main database. The service opens a separate listener for each linked database and uses one connection per source per active request. Budget PostgreSQL connections accordingly.

## Enable discovery

1. The service needs USAGE on the schema and SELECT and TRIGGER on the table. Grant the necessary source-table write privileges and sequence permissions for editing. Keep the database on the private network.
2. Go to **PostGIS layers → Add layers**, choose a schema and select trusted tables. Browsing is read-only. Saving registers the selection and stores it in the database. To include all eligible tables and future additions, explicitly enable automatic registration. Only approve schemas whose owners and DDL writers you trust.
3. **Scan approved schemas** reruns discovery and reports skipped tables. The service also scans at startup and on [database DDL notifications](NOTIFICATIONS.md). Compose deployments can still preapprove entire schemas through `ONEQGIS_SCHEMAS=survey,assets`. Removing a Compose entry leaves dashboard approvals intact.
4. Select the additional layers when issuing a device token. Enable edits only for editors. Existing tokens have no additional access. Revoke and reissue a token to change its layer selection. Layer selection grants full access to the selected rows and columns, subject to the service role's privileges.

Registration takes a write-blocking lock for the initial snapshot and trigger installation. Schedule the first scan of large tables appropriately. Tracking enforces immutable primary keys and prevents TRUNCATE. Removing a schema from the configuration hides it after recreation of the app container. Tracking triggers and history remain in the database. Never disable triggers while writers are active.

## Eligibility

- Ordinary tables with a single integer, text, varchar or UUID primary key. Keys with an identity or default expression are generated by PostgreSQL.
- One 2D PostGIS geometry column with a declared positive SRID. Point, LineString, Polygon and their Multi variants are supported. This stack uses PostGIS in the public schema.
- Additional scalar fields may use the key types above, floating point, numeric, boolean, date, timestamp, timestamptz or JSONB. Generated columns are read-only. PostgreSQL enforces constraints.
- Views, partitions, inheritance and unsupported types are excluded. RLS-protected relations require OpenID mode. Under **PostGIS layers**, expand **Row-level security** to identify protected spatial tables, forced RLS and the number of policies. The list covers readable spatial tables in the approved scan scope. Only administrators receive `rowSecuredLayers` in the settings and scan responses. Enabling RLS removes a layer from the device token catalog. No policies or permissions are modified. oneQGIS checks current metadata and triggers on each request. A changed definition is withheld pending migration. The [OIDC overlay](../deploy/OPENID.md) checks the user’s mapped PostgreSQL privileges.

## API

Use HTTPS, `Authorization: Bearer <device-token>` and JSON. `GET /v2/layers` lists granted layers with IDs, schema, table, columns, key, automatic key flag, geometry field, shape and SRID. The layer ID is independent of the table name. Client-supplied SQL and relation names are never accepted as routing parameters.

Send a pull to `POST /v2/layers/{layer-id}/sync` with the latest revision for each locally applied feature. Start with an empty map.

```json
{"client":"survey","known":{},"conflict":0}
```

The response has a `features` object keyed by primary key string and a `conflicts` array. Each changed feature has `rev`, `ephemeral_id` and `v`. A null value marks a deletion. Otherwise the value contains the source column names, excluding the primary key. Save the highest returned conflict ID alongside the applied revisions. The current implementation uses a 64 KiB request limit and an unpaged response.

To insert into a table with a generated primary key, send a temporary local feature key and a distinct change UUID. Use coordinates in the layer's declared CRS, even when it is projected. For a non-generated key the server inserts the supplied feature key.

```json
{"client":"survey","edits":[{
  "id":"fe683615-3cfe-47d9-a572-e074687ee8e0",
  "uid":"local-42","rev":0,"kind":"insert",
  "changes":{"name":"North gate","shape":{"type":"Point","coordinates":[12,54]}}
}]}
```

Keep both mappings in the successful receipt. `keys` maps the temporary feature key to its permanent database key. `ack` maps the local change UUID to its oneQGIS ephemeral ID. The revision map uses the submitted feature key. Retry an unacknowledged command unchanged to recover the original mappings.

```json
{"keys":{"local-42":"93"},"ack":{"fe683615-3cfe-47d9-a572-e074687ee8e0":"481"},"revisions":{"local-42":1},"held":false}
```

For an update, use a fresh change UUID, the permanent key, the base revision, `kind` of `update` and only changed fields. Include `expected` with the previous values of those fields to protect offline edits. Deletion requires `kind` of `delete` and empty `changes`. A missing row in a client snapshot never requests a deletion.

An edits array is one atomic command within one layer, with at most 64 different features. The service merges independent fields, treating a geometry as a single field. Overlapping edits, stale deletions and immediate constraint violations hold the command for review. A held receipt acknowledges the proposal and supplies no permanent key for a rejected insert. Deferred constraints can still reject the transaction at commit. History, conflict proposals and receipts live in `oneqgis.feature_history`, `oneqgis.feature_conflict` and `oneqgis.receipt`. Direct SQL changes carry the database session identity and transaction ID.

## Client working copies

After upgrading the service and both plugins, issue a device token with the desired layers. In QGIS, expand the layer in oneQGIS Browser or choose Plugins → oneQGIS → Open registered layer…. In QField, select the layer in the welcome picker. The client opens a standalone project for that layer. This does not change any existing shared project.

QGIS uses the authenticated `GET /v2/layers/{layer-id}/copy` endpoint. QField requests a single-use import link via `POST /v2/layers/{layer-id}/tickets`. The service rechecks the grant at redemption. It assembles a relative-path QGIS project, a GeoPackage of the current live features and a JSON field map. No PostgreSQL credentials are embedded. The table's coordinate reference system must have a matching EPSG definition.

Physical GeoPackage attributes use stable local field names. The project supplies display aliases for source columns. Leave internal keys, revisions, the journal and layer IDs intact. For manually keyed tables, supply a unique key at creation. Generated keys remain associated with the original local feature through the sync checkpoint. QGIS queues completed commands before a local save. QField reads committed changes from the GeoPackage journal. Both use the registered layer's sync route, with independent revisions and receipts for each working copy.

The cache is a full-layer snapshot. Test with small layers and separate user profiles. The revision map and edit requests must fit the 64 KiB API limit. Client number precision, complex JSON, geometry-less features, schema migrations and permission changes on cached copies require additional testing. Revoking a token prevents new exchanges but does not erase local files. Drain pending work before changing profiles, resetting a cache or switching identities. A new schema or read/write grant may require a fresh copy.
