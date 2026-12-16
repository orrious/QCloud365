# User sign-in with OpenID Connect

Use the [OIDC overlay](../compose.oidc.yaml) to sign in to oneQGIS through your organization's browser login. This switches the data API, timeline, downloads and WebSockets to user sessions. Legacy device credentials and test fixture endpoints are disabled in this mode. The local admin account still controls setup and management.

## Register a client

1. Set the public HTTPS origin, for example `https://gis.example.org`. Configure [nginx or direct TLS](README.md) first. Keep credentials, callback query strings and single-use download URLs out of access logs.
2. Register an Authorization Code client with the exact redirect URI `https://gis.example.org/signin`. Enable PKCE S256, query response mode and RS256 ID tokens. Use a public client or a confidential client with `client_secret_basic`. The client belongs to the oneQGIS service. Both native clients use the system browser.
3. Use the exact HTTPS issuer from discovery. The issuer must publish its authorization endpoint, token endpoint and JWKS URI at its OpenID configuration URL. Use the provider's subjects for this client. If groups will grant permissions, configure the provider to include a string array in the signed ID token. Configure any required scope. No permissions come from an email address, an unsigned header, or a client-supplied role.
4. Create a private configuration directory outside the checkout, readable by container UID 10001. Create `roles.json` there. For a confidential client also create a file called `client-secret` with only the client secret.

Example environment for the nginx deployment

```dotenv
PUBLIC_URL=https://gis.example.org
ONEQGIS_OIDC_ISSUER=https://login.example.org/realms/gis
ONEQGIS_OIDC_CLIENT_ID=oneqgis
ONEQGIS_OIDC_SCOPE="openid groups offline_access"
ONEQGIS_OIDC_GROUPS_CLAIM=groups
ONEQGIS_OIDC_CONFIG_DIR=/srv/oneqgis/identity
ONEQGIS_SCHEMAS=survey
ONEQGIS_PROJECT_SCHEMAS=routes_project
```

For confidential clients, add `ONEQGIS_OIDC_SECRET_FILE=/run/oneqgis/client-secret`. For a private issuer CA, mount its PEM bundle in the same directory and set `ONEQGIS_OIDC_CA_FILE=/run/oneqgis/ca.pem`. TLS certificate and hostname validation remain enabled. The Compose overlay requests `openid offline_access` by default. Add the scope required for group claims. If your provider does not support `offline_access`, set the scope explicitly to `openid` plus any supported scopes.

## Google sign-in

