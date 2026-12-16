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

### Troubleshooting the certificate mount

If the check reports an unreadable file, verify the mount from inside the running app as its service user. Use the same Compose project and overlays as the deployment. This prints file status without displaying either file.

```sh
docker compose exec app sh -c '
  id
  for f in "$PGSSLCERT" "$PGSSLKEY"; do
    if [ -f "$f" ] && [ -r "$f" ]; then echo "Readable $f"; else echo "Missing or unreadable $f"; fi
  done'
```

Compose defaults to `./postgis-tls`. If you changed `ONEQGIS_POSTGIS_CERT_DIR` or `PGSSLROOTCERT`, recreate the app with `docker compose up -d --force-recreate app` and resume with your chosen admin password. If you have yet to change the temporary password, use the latest one from the logs. If only the files or permissions in the mounted directory changed, run **Check database** again.

## Check the PostGIS connection from oneQGIS

Run these on the Docker host. List containers to find the oneQGIS and PostGIS names. Use the oneQGIS container as the source and the exact hostname from the wizard as the destination. Replace all three example values below. The repository calls its Compose service `app`, but installations can rename it. `docker exec` works with the running container name regardless of the Compose project.

```sh
docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Networks}}'
APP=docker-oneqgis-1
DB=docker-postgis-1
HOST=postgis
docker exec "$APP" getent ahostsv4 "$HOST"
docker inspect -f '{{.Name}} {{range $name, $net := .NetworkSettings.Networks}}{{println $name $net.IPAddress}}{{end}}' "$APP" "$DB"
```

For two containers on the same Docker bridge, compare the first column from `getent` with the database address on the shared network. Repeated addresses for different socket types are normal. If the containers belong to different Compose projects, join both services to the same external Docker network and use the database service name or a network alias covered by its TLS certificate. Use the database's internal port on that network. For IPv6, use `getent ahosts` and inspect `GlobalIPv6Address`.

```sh
docker exec "$APP" dig +short "$HOST" A
docker exec "$APP" ip route
docker exec "$APP" ping -c 2 -W 2 "$HOST"
docker exec "$APP" pg_isready -h "$HOST" -p 5432 -U oneqgis_app -d oneqgis -t 5
```

`getent` includes host-file overrides. `dig` checks DNS directly. ICMP can be blocked even when PostgreSQL works. Compose enables unprivileged echo requests for group 10001 only. A custom deployment can set `net.ipv4.ping_group_range` to `10001 10001` in the service's `sysctls` if needed. Keep all capabilities dropped.

Use your configured port, runtime role and database. `pg_isready` checks whether a server is accepting connections. It can succeed with invalid credentials. To verify the certificate login after initialization, run the read-only query below. Expect a `cert:` identity.

```sh
docker exec -e PGSSLMODE=verify-full -e PGSSLCERTMODE=require -e PGREQUIREAUTH=none "$APP" \
  psql -X -w -h "$HOST" -p 5432 -U oneqgis_app -d oneqgis \
  -c 'SELECT inet_server_addr(), current_database(), current_user, system_user'
```

## Wizard

1. From a trusted terminal, run `docker compose logs --no-color app | grep database.setup_required | tail -1` using the site's Compose project and files. Open the oneQGIS root URL and sign in on the welcome screen before configuring PostGIS. The temporary password expires after 15 minutes. It works once and starts a 15-minute setup session in that browser. Replace it with a permanent local **admin** password before entering the database wizard. If the temporary password expires before this change, restart the app. Once changed, use your new password to resume after a restart or session timeout. Restrict access to Docker logs and redact `setup_password` before forwarding logs.
2. Enter the PostGIS host as seen by the container, port, database name, and runtime login name. A container's loopback address points back to the container. All wizard connections use libpq `verify-full` and require TLS. The certificate must match the host. For a private CA, mount its PEM certificate read-only into the app and set `PGSSLROOTCERT` to that in-container file. The default uses system trust.
3. Enter a **Setup login** and **Setup password** for a separate PostgreSQL account, even when the database already exists. The wizard uses SCRAM-SHA-256 over verified TLS. The setup account needs permission to grant CONNECT and CREATE on the target database and install PostGIS if absent. Install the matching PostGIS packages on the server first.
4. Select **Check database**. This step reads PostgreSQL’s catalogs without making changes. Next to **Database name**, keep **Maintenance database** set to `postgres` unless the setup login needs another existing database on the same server. oneQGIS uses that connection to look up the requested database and login, and later to run CREATE DATABASE if necessary. A connection error stops the check.
5. Review the required steps. Choose **Initialize existing database** or **Create database and initialize**, as applicable. oneQGIS checks the plan again before applying it.
   - Creating a missing database requires CREATEDB. Creating a missing runtime login requires CREATEROLE. New runtime logins have no password. Existing logins retain their settings and credentials. Use a dedicated login without superuser, BYPASSRLS, replication, CREATEDB or CREATEROLE privileges.
   - PostGIS and schema and permission notifications are required. A PostgreSQL superuser must install the event trigger. A DBA can install [the trigger](../ci/ddl.sql) in the target database beforehand. The runtime login creates the oneQGIS objects and must own them on restart. Configure source grants, project schemas and [OpenID mappings](OPENID.md) separately.
   - The check verifies the mounted certificate and key locally. PostgreSQL verifies the certificate identity when oneQGIS connects as the runtime login during initialization. PostgreSQL commits CREATE DATABASE independently. The login, extension, grants and trigger can also persist if the final runtime connection fails. Correct the problem and run **Check database** again. The wizard never drops a database or resets an existing login.
6. Continue and sign in with your chosen admin password. If this database already has a oneQGIS administrator, its credentials take precedence. Use the existing password. A fresh catalog starts empty.

During setup the app stores only the salt and PBKDF2 verifier for your admin password in `connection.json.admin-pending` (mode 0600) on the configuration volume. Preserve that volume across container restarts. The app inserts the verifier into PostgreSQL only if no administrator exists, then removes the pending file after saving the connection. The PostgreSQL setup login remains separate.

The wizard stores only the runtime connection in `/var/lib/oneqgis/connection.json`, mode 0600, on the `configuration` volume. The file contains the host, port, database and role. No runtime password or private key is stored there. The browser sends the setup credentials for the check and again for initialization. The server does not store them. A restart loads the saved connection. A failed saved connection does not reopen setup. Correct the configuration or restore the volume before restarting. Keep the same Compose project name. Never use `down -v` on an installation you want to keep.

While the wizard is active, `/ready` reports HTTP 200 with `{"setup":"database"}` so Compose can start the UI. Application APIs remain unavailable. Normal readiness returns `{}` after database setup.

## Existing bundled installations and disposable tests

Keep the original `.env`, project name, `pgdata` volume and all original overlays. Add `-f compose.local-db.yaml` immediately after `-f compose.yaml` to preserve a previously bundled deployment. That overlay connects directly to its own isolated PostGIS container and bypasses the wizard. The bundled stack creates a dedicated CA and server and client certificates in a network-isolated initialization container. The signing key is discarded. The `pgserver` and `pgclient` volumes hold the respective certificate pairs. The bundled PostgreSQL configuration permits the service role only through `cert` and restricts DBA access to the local PostgreSQL OS account. Existing database files and login settings are preserved. Before the one-year certificates expire, stop the bundled stack and replace both certificate volumes together, preserving `pgdata` and `configuration`. Remove any old `APP_PASSWORD` entry from `.env`. Use `sh ci/config.sh` only to generate the database owner's password for a new, disposable bundled stack. The Ubuntu integration job uses a private PostgreSQL cluster and temporary certificates.
