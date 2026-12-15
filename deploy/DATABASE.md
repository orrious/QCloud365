# First-run PostGIS setup

Start the app with the site's HTTPS and authentication overlays. The default Compose file starts only oneQGIS. Leave database creation to the administrator running the wizard. Keep the site restricted to trusted users, and open the wizard only over HTTPS or private loopback.

## Runtime certificate

The oneQGIS service login (default `oneqgis_app`) requires PostgreSQL 16+ certificate authentication on every connection, including the notification listener. This is independent of browser HTTPS, administrator credentials and [user OpenID login](OPENID.md). The nginx web certificate is separate.

1. Give PostgreSQL a TLS server certificate matching the database hostname. Enable SSL and set PostgreSQL's `ssl_ca_file` to the CA that signs service client certificates.
2. Issue a client certificate valid for TLS client authentication. Use the runtime role as its common name or configure a PostgreSQL identity map. Put `client.crt` (certificate and intermediate chain) and `client.key` (unencrypted PEM) in a private directory outside the checkout. Grant the container UID 10001 directory traversal and file read access. Use mode 0600 for a key owned by that UID or 0640 for a root-owned key with group 10001. Keep the issuer's signing key outside both services.
3. Set `ONEQGIS_POSTGIS_CERT_DIR` in the site's `.env` to the host directory. Compose mounts it read-only at `/run/oneqgis/postgis`. For a private server CA, put its bundle in the same directory as `ca.crt` and set `PGSSLROOTCERT=/run/oneqgis/postgis/ca.crt`. Otherwise the app uses system trust.
4. Configure `pg_hba.conf` before any broader matching rules. Adapt the example network, database and role to your site. The example restricts service access to one subnet.

```text
local   all       oneqgis_app                     reject
hostssl oneqgis   oneqgis_app   10.20.30.0/24     cert
host    all       oneqgis_app   all               reject
```

Reload PostgreSQL after validating the rules. The app verifies the server hostname and checks PostgreSQL's authenticated identity. Password challenges, plaintext connections, `trust`, and password rules with an additional certificate check are rejected. When rotating certificates, replace the mounted files and restart the app to replace pooled connections.

For an existing installation, preserve the configuration volume and remove the legacy `password` field from `connection.json` before starting the new release. A saved runtime password causes startup to fail. Have the DBA clear any existing service password with `ALTER ROLE oneqgis_app PASSWORD NULL` after validating certificate access. The wizard leaves existing PostgreSQL roles unchanged.

## Wizard

1. From a trusted terminal, run `docker compose logs --no-color app | grep database.setup_required | tail -1` using the site's Compose project and files. Open the oneQGIS root URL and sign in on the welcome screen before configuring PostGIS. The temporary password expires after 15 minutes. It works once and starts a 15-minute setup session in that browser. Restart the app if the password or session expires. Restrict access to Docker logs and redact `setup_password` before forwarding logs.
2. Enter the PostGIS host as seen by the container, port, database name, and runtime login name. A container's loopback address points back to the container. All wizard connections use libpq `verify-full` and require TLS. The certificate must match the host. For a private CA, mount its PEM certificate read-only into the app and set `PGSSLROOTCERT` to that in-container file. The default uses system trust.
3. For an existing PostGIS database and runtime account, leave **Use a separate setup account** off. This initializes oneQGIS tables, functions and triggers as the runtime account. The login needs CONNECT and CREATE on the database, access to PostGIS in the usual search path, and ownership of existing oneQGIS objects on a restart. Use a dedicated LOGIN role without superuser, BYPASSRLS, replication, CREATEDB or CREATEROLE privileges. Configure source grants, project schemas and [OpenID mappings](OPENID.md) separately.
4. To prepare an unconfigured database, enable the separate setup account. Its password is used for SCRAM-SHA-256 authentication over verified TLS only during provisioning. It needs authority to grant CONNECT and CREATE and to install PostGIS if absent. Install the matching PostGIS packages on the PostgreSQL server first. Choose **Create the named database** only for a new database. Supply a maintenance database, usually `postgres`, and an account with CREATEDB. Choose **Create the runtime login** only for a new login. This also needs CREATEROLE. New service logins have no password. Existing roles keep their credentials and login status. The optional [schema and permission notifications](../ci/ddl.sql) require event-trigger privileges. A DBA can install them separately.
5. Click **Connect and initialize**. PostgreSQL commits CREATE DATABASE independently. Role creation, extension installation and grants commit before oneQGIS tests the runtime login. If a later step fails, check which objects now exist and clear the corresponding creation options before retrying. The wizard never drops an existing database or resets a login.
6. Continue in the same browser to set a permanent admin password. If this database already has an administrator, the setup session ends and you must sign in with the existing password. A fresh catalog starts empty.

The wizard stores only the runtime connection in `/var/lib/oneqgis/connection.json`, mode 0600, on the `configuration` volume. The file contains the host, port, database and role. No runtime password or private key is stored there. Setup account credentials are used only for that request. A restart loads the saved connection. A failed saved connection does not reopen setup. Correct the configuration or restore the volume before restarting. Keep the same Compose project name. Never use `down -v` on an installation you want to keep.

While the wizard is active, `/ready` reports HTTP 200 with `{"setup":"database"}` so Compose can start the UI. Application APIs remain unavailable. Normal readiness returns `{}` after database setup.

## Existing bundled installations and disposable tests

Keep the original `.env`, project name, `pgdata` volume and all original overlays. Add `-f compose.local-db.yaml` immediately after `-f compose.yaml` to preserve a previously bundled deployment. That overlay connects directly to its own isolated PostGIS container and bypasses the wizard. The bundled stack creates a dedicated CA and server and client certificates in a network-isolated initialization container. The signing key is discarded. The `pgserver` and `pgclient` volumes hold the respective certificate pairs. The bundled PostgreSQL configuration permits the service role only through `cert` and restricts DBA access to the local PostgreSQL OS account. Existing database files and login settings are preserved. Before the one-year certificates expire, stop the bundled stack and replace both certificate volumes together, preserving `pgdata` and `configuration`. Remove any old `APP_PASSWORD` entry from `.env`. Use `sh ci/config.sh` only to generate the database owner's password for a new, disposable bundled stack. The Ubuntu integration job uses a private PostgreSQL cluster and temporary certificates.