In [Google Auth Platform](https://console.cloud.google.com/auth/clients), configure the audience and create a **Web application** OAuth client. Register the exact public HTTPS URL followed by `/signin`, for example `https://gis.example.org/signin`. If the app is in testing, authorize the intended test users. Keep the client secret in the protected file described above.

Add the OpenID Compose overlay to the existing deployment. For the example origin and directory above, set these values on the app service.

```dotenv
PUBLIC_URL=https://gis.example.org
ONEQGIS_OIDC_ISSUER=https://accounts.google.com
ONEQGIS_OIDC_CLIENT_ID=YOUR_WEB_CLIENT_ID.apps.googleusercontent.com
ONEQGIS_OIDC_SCOPE="openid email profile"
ONEQGIS_OIDC_CONFIG_DIR=/srv/oneqgis/identity
ONEQGIS_OIDC_SECRET_FILE=/run/oneqgis/client-secret
```

Recreate the app with the same Compose project, volumes, proxy configuration and `compose.oidc.yaml`. Verify that **Users** shows **OpenID Connect accounts**. Map each Google account's stable `sub` from a verified ID token to an approved PostgreSQL role. The current wizard requires the subject in advance and cannot look it up by email. Google’s [discovery document](https://accounts.google.com/.well-known/openid-configuration) lists the supported scopes. Standard Google ID tokens do not supply Workspace group memberships. The current authorization request omits Google's [access_type=offline](https://developers.google.com/identity/protocols/oauth2/web-server#offline) parameter, so plan for interactive sign-in again at expiry.

## Manage users

For dashboard-only direct mappings, start with `{}` in `roles.json`. Provision the roles in PostgreSQL first. In **Users → Add user**, enter the exact OpenID subject, a display name and a role the service can assume. Identities are scoped to the issuer and client. Group and combined mappings still come from the file. A direct file mapping takes precedence and its role is read-only in the dashboard.

**Account enabled** starts checked for new users. Clearing it disables oneQGIS access and preserves the PostgreSQL login setting. Editing a role or disabling an account revokes its sessions. Disabling overrides group access. Removing a dashboard entry drops its direct mapping, so an independent group grant can still allow a new sign-in. Removing a user never drops a database role or changes its password.

For a saved OpenID account with an existing role, **PostGIS login** appears on the user row. Local accounts have no PostgreSQL role mapping. oneQGIS has no PostgreSQL password form. For password-based direct access the DBA can set an initial password with `\password role_name` in psql. A user connected as that role can use `\password` to change their own password. PostgreSQL also needs a matching authentication rule and database CONNECT privilege.

**PostGIS login** displays the current PostgreSQL LOGIN flag for the role. A deliberate change applies to all users sharing that role. The control is read-only with the standard unprivileged application role. It requires existing PostgreSQL role administration rights and a direct ADMIN OPTION on the target. Keep those privileges with your DBA unless explicitly delegated.

## Map approved PostgreSQL roles

This example gives one subject read access and grants editing through membership in a provider group. The group also works independently. A DBA provisions the roles and memberships once on the database used by the service.

```json
{
  "users": {"provider-subject-123": "gis_reader"},
  "groups": {"field-team": "gis_editor"},
  "combined": [
    {"members": ["gis_reader", "gis_editor"], "role": "gis_reader_editor"}
  ]
}
```

Example for new roles on PostgreSQL 17, assuming the source tables have already been [registered](../layers/README.md)

```sql
CREATE ROLE gis_reader NOLOGIN;
CREATE ROLE gis_editor NOLOGIN;
CREATE ROLE gis_reader_editor NOLOGIN;
GRANT USAGE ON SCHEMA survey, routes_project TO gis_reader, gis_editor;
GRANT SELECT ON survey.stops, routes_project.qgis_projects TO gis_reader, gis_editor;
GRANT INSERT, UPDATE, DELETE ON survey.stops TO gis_editor;
GRANT gis_reader, gis_editor TO gis_reader_editor;
GRANT gis_reader, gis_editor, gis_reader_editor TO oneqgis_app
  WITH INHERIT FALSE, SET TRUE;
```

Grant sequence usage separately if the table needs it. For an existing approved role, omit its creation and review its existing privileges first. Mapping a user leaves PostgreSQL passwords, LOGIN and role memberships unchanged. Grant the application only the ability to assume the intended roles. Use a restricted application login with no administrative or bypass privileges.

A single match selects its mapped role. Multiple matches require one exact `combined` entry with a DBA-approved role inheriting every matched role. No match, a missing combination, a privileged role path, access to the private oneQGIS schema, or loss of the required membership denies access. Review all effective privileges of aggregate roles, including grants made independently of oneQGIS. A database role can be shared. The author of edits and owner of retry receipts is always the stable `oidc:` hash of the issuer and subject. To grant project design edits, include this actor in `ONEQGIS_PROJECT_EDITORS` and grant update on the project table's content and metadata columns.

## PostgreSQL is the permission authority

In OpenID mode, change layer grants, memberships and policies in PostgreSQL. There is no layer permission list to mirror into oneQGIS. The service keeps identity mappings, registered layer definitions, user sessions and change receipts. The device grant table is for local device access only. A user still needs schema usage and table SELECT. Each write also requires the corresponding PostgreSQL privilege. A role that owns the source or can bypass RLS is ineligible.

The service uses `SET LOCAL ROLE` for reads of protected source keys and project rows, and for source writes. Write policies with `current_user` for the mapped database role. `session_user` remains the connection pool login. People sharing a mapped role have the same PostgreSQL visibility. The OpenID issuer and subject identify the author of each edit independently.

Make sure the journal service can see the complete baseline **before registration**. If the source already uses RLS, a DBA can grant the trusted ingestion role a separate SELECT policy for that layer. It still needs the grants described in [registration](../layers/README.md). Keep the private oneQGIS schema inaccessible to mapped roles. Do not grant BYPASSRLS. Example for a DBA who wants to allow the initial capture of an existing protected table

```sql
CREATE POLICY stops_journal ON survey.stops FOR SELECT TO oneqgis_app USING (true);
```

Each data request checks current grants. For a protected layer, only keys visible through the source policy in the same PostgreSQL snapshot may be returned from the private journal, project copies, timeline, offline windows and exports. Access to a current feature includes its prior states. A deleted feature has no visible current row. Reusing its key does not grant access to the prior lifetime. A mixed-visibility atomic proposal is withheld as a unit. A restricted project uses a minimal layer tree with anonymous locked groups to prevent hidden source details leaking through XML. Editing the project definition requires full access. Source edits on authorized layers remain available.

New Compose databases install the [DDL event trigger](../ci/ddl.sql). Apply that script as a DBA on existing databases to include policy changes. An external GRANT, REVOKE, ALTER TABLE or policy DDL emits an invalidation after commit. Connected clients recheck access over HTTPS. For changes to shared roles or a separate policy lookup table, include `NOTIFY oneqgis, 'catalog'` in the administrative transaction if immediate invalidation is needed. PostgreSQL does not fire database DDL triggers for every change to a shared object. Requests still enforce current privileges independently of delivery. No permission polling is required.

## Offline access

Configure these variables on the OpenID Compose overlay and download the current plugins from the dashboard.

| Variable | Behavior |
| --- | --- |
| `ONEQGIS_OFFLINE_DAYS` | Days of offline editing after the bearer expires. Defaults to 30. Zero ends editing at expiry. |
| `ONEQGIS_OFFLINE_REQUIRE_LOGIN` | Defaults to false for read-only use after expiry. Set true to require sign-in before viewing through the plugin. |
| `ONEQGIS_ENCRYPTED_PROJECTS` | Comma-separated project UUIDs or `*` for all. The current providers cannot open application-encrypted GeoPackages. The server therefore refuses protected package and offline window downloads. Standalone downloads are disabled when any project requires encryption. |

The plugins revalidate at sign-in, session renewal, reconnect and access notifications. An outage or failed authentication is insufficient evidence for deletion. The access endpoint distinguishes a confirmed revoked grant from an unavailable source. Sync reports lost visibility only for keys the client already knew. After a confirmed layer revocation, the plugins isolate edits before removing the working data. A submission proof issued with an editable layer binds the offline review path to the original author and layer. It cannot fetch data or write a feature. Original UUIDs make retry safe. Reviewers see pending proposals on the project timeline, subject to their current permissions. Approval issues the source edit as the reviewer.

An offline device cannot learn about revocation until it reconnects. Plugin-managed removal is logical deletion. Protect local OS profiles, backups and exported files separately. Inactive QField imports may require opening the copy to reconcile its journal. Restricted projects should stay disabled for offline work until an encrypted storage provider is available. Large RLS layers currently materialize the visible key set per request. Measure memory and latency with representative data before deployment.

## Start and sign in

```sh
docker compose -f compose.yaml -f compose.oidc.yaml up --build --wait -d
```

Use the same overlay on every deployment. Removing it re-enables local device access and any still-valid device credentials. Recreate the app after changing file mappings. Dashboard changes apply immediately. Changes to the issuer, client or mappings invalidate existing OIDC sessions. A removed PostgreSQL grant takes effect on the next access. Changes to identity-provider groups are picked up when the provider returns updated claims on renewal or at the next sign-in. Revoke active sessions in the dashboard for immediate offboarding.

Download fresh client ZIPs from the administrator dashboard. The ZIPs in `dist/` target the local HTTP server.

- In QGIS, select **Plugins → oneQGIS → Sign in**.
- In QField, open **oneQGIS projects → Open sign-in page**.
- In the web timeline, follow **Sign in**.

Sign in through the browser. Paste the single-use code into the requesting client within 90 seconds. Never send it to someone else. The client exchanges it for an in-memory bearer credential. Sign in separately on each client. Each native profile binds its working copies to the first OIDC account and refuses another account's sign-in. Use separate application or OS profiles for different users. Logging out leaves local copies and unsent edits on disk.

## Protocol and limits

The browser stores the state and PKCE verifier in session storage for the callback. The service records a five-minute, single-use challenge. It validates the ID token signature against the issuer's public keys, checks issuer, audience, authorized party, nonce and time bounds, then issues a single-use handoff code. The service stores only digests of handoff codes and oneQGIS bearer credentials. Provider tokens are never sent to the GIS clients.

An integration exchanges the browser code with `POST /auth/exchange` and JSON `{"code":"oq1.…"}`. Use the returned `token` as a bearer credential. `actor` identifies the author and `expires` gives the current bearer deadline. Use authenticated `POST /auth/logout` with an empty JSON object to revoke that session. Sign-out revokes the oneQGIS session and deletes its renewal grant. It does not sign the user out of the identity provider or recall offline copies.

## Automatic renewal

A bearer lasts up to one hour, capped by ID token expiry. When the provider grants a refresh token, oneQGIS returns an additional opaque `refresh` credential and a delay in seconds named `refresh_in`. The GIS clients and timeline set a one-shot timer for this delay. They keep credentials in memory and discard them on sign-out. Refreshing requires a connection. Offline edits remain queued.

An integration sends `POST /auth/refresh` with JSON `{"refresh":"…"}` once at the indicated time. Use HTTPS and keep this separate credential out of logs, URLs and persistent client storage. Replace both credentials with those from the response and reconnect any WebSocket with the new bearer. Only one caller can use each refresh credential. A lost response after rotation requires fresh sign-in. Clients retry temporary service failures after 30 seconds.

The server uses AES-256-GCM to encrypt the provider refresh token in PostgreSQL. Each wrapping key is random, held by the client and rotated on every renewal. The database contains a digest for lookup. The server validates a fresh signed ID token, checks the subject is unchanged and evaluates current user, group and PostgreSQL grants again. The issuer must return an ID token at refresh for this policy. A failed identity check, expired grant or revocation ends renewal. An outage does not extend the current bearer. The session has an absolute eight-hour limit from sign-in. Providers that omit a refresh token require interactive sign-in after bearer expiry.

## Verification

The Ubuntu test runs [an isolated HTTPS issuer and PostGIS fixture](../tests/oidc_smoke.py) and [a separate Dex interoperability test](../tests/dex_smoke.py). The Dex executable and login forms come from the pinned upstream container. Dex runs only during testing with a temporary account on loopback. Confirm your provider's claims, redirect registration and grants in staging before deploying real data.
