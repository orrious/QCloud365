# HTTPS deployment

Use a dedicated HTTPS hostname at the site root. Both examples use a private test network. The dashboard requires an administrator password. Project and sync endpoints require a device token issued from the dashboard. Keep access limited to trusted test devices. TLS protects traffic, and does not grant per-user permissions.

## Existing Nginx proxy (preferred)

Your Nginx instance keeps its certificate, key, renewal job and TLS policy. oneQGIS needs no certificate files in this mode.

1. Choose a PostGIS server reachable from the app. Review [database setup](DATABASE.md) for TLS trust and the overlay required by older bundled deployments.
2. Add the following to `.env`, replacing the example with your external address. Include any nonstandard HTTPS port. Omit paths and query strings.

   ```dotenv
   PUBLIC_URL=https://gis.example.org
   ```

3. Start or update the containers with `docker compose up --build --wait -d`. On the same host, the upstream is `http://127.0.0.1:8765`. The application requires the configured Host and a single X-Forwarded-Proto value of https. It ignores client-supplied forwarded hostnames.
4. Include [nginx.conf](nginx.conf) in your existing TLS server block. If you already have a location for /, merge its directives. Replace the allow list with your trusted client or VPN addresses. Keep the deny rule. The snippet preserves the original host and overwrites forwarded headers. Redirect HTTP to HTTPS at your proxy. Validate with `nginx -t` and reload using your normal procedure.
5. Complete [first-run PostGIS setup](DATABASE.md) at the site root. For a new administrator, run `docker compose logs --no-color app | grep admin.setup_required | tail -1` on a trusted terminal. Open your configured HTTPS URL, enter the latest `setup_password` and set the permanent **admin** password. Sign in with that new password. Download the QGIS and QField ZIPs under **Client plugins**. Install those packages on the clients. An address change requires new downloads. Synchronize pending edits before switching endpoints.

If Nginx runs in a separate Docker container, loopback refers to that container. Attach the proxy and the app to a shared private network and change the upstream to `http://app:8765` using the app's network alias. Keep PostGIS on the internal Compose network. If the proxy runs on another host, protect the upstream hop with TLS or a private encrypted tunnel. Do not expose the HTTP listener publicly.

## Administrator setup

Only Docker logs provide the temporary password. Anyone with the password and access to the setup page can claim the account until setup succeeds or the password expires. Restrict log readers and management access before startup. Filter the `setup_password` field from any forwarded logs. If the 15-minute window expires, restart the app container and use the new entry. Once setup succeeds, the old entry is unusable and subsequent starts issue no setup password.

The permanent verifier lives in PostgreSQL and persists with the database. Environment variables cannot set or override it. If you previously configured the administrator through the environment, remove that old entry from your deployment and complete setup once. An OS password change inside the container does not change the web login. Back up the database and keep the permanent password in a password manager. This release has no password reset UI.

## Direct HTTPS with mounted PEM files

Use this option when the application terminates TLS. Add the following settings to `.env` and set the paths to existing PEM files outside the checkout.

```dotenv
PUBLIC_URL=https://gis.example.org:8765
CERT_FILE=/srv/oneqgis/tls/fullchain.pem
KEY_FILE=/srv/oneqgis/tls/privkey.pem
```

```bash
docker compose -f compose.yaml -f compose.tls.yaml up --build --wait -d
```

The override mounts only these two files, read-only. The application accepts TLS 1.2 and newer. The chain must start with the leaf certificate for the configured hostname. Supply a matching unencrypted key readable by container UID 10001. Use a scoped ACL or a restricted copy with the correct UID mapping for rootless Docker. Keep the key private. Missing files, an unreadable or mismatched key or an HTTP origin prevent startup.

The host listener remains on loopback. For a same-machine test with a real certificate, resolve the certificate hostname to 127.0.0.1 on the client. For remote testing, keep the endpoint private behind a secure tunnel. To change the published port, set HOST_PORT and include the matching external port in PUBLIC_URL. After renewal, recreate the app so Docker picks up replaced files.

```bash
docker compose -f compose.yaml -f compose.tls.yaml up -d --force-recreate --wait app
```

Use the same dashboard and client installation steps as above. Install the issuing CA on all clients if your deployment uses a private CA. Never disable certificate validation. Verify with `curl --fail https://gis.example.org:8765/ready` using the actual hostname and port.

## Verification

The Ubuntu CI container generates a disposable CA and certificate. It runs the client replay once with direct TLS and once through Nginx using the supplied location snippet. It also checks dashboard authentication, origin enforcement, plugin downloads and sync pause/resume. Test CA material stays in that disposable container.
