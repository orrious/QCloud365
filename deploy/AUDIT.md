# oneQGIS container audit log

The application container writes newline-delimited JSON to stdout. To follow
the records locally, run the command below from the Compose project directory.

```sh
docker compose logs --no-log-prefix --no-color --follow app
```

Each record includes a UTC timestamp in `time`, `level`, `service` and `event`.
Use `request_id` to join HTTP, administration and WebSocket events. A
WebSocket retains its request ID until it closes. OIDC sessions use a stable
issuer and subject hash as the actor. Local device access uses an administrator-assigned
actor label and device ID.

| Event | Meaning |
| --- | --- |
| `server.ready` | The HTTP listener is ready. |
| `database.setup_required` | The PostGIS connection needs configuration. Contains a single-use `setup_password` and its lifetime in seconds. |
| `database.setup_resume` | Setup resumed with the chosen local admin password. No new temporary password was issued. |
| `admin.setup_required` | The connection is already configured and the administrator has no stored password. Contains a single-use `setup_password` and its lifetime in seconds. |
| `admin.setup_login` | The administrator signed in to a 15-minute setup session. |
| `admin.password_changed` | First-time setup saved a salted verifier on the configuration volume or in an already configured database. |
| `http.request` | The server selected a response status. Includes a route template and method. The optional `held` flag identifies held commands. |
| `admin.authenticated` | The administrator authenticated to the dashboard. Each Basic request is independently verified. |
| `auth.failed`, `access.denied` | Authentication or authorization failed. An expired or revoked bearer credential is identified when presented. |
| `oidc.authenticated` | A verified identity received a one-time sign-in code. Includes actor, approved database role and session ID. |
| `session.issued`, `session.revoked` | A client exchanged a code or signed out of its session. |
| `session.refreshed`, `session.refresh_denied` | An OIDC renewal succeeded or a claimed grant failed validation. Successful renewals include the current role. |
| `session.opened`, `session.closed` | A scoped WebSocket session opened or ended. Expiry is recorded on close. |
| `project.create`, `project.edit`, `project.delete` | An administrator changed a stored project. Includes its schema and storage name. |
| `user.create`, `user.edit`, `user.delete`, `user.login` | An administrator changed an account, role mapping or direct PostGIS login flag. Includes the target actor and previous role. |
| `credential.issued`, `credential.revoked` | The administration transaction committed. Issuance includes the approved layer IDs and write flag. |
| `plugin.enable`, `plugin.disable`, `plugin.run`, `settings.updated`, `layers.scanned` | An administrative change or request committed. A queued plugin run may still fail. |
| `database.error`, `request.error`, `http.protocol_error`, `service.message` | Operational events, including listener and plugin warnings. |

Restrict access to stdout before the first start. Redact `setup_password` before
forwarding logs to a collector. This value can start a setup session for up to 15 minutes after startup. Docker may retain old log lines
after the credential expires. The log omits permanent passwords, device tokens,
HTTP headers, raw URLs, query strings, request bodies and feature data.
Keep nginx download URLs out of access logs as in
the supplied proxy configuration. Protect access to container logs because
they contain actor names, grant information and identifiers.

## Coverage and retention

Docker's configured log driver controls rotation and retention. Forward stdout
to a restricted collector for long-term storage. Stdout alone cannot guarantee
delivery across crashes or provide tamper-proof retention.

Direct PostgreSQL logins, role edits, password resets and changes at an
external identity provider take place outside this HTTP process. Collect those
events at the database and provider. Use their security event records, never
raw password-bearing statements. oneQGIS does not yet ingest these feeds or
schedule notifications for dormant credentials reaching expiry. Data edits
made directly in PostGIS remain tracked by registered-layer history triggers.
