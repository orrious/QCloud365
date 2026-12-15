# Production readiness

**Release status — private testing with synthetic data only.** A passing Ubuntu replay demonstrates interoperability on one fixture. It cannot establish safety for arbitrary projects, offline devices or shared production databases.

## Current access controls

The [OpenID Connect overlay](OPENID.md) supports user sign-in and mapped PostgreSQL permissions for registered layers. For the base demo, the administrator issues a random 256-bit bearer token for one device, with read or edit access to the full fixture. The database stores a SHA-256 digest, actor label, permissions, expiry and revocation flag. API changes and conflict proposals use the label bound to the token. A client cannot pick the actor through its request. This label reflects an administrator assignment and does not prove who holds the device.

QGIS sends the bearer credential to the configured service origin. QField uses the same header for catalog, ticket and sync requests. Its native project importer receives a one-use URL valid for 60 seconds. Redemption checks revocation again. Keep URLs out of proxy, client and observability logs. The supplied Nginx location disables access logging. Use a private HTTPS origin and never redirect authenticated requests.

The admin password cannot authenticate a GIS client. The public readiness check at `GET /ready` reports HTTP status with an empty JSON object. Device revocation denies future requests. It cannot recall offline copies or erase pending edits. Use one disposable OS profile per actor. Treat generated ZIPs, local working copies and database backups according to their contents.

## Release gates in order

1. **Data integrity.** [Sync v2](../SYNC.md) exercises incremental patches, explicit deletion, durable queues and retry receipts on the two-point fixture. Registered layers support standalone client working copies. Test partial views, interrupted downloads, grouped recovery and cache upgrades before retiring v1.
2. **Identity and authorization.** Validate OIDC with the deployment’s issuer. Add direct PostgreSQL password sign-in and multi-database mappings. Test grants and RLS across live rows, history, conflicts, downloads, plugin data and notifications. Replace the static package with authorized snapshots. Enforce offline expiry and quarantine edits on permission loss.
3. **Project lifecycle.** Exercise versioned project updates, arbitrary registered layers and schemas, attachment storage and incremental delivery on both clients. Prove that backups restore history, registrations and pending work. Revoke restored credentials before reconnecting clients after a restore.
4. **Operations.** Separate migrations from runtime privileges, use a production HTTP runtime and bounded database pool, add retention, monitoring and tested rollback. Exercise worker failures and recovery. Measure 100 concurrent users per layer at 10 edits per second with bursts of 50 and verify the two-second p95 delivery target.
5. **Release evidence.** Require stock QField on Ubuntu and the Compose checks for every change. Record migration, restore, authorization, failure-recovery and load results before enabling production traffic. Keep Android as a separate compatibility check.
