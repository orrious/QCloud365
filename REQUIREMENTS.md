# oneQGIS GIS synchronization service
Working requirements · Draft 47

**Goal** — Office and field staff share the same projects and layers. They can work through connectivity loss, see other users’ committed changes and reconcile conflicting edits without silently losing work.

## Functional requirements

| ID | Expected behavior |
|---|---|
| R1 | PostgreSQL stores the authoritative QGIS project definitions and PostGIS layers. A fieldworker can obtain a project and synchronize from QField without a desktop export, file transfer by hand or running QGIS. |
| R2 | QGIS and QField plugins use authenticated REST over HTTPS for project and feature access. The service enforces permissions on downloads, writes and notifications. Neither client needs database credentials. |
| R3 | Authorized external applications can continue writing directly to managed PostgreSQL tables. Their committed inserts, updates and deletions enter the same history and synchronization stream as service edits, even during a service outage. Rolled-back edits produce no visible changes. |
| R4 | Both clients retain local project data, pending edits and the original revision needed to reconcile each edit. Pending work survives closing and reopening the application offline. |
| R5 | Connected clients receive timely notices of changes to active projects and layers. Adding a layer to a project reaches users subscribed to the project, even if they have never opened that layer. |
| R6 | On startup and reconnection, the service checks watched projects for missed changes. Clients catch up from their last successfully applied state. Repeated delivery must not duplicate edits. |
| R7 | The service compares the original, local and current server values for each changed attribute and geometry. Preserve compatible changes automatically. Show incompatible changes to the user for resolution. Project updates must preserve outstanding edits, including edits to a removed layer. |
| R8 | Users with permission can inspect feature history, including operation, time, revision, changed values, geometry and actor. Record the authenticated user for API edits and the database identity for direct writes. A shared database login alone cannot identify an individual. |

## Acceptance examples

| Starting from the same feature revision | Expected result |
|---|---|
| Office changes owner while field staff change status offline | Keep both changes when the field device reconnects. |
| One person moves a point and another edits its description | Keep the new geometry and description. |
| Both set the same status to the same value | Accept the shared value without prompting. |
| Two users move independent vertices of the same polygon | Keep both moves automatically if the merged polygon is valid. |
| The combined moves cause a polygon to cross itself | Flag the conflict and preserve both edits for review. |
| Both set different statuses or move the point to different locations | Flag the disputed value and retain both alternatives. |
| One person deletes a point while another moves it | Present the deletion and moved point for resolution. |
| A direct SQL edit commits while the service is down | Recover the edit on restart and include it in reconciliation. |

## Proposed implementation choices

- Use PostgreSQL triggers and a separate sync schema to capture changes in the same transaction as the data. Keep application tables free of synchronization columns.
- Use LISTEN/NOTIFY and secure WebSockets for live updates. Recover from durable history when notifications are missed.
- Use GeoPackage for local storage. Validate durable edit tracking and safe application of incoming updates on QField before committing to a plugin-only implementation.
- Evaluate partitioned history with periodic snapshots and incremental changes. Keep storage layout independent of the client API.

## Decision 1 · Immediate synchronization

**Agreed.** Each completed editing operation starts synchronization immediately, without a separate save or publish step. For example, releasing a dragged point submits its final position. Intermediate drag positions stay local. Offline clients queue completed edits durably and synchronize automatically on reconnection. Users can undo edits, and shared changes retain revision history.

Use Microsoft 365 coauthoring as the default behavior where it translates clearly to GIS.

## Decision 2 · Offline coverage

**Agreed.** QGIS and QField cache features on demand as users navigate. Users can also choose to keep a geographic area, an entire layer or the entire project available offline.

## Decision 3 · Concurrent geometry edits

**Agreed.** Automatically merge independent vertex edits to the same line or polygon. Flag incompatible edits to overlapping parts of the geometry or a merge that would produce invalid geometry. Preserve both edits for resolution.

## Decision 4 · Shared boundaries

**Agreed.** The editor or database owns topology rules across features. The service never infers a shared boundary from coincident coordinates or moves a neighboring vertex on its own. It synchronizes the changes actually made and reports any database rejection. Decision 3 concerns merging edits within a single geometry.

