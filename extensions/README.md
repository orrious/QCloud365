# QCloud365 service plugins

## Try the GeoJSON exporter

Complete the [local setup](../README.md#run-the-local-http-demo) first. From the repository root, run

```sh
docker compose -f compose.yaml -f compose.plugins.yaml up -d --build --wait
```

Keep any TLS or development overrides you normally use in that command. The [example override](../compose.plugins.yaml) adds an internal network, a worker and a read-only manifest mount. The worker has no published port, database credentials or access to the database network. The dashboard uses the existing HTTPS configuration. Worker traffic stays on the private Docker network over HTTP.

Sign in as **admin**, open **Service plugins**, enable **geojson/export** and select **Run now**. Refresh the dashboard or wait ten seconds. Select **Last successful export** to download `survey-export.geojson`. Committed point edits and project package saves now queue exports too. Disabling an entry cancels queued jobs and prevents an outstanding response from replacing its last successful result. It cannot undo external actions already taken by a worker.

## Add an integration

1. Build a trusted worker image in any language. Use the [example worker](geojson/worker.py) as a reference. Use a dedicated private network shared with the app and give the worker only the mounts it needs.
2. Mount a [manifest](geojson/manifest.json) at `/app/extensions/<id>/manifest.json` in the app container. The plugin ID must match its Compose service name. Restart the app after changes. Invalid contracts fail startup. The dashboard cannot upload executable code or choose arbitrary URLs.
3. Give each entry a unique ID within its plugin, a source, a unique output owner, a format and one or more triggers. IDs use up to 48 lowercase letters, digits or hyphens and start with a letter. Treat contracts as immutable. Use a new entry ID and owner when changing one. Removed entries retain their owner reservation and last result in PostgreSQL.
4. Enable entries individually. For a manual run, the dashboard posts `{"key":"geojson/export","action":"run"}` to `/admin/plugins` with admin credentials, the configured Origin and `X-QCloud365: admin`. Actions also include `enable` and `disable`. GET the same path for status or append `/<plugin>/<entry>` for the last publication.

An owner identifies who produces a dataset. User permissions and the survey point's owner attribute remain separate. The service reserves `gis` for its own snapshot. A plugin can consume another entry's published owner, including across plugins. All chains must reach `gis`. Each entry reads one source. Two entries cannot publish under the same owner.

| Trigger | When work is queued |
|---|---|
| `manual` | Administrator requests a run |
| `source.changed` | A GIS revision or a publication by the declared source commits |
| `project.saved` | The demo project package is written, even if its bytes are unchanged |

## Worker API v1

The app sends JSON via `POST /v1/run` on port 8080. A shortened request looks like this.

```json
{
  "api": 1, "job": 42, "project": "QCloud365 demo",
  "entry": "export", "trigger": "source.changed",
  "owner": "survey-export", "format": "geojson",
  "source": {
    "owner": "gis", "format": "survey-points",
    "data": [{"id": "1", "revision": 3, "deleted": false, "value": ["Alex", "Open", 1, 1]}]
  }
}
```

Point values contain owner, status, longitude and latitude in EPSG 4326. Deletions carry a null value. Plugin sources include the producing job ID and that worker's data. Return HTTP 200 and exactly one JSON field, e.g. `{"data":{"type":"FeatureCollection","features":[]}}`. Data must be an object or array. QCloud365 supplies the job, format and owner. It retains the latest successful publication. Failures appear on the dashboard and leave that publication intact.

The prototype processes one job at a time, using the latest committed snapshot at execution. Pausing sync stops new dispatches. A crash can replay a job, so make external operations idempotent using the job ID. Failed jobs require a new trigger. Requests and responses are limited to 1 MiB each with a 10-second socket timeout. Job history currently has no retention limit.

For a future DXF adapter, a worker could own a mounted drawing directory and publish a JSON inventory of files and revisions. Binary transfer, inbound file events, multi-source reconciliation and writes to GIS layers need additional contracts. The current API only publishes derived JSON, and no DXF converter is included.
