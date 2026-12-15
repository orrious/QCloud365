CREATE TABLE IF NOT EXISTS oneqgis.device (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    digest bytea UNIQUE NOT NULL,
    actor text NOT NULL,
    editable boolean NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS oneqgis.download (
    digest bytea PRIMARY KEY,
    device bigint REFERENCES oneqgis.device(id) NOT NULL,
    expires_at timestamptz NOT NULL
);
ALTER TABLE oneqgis.download ADD COLUMN IF NOT EXISTS layer_id uuid;
ALTER TABLE oneqgis.download ADD COLUMN IF NOT EXISTS project_ref text;
ALTER TABLE oneqgis.conflicts ADD COLUMN IF NOT EXISTS actor text;
CREATE SEQUENCE IF NOT EXISTS oneqgis.change_number;
ALTER TABLE oneqgis.history ADD COLUMN IF NOT EXISTS ephemeral_id bigint
    NOT NULL DEFAULT nextval('oneqgis.change_number');
CREATE UNIQUE INDEX IF NOT EXISTS history_number ON oneqgis.history(ephemeral_id);
ALTER TABLE oneqgis.conflicts ADD COLUMN IF NOT EXISTS ephemeral_id bigint
    NOT NULL DEFAULT nextval('oneqgis.change_number');
CREATE TABLE IF NOT EXISTS oneqgis.receipt (
    change_id uuid PRIMARY KEY,
    ephemeral_id bigint UNIQUE NOT NULL,
    actor text NOT NULL,
    request jsonb NOT NULL,
    result jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- A fresh deployment has no stored password until the first setup claim commits.
CREATE TABLE IF NOT EXISTS oneqgis.admin_password (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    salt bytea NOT NULL CHECK (octet_length(salt)=16),
    verifier bytea NOT NULL CHECK (octet_length(verifier)=32),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- No provider access tokens, refresh tokens or plaintext client credentials.
CREATE TABLE IF NOT EXISTS oneqgis.signin (
    state_hash text PRIMARY KEY,
    challenge text NOT NULL,
    nonce text NOT NULL,
    config_hash text NOT NULL,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '5 minutes'
);
CREATE TABLE IF NOT EXISTS oneqgis.identity_session (
    session_id bigint PRIMARY KEY REFERENCES oneqgis.device ON DELETE CASCADE,
    config_hash text NOT NULL,
    role_name text NOT NULL,
    role_id oid NOT NULL,
    membership jsonb NOT NULL,
    pending_until timestamptz
);

-- Provider refresh tokens are encrypted under a separate, client-held random
-- key. A database dump contains neither that key nor a usable bearer token.
CREATE TABLE IF NOT EXISTS oneqgis.renewal (
    session_id bigint PRIMARY KEY REFERENCES oneqgis.identity_session ON DELETE CASCADE,
    key_hash text UNIQUE NOT NULL,
    sealed text NOT NULL,
    nonce text NOT NULL,
    deadline timestamptz NOT NULL DEFAULT now() + interval '8 hours',
    busy_until timestamptz
);

-- The catalog is service configuration, independent of any project or test fixture.
CREATE TABLE IF NOT EXISTS oneqgis.settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    name text NOT NULL DEFAULT 'oneQGIS',
    enabled boolean NOT NULL DEFAULT true
);
ALTER TABLE oneqgis.project ADD COLUMN IF NOT EXISTS fixture boolean NOT NULL DEFAULT false;
INSERT INTO oneqgis.settings(name,enabled)
    SELECT CASE WHEN name='oneQGIS demo' THEN 'oneQGIS' ELSE name END, enabled
    FROM oneqgis.project LIMIT 1 ON CONFLICT DO NOTHING;
INSERT INTO oneqgis.settings DEFAULT VALUES ON CONFLICT DO NOTHING;

-- The provider owns authentication. Authorization stays in PostgreSQL.
CREATE TABLE IF NOT EXISTS oneqgis.account (
    realm text NOT NULL,
    subject text NOT NULL,
    label text NOT NULL,
    role_name text NOT NULL DEFAULT '',
    role_id oid,
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY(realm,subject)
);