## Decision 5 · Atomic edits

**Agreed.** Preserve explicit edit groups supplied by the client and transaction boundaries for direct database writes. If one change in an explicit group conflicts, hold the whole group for resolution while unrelated operations continue. Never infer groups from timing or spatial proximity.

**API finding.** A user action, a layer edit command and a database transaction can cover different sets of changes. [QGIS’s vertex tool](https://github.com/qgis/QGIS/blob/release-4_0/src/app/vertextool/qgsvertextool.cpp#L2699-L2719) creates separate commands per layer. A PyQGIS 3.40.6 GeoPackage test also showed two commands on one layer collapsing into one set of committed geometry changes. [QField’s vertex editor](https://github.com/opengisch/QField/blob/3273b88/src/gui/qml/geometryeditors/QfGeometryEditorVertexEditor.qml#L30-L39) can [commit neighboring layers](https://github.com/opengisch/QField/blob/3273b88/src/core/qffeaturemodel.cpp#L1516-L1520) before saving the edited feature. QField was checked in source only. Neither API provides a universal identifier linking every part of a native edit. Guaranteed grouping across layers requires an explicit boundary supplied by the editing tool or application.

## Decision 6 · Conflict resolution ownership

**Agreed.** Store unresolved conflicts centrally on the server. Any authorized editor, including a supervisor, can review and resolve them in QGIS or QField without access to the originating device.

## Decision 7 · Editing during an unresolved conflict

**Agreed.** Authorized users can continue editing the feature, including the disputed attribute or geometry. Preserve further proposals for the disputed value in the existing conflict until it is resolved. Independent edits continue to synchronize under the grouping rules in Decision 5.

## Decision 8 · Display during a conflict

**Agreed.** While a conflict remains open, QGIS and QField display the latest committed server value with a visible conflict indicator. Authorized users can inspect all proposed values. Submitting a conflicting proposal does not overwrite the committed value.

## Decision 9 · Project-level collaboration

**Agreed.** Automatically merge independent changes to individual shared project properties, including symbology, forms, labels, relationships and project settings. For example, keep both edits when one user changes a layer’s labels and another edits the same layer’s form. Flag incompatible changes to the same property for resolution.

## Decision 10 · Personal and shared map views

**Agreed.** Layer visibility, zoom, map extent and temporary filters are personal by default. Changing them leaves other users’ maps and the shared project definition untouched. Users can explicitly publish a shared view or opt in to following another user’s live view.

**Proposed release scope.** Keep personal view settings out of routine project synchronization from day one. Defer publishing and live following so neither is a dependency for the first release.

## Decision 11 · Data permissions

**Agreed.** PostgreSQL grants and row-level security are authoritative for data access. Apply current permissions when processing offline submissions. Protect history, conflict details and notifications separately because policies on source tables do not automatically cover these channels.

**Proposed implementation.** Authenticate each request and map the verified identity to an approved PostgreSQL role on the server. Deny unmapped requests. Use a restricted pooled login with explicit permission to assume only the approved roles. Use SET LOCAL ROLE inside each transaction and commit or roll back before reusing the connection. Exclude superusers, roles with BYPASSRLS and table owners that bypass policies. Verify policies that depend on session_user because role switching changes current_user only. Record the authenticated actor for auditing even when several users share a role.

## Decision 12 · Authentication

**Agreed.** Authenticate the person using oneQGIS. A device identifies a session and must not own user permissions or authorship. Support any standards-compliant OpenID Connect provider.

**Proposed implementation.** Use the system browser and Authorization Code with PKCE for native clients. Map the verified issuer and subject together to an internal user ID. Use this stable ID for authorship and offline retry ownership. Allow a user to revoke an individual session. Bind pending changes to their original author across sign-outs and account switches.

**Agreed.** Support both existing PostgreSQL usernames and passwords and OpenID Connect single sign-on through the service. Map verified identities to authorized PostgreSQL roles. Both methods follow the same data permissions and row-level security rules in Decision 11.

### Security event logging

**Agreed.** Emit structured security and operational events to container stdout. Cover successful and failed sign-ins, access denials, session and credential lifecycle, changes to user roles and permissions, direct PostgreSQL login grants and removals, password changes and expiry. Include the time, actor, target, action and outcome when known. Never log permanent passwords, session or device tokens, or private keys.

**Administrator setup.** Only the initial, single-use setup password appears in Docker logs. Require sign-in before showing or accepting PostGIS configuration. Use the same setup session to set a permanent password before granting management access. Preserve any existing administrator credentials. Once the administrator sets a password, retain its salted verifier in PostgreSQL and stop emitting setup passwords. Container settings cannot supply or override the administrator password.

**Integration needed.** Collect events from the authority that performs each action. External provider and direct database changes require their own audit sources. Distinguish an actual expiry event from the later rejection of an expired credential.

## Decision 13 · Offline authentication

**Agreed.** If a session expires while offline, allow continued editing for an administrator-configurable period, defaulting to 30 days. After that period, pause further editing until reauthentication. Always preserve unsynchronized edits. Revalidate identity and current permissions before synchronizing.

## Decision 14 · Write access revoked while offline

**Agreed.** After reauthentication, submit affected offline edits to a secure review queue when the user has lost write access. Queue submission grants no write access to the layer. An authorized reviewer can reject the edits or approve and apply them under the reviewer’s current PostgreSQL permissions and row-level security policies. Record the original author and the reviewer. Preserve pending edits locally until the service acknowledges receipt.

## Decision 15 · Database schema changes

**Agreed.** Automatically accommodate compatible schema changes on synchronization. Preserve and flag edits that cannot be applied safely, including values for removed columns or ambiguous renames. Continue synchronizing unaffected edits while preserving the groups defined in Decision 5.

## Decision 16 · Feature identification

**Agreed.** For layers with database-generated primary keys, clients assign temporary local identifiers that survive restarts and remain distinct across offline working copies. On synchronization, PostgreSQL generates the permanent keys. The service returns the mapping so clients can update affected references, including foreign keys on related records. Retrying an insert after a lost response must recover the same mapping without creating a duplicate.

## Decision 17 · Database constraint violations

**Agreed.** PostgreSQL enforces database constraints. If a constraint prevents a synchronized edit from being applied, preserve the rejected edit and register a conflict in the central queue. Any authorized editor can resolve it. Preserve explicit edit groups under Decision 5 and continue synchronizing independent edits.

## Decision 18 · Relationships defined only in QGIS

**Agreed.** The service synchronizes submitted edits without imposing additional referential integrity rules from QGIS project relationships. If an inspection references a deleted asset, accept it when PostgreSQL permits the insert. If a foreign key or other database constraint rejects it, follow Decision 17.

## Decision 19 · Revision history retention

**Agreed.** Retain project and feature revision history indefinitely by default. Administrators can configure retention per project and per layer. Automatic cleanup must preserve revisions needed for pending synchronization or unresolved conflicts.

## Decision 20 · Shared layers across projects

**Agreed.** Synchronize feature changes across all projects referencing the same PostGIS table, subject to each user’s permissions and row-level security. Keep one feature revision history for the underlying table. Each project retains its own symbology, forms and presentation settings.

## Decision 21 · Attachment storage

**Agreed.** Support configurable attachment storage in PostgreSQL, on a filesystem or in S3-compatible object storage. PostgreSQL maintains the links between features and their attachments for every storage option.

## Decision 22 · Attachment synchronization

**Agreed.** Users choose when an edit with attachments becomes visible to others. Synchronization starts immediately in either mode.

- Publish the edit and attachments together once all uploads finish.
- Publish the edit immediately and upload attachments in the background. Show a pending indicator until the uploads finish.

## Decision 23 · Undo synchronized changes

**Agreed.** Undo reverses only the user’s selected change, preserving independent edits by others. Record a successful undo as a new revision. Apply normal conflict detection if another edit has since changed the same value.

## Decision 24 · Undo across sessions

**Agreed.** Undo applies only to the current project session. Closing the project clears the Undo stack. Earlier synchronized changes remain accessible through revision history under Decision 19. Closing the project preserves unsynchronized edits.

## Decision 25 · Layer registration

**Agreed.** When a synchronized project adds a layer backed by a PostGIS table in an administrator-approved schema, automatically register the table and install the required change tracking triggers if database permissions allow. Require administrator approval for tables outside those schemas. Reuse existing registrations when projects share a table.

## Decision 26 · PostgreSQL views

**Agreed.** Allow edits through a PostgreSQL view only when PostgreSQL permits the requested operation for the user and the service can uniquely identify features and reliably track their changes. Otherwise, expose the view as read-only to users with read access.

## Decision 27 · Non-PostGIS layers

**Agreed.** Eligible datasets can be imported into PostGIS for shared editing. Imported tables follow the normal registration and feature synchronization rules. Users can explicitly store files as attachments under Decision 21. Choosing Keep Separate for a local layer leaves the file on the device.

## Decision 28 · Local file layers

**Agreed.** A GeoPackage or shapefile opened as a local reference layer is read-only until imported into PostGIS. Keep the file and its path on the device. Exclude the layer from the saved project and synchronization. Offline copies of managed PostGIS layers remain editable under the existing permissions and offline rules.

## Decision 29 · Standalone access and adding layers

**Agreed.** Users can browse and synchronize authorized PostGIS layers without opening a synchronized project. Whenever a user adds a layer from any data source, offer two choices.

- **Import into oneQGIS project** — Carry out the import. If oneQGIS already has access to the source PostGIS layer, mount it by reference in the selected project. Reuse the existing data and history without copying the table. Apply the existing permissions, registration and view rules. For other sources, follow Decision 27.
- **Keep separate** — Leave the layer out of the saved project. Standalone PostGIS layers retain independent synchronization. Local reference files follow Decision 28.

## Decision 30 · Project storage and layer import destinations

**Agreed.** Store each project definition in its own PostgreSQL schema. For newly imported layers, offer the administrator-configured default schema and allow users to select another authorized destination. Existing accessible PostGIS layers remain in their original schemas and are mounted by reference under Decision 29.

## Decision 31 · Multiple PostgreSQL databases

**Agreed.** A single oneQGIS project can reference layers from multiple registered PostgreSQL databases, including databases on different servers. Mount accessible layers in place and respect each source database’s permissions and row-level security.

## Decision 32 · Partial database availability

**Agreed.** Continue synchronizing independent edits to available databases. Treat layers on unreachable servers as offline and preserve pending changes. Hold any explicit edit group that depends on an unavailable server intact. Automatically reconcile affected layers and retry pending groups when connectivity returns.

## Decision 33 · User identity across databases

**Agreed.** Allow one authenticated oneQGIS identity to map to a different approved PostgreSQL role on each registered server. Users sign in once. Each database enforces its own grants and row-level security for the mapped role.

**Agreed.** Support direct user mappings and identity-provider group mappings on each database server. Combine all approved permissions through PostgreSQL role memberships.

**Agreed.** Preserve existing PostgreSQL login access. Linking, unlinking, provisioning, revoking a oneQGIS session or removing a mapping must never change an existing role’s LOGIN attribute, password, validity period or independently managed memberships. If a role cannot be assumed safely, deny the oneQGIS mapping and leave the database role unchanged.

**Agreed.** Show a **PostGIS login** checkbox next to each user for the selected PostgreSQL server. Administrators can explicitly grant direct login. Track who authorized the change, the affected user and server, the mapped role, the previous and resulting LOGIN attributes and the time. Display the current database state separately from whether oneQGIS manages it.

**Proposed implementation.** Read rolcanlogin from pg_roles. PostgreSQL LOGIN applies to the role across the cluster. Explain that database CONNECT privileges, authentication configuration and credentials still determine whether a connection succeeds. Only a dedicated administration operation may change LOGIN. Check the role identity and current state again at submission, reject stale changes and audit the result. Never modify passwords as a side effect. Disable the checkbox when status is unknown or when a role is shared by multiple users.

**Proposed implementation.** Map an existing approved role when available. Only newly provisioned oneQGIS roles default to NOLOGIN. A separate provisioning process reconciles only oneQGIS-managed memberships from approved direct grants and verified group claims. Reject unapproved roles and privileged membership paths. Never use an identity claim directly as a SQL role name. Keep membership administration out of the request login. Fail closed when membership information is stale, and ensure revocations apply before accepting offline work. Test PostgreSQL policy composition, including restrictive policies, under the resulting user role.

## Decision 34 · Restricted layers

**Agreed.** Open the project with authorized layers available as usual. For each layer the user cannot read, show a lock icon and the label “Authorization Required” in place of its name. Withhold its actual name, source details, metadata and data from the user’s project download and API responses. Preserve the restricted layer in the shared project when the user saves other changes.

## Decision 35 · Revoked read access to cached layers

**Agreed.** Once oneQGIS confirms that read access has been revoked, automatically remove the affected layer data from the user’s local cache and show the restricted-layer placeholder from Decision 34. Securely isolate pending edits for authorized review under Decision 14 before removing the cache. A network outage or expired session alone does not establish revocation.

## Decision 36 · Local data encryption

**Agreed.** Administrators can require application-level encryption of locally cached data for an entire deployment or for individual projects.

**Validation pending.** Verify that QGIS and QField can open and edit protected offline GeoPackages on supported devices.

## Decision 37 · Offline access after expiry

**Agreed.** When the offline editing period in Decision 13 expires, allow read-only access to cached data by default. Administrators can instead require reauthentication before users can view cached data. Preserve unsynchronized edits under either policy. Confirmed revocation of read access remains subject to Decision 35.

## Decision 38 · Real-time synchronization target

**Agreed.** When two authorized users are online and viewing the same layer, at least 95% of routine edits should appear on the other user’s map within two seconds of the first user completing the edit. Exclude bulk operations and attachment uploads from this target.

## Decision 39 · Concurrent users per layer

**Agreed.** oneQGIS should meet the synchronization target in Decision 38 with 100 users connected to the same layer at once across QGIS and QField.

## Decision 40 · Editing throughput per layer

**Agreed.** With 100 concurrent users on one layer, oneQGIS should meet the two-second target for at least 95% of routine edits at a sustained rate of 10 edits per second and during bursts of 50 edits per second.

## Decision 41 · QField acceptance environment

**Agreed.** Use stock QField on Ubuntu for the proof-of-concept CI pass/fail decision. Android compatibility testing is optional and does not block CI. Run the checks locally until a project repository is available.

## Decision 42 · Future CAD interoperability

**Agreed.** Keep the service open to future bidirectional CAD and PostGIS synchronization. The existing CAD tool should be able to participate without running QGIS or QField. Preserve direct database change tracking under R3 and keep client-specific conversion separate from shared synchronization. CAD integration is deferred and does not change the Ubuntu acceptance gate.

**Design guidance.** A future adapter should map drawing entities to stable source feature identities and carry original revisions for edits. Preserve source coordinates, geometry dimensions and metadata the other client cannot edit. Never infer a deletion from an entity missing in a partial drawing. Review the actual CAD tool before choosing a mapping or transport.

## Decision 43 · Containers and management

**Agreed.** Develop, package, test and deploy oneQGIS using containers. Provide a web interface for management and configuration. Keep stock QField on Ubuntu as the client acceptance gate.

**Prototype scope.** Docker Compose runs PostGIS and the service, including the local management UI. Administrators can inspect activity, edit the project catalog name and pause or resume client synchronization. The QGIS and QField plugins install into their respective applications.

## Decision 44 · TLS termination

**Agreed.** Prefer TLS termination at an existing Nginx reverse proxy. Also support terminating TLS in the application with read-only certificate and private key mounts. Use the configured external HTTPS origin for client downloads and dashboard requests. Keep plain HTTP confined to local development and the protected upstream hop.

## Decision 45 · Service plugins

**Agreed.** oneQGIS supports server-side plugins for workflows such as DXF synchronization. Additional formats, data owners and entry points can be introduced independently of the QGIS and QField plugins.

**Prototype scope.** An operator installs a container and a versioned manifest. An administrator enables individual entry points. Each can read a declared source and publish under its own output owner. The first example exports GeoJSON. DXF import and write-back to managed layers remain future work.
