# Incremental synchronization v2

## Identity and retry rules

Each local feature change gets a UUID before the first request. A point's `uid` identifies the feature, and `rev` identifies the revision being edited. Neither is a change identifier.

oneQGIS assigns each accepted change an independent database-local `ephemeral_id`. The API represents this number as a decimal string to preserve 64-bit precision. Keep using the UUID for retries. Never use the server number as a global identifier or synchronization cursor. Gaps are normal and concurrent transactions can commit out of sequence.

The server commits a receipt, the resulting history or conflict rows, and any plugin jobs in the same PostgreSQL transaction. Direct PostGIS changes get server numbers through the history table default. A no-op gets a receipt without an extra feature revision. A held proposal gets a conflict number and remains available for review. It has not changed the disputed feature.

A retry with the original actor, client, ordered changes and UUIDs returns the original receipt even after another editor changes the same row. Reusing a UUID with a different request returns HTTP 409. After a timeout, retry the identical command. Never generate a new UUID in response to a transport error.

## Protocol

Use the device bearer token, JSON content type and the current fixture header `X-QCloud365: demo` on `POST /v2/sync`. Pull by sending the last locally applied revision for each known point and the highest conflict ID already received.

```json
{"client":"QGIS","known":{"1":2,"2":1},"conflict":0}
```

The response contains only points newer than the supplied revisions and new conflicts. An omitted revision requests that point. An omitted feature never implies deletion. A deleted point appears with a new revision and a null value. A client can request revision zero to refresh a merged value after draining its queue.

Push one completed command at a time. The example changes only the status.

```json
{"client":"QGIS","edits":[
  {"id":"a2742e56-894c-4ce3-ab4a-5bb24d33e1b2","uid":"1","rev":2,
   "kind":"update","changes":{"status":"Reviewed"},"expected":{"status":"Open"}}
]}
```

Clients send the locally observed values of edited fields in `expected` so that a queued edit cannot silently overwrite an unseen field merged by a preceding command. The service supports owner, status and geometry (a longitude and latitude pair). A deletion requires `"kind":"delete","changes":{}`. An explicitly grouped command has at most one change per feature. oneQGIS locks the affected rows in key order. A conflict holds the whole command. Separate commands can proceed independently.

```json
{"ack":{"a2742e56-894c-4ce3-ab4a-5bb24d33e1b2":"742"},"held":false,"revisions":{"1":3}}
```

## Local persistence

- **QGIS** listens for completed edit commands and changes outside commands. SQLite in the working directory (`sync.sqlite`) queues patches, freezes base revisions before transmission and retains the UUID-to-server mapping in `receipts`. Acknowledging the head and advancing the revision are one transaction. The plugin leaves QGIS's edit buffer open. A local rollback cannot retract a published revision. Undoing an attribute or geometry change produces another change. Incoming updates wait for a safe edit state.
- **QField** uses triggers in the downloaded GeoPackage. Each committed write appends a row in `qc365_events`, including writes with the service offline. The plugin consumes the journal in sequence. Qt LocalStorage holds the checkpoint, observed feature values, conflict state and `receipts` table. An incoming change is marked before application so the resulting local journal entry can be recognized after a restart.
- Both clients retain pending work through network errors and authentication failures. Only a matching receipt advances a pending change. The local receipt stores the UUID, ephemeral ID, revision and whether the command was held. A pull reconciles the working copy after the queue drains.

## Upgrade and current limits

Upgrade the service first. Finish syncing version 0.1 working copies using the old plugins, back them up, then install both new ZIPs from the dashboard. Use fresh client profiles and download the project again. An existing QField working copy lacks the journal. Never overwrite a cache with pending edits. The legacy `/sync` endpoint remains for migration only and lacks v2 retry guarantees.

The original demo remains limited to two points. Version 0.3 clients also open [standalone registered layers](layers/README.md#client-working-copies) and use their layer-specific endpoints. Multi-layer projects use separate layer queues. Use one actor per working copy. Receipt and event retention is unbounded. QField reads its journal after local commits and [WebSocket notifications](layers/NOTIFICATIONS.md) trigger incremental pulls. These are unmeasured at production scale. Back up the working data and its checkpoint together. Never purge receipts while an offline device might still retry a change.
