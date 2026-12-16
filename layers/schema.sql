CREATE TABLE IF NOT EXISTS oneqgis.layer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    relation oid NOT NULL UNIQUE,
    definition jsonb NOT NULL
);
-- Dashboard approval is tied to the original schema and optional table.
-- A zero relation means the administrator opted in to future tables too.
CREATE TABLE IF NOT EXISTS oneqgis.layer_source (
    namespace_id oid NOT NULL,
    schema_name text NOT NULL,
    relation oid NOT NULL,
    table_name text NOT NULL,
    PRIMARY KEY (namespace_id,relation)
);
-- A write-only submission proof is bound to an author and layer. It grants
-- neither read access nor permission to mutate a source table.
ALTER TABLE oneqgis.layer ADD COLUMN IF NOT EXISTS review_secret uuid NOT NULL DEFAULT gen_random_uuid();
CREATE TABLE IF NOT EXISTS oneqgis.layer_access (
    device bigint REFERENCES oneqgis.device ON DELETE CASCADE,
    layer uuid REFERENCES oneqgis.layer,
    PRIMARY KEY(device,layer)
);
CREATE TABLE IF NOT EXISTS oneqgis.feature_history (
    layer uuid REFERENCES oneqgis.layer,
    uid text NOT NULL,
    rev integer NOT NULL,
    value jsonb,
    operation text NOT NULL,
    actor text NOT NULL,
    transaction_id xid8 NOT NULL DEFAULT pg_current_xact_id(),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ephemeral_id bigint UNIQUE NOT NULL DEFAULT nextval('oneqgis.change_number'),
    PRIMARY KEY(layer,uid,rev)
);
CREATE INDEX IF NOT EXISTS oneqgis_deleted_versions ON oneqgis.feature_history(layer,uid,rev)
    WHERE operation='DELETE';
CREATE TABLE IF NOT EXISTS oneqgis.feature_conflict (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    layer uuid REFERENCES oneqgis.layer,
    uid text NOT NULL,
    base_rev integer NOT NULL,
    server_rev integer NOT NULL,
    proposal jsonb NOT NULL,
    fields text[] NOT NULL,
    actor text NOT NULL,
    ephemeral_id bigint UNIQUE NOT NULL DEFAULT nextval('oneqgis.change_number'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Dedicated trigger privileges let external writers edit the source table without
-- receiving access to other users' history, credentials or conflict records.
CREATE OR REPLACE FUNCTION oneqgis.track_layer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    spec jsonb;
    layer_id uuid := TG_ARGV[0]::uuid;
    k text;
    v jsonb;
    geom jsonb;
    editor text := session_user;
BEGIN
    SELECT definition INTO STRICT spec FROM oneqgis.layer
        WHERE id=layer_id AND relation=TG_RELID;
    IF TG_OP='TRUNCATE' THEN
        RAISE EXCEPTION 'Delete rows individually on tracked layers';
    END IF;
    IF TG_OP='DELETE' THEN
        k := to_jsonb(OLD)->>(spec->>'key');
    ELSE
        v := to_jsonb(NEW);
        k := v->>(spec->>'key');
        IF TG_OP='UPDATE' AND k IS DISTINCT FROM (to_jsonb(OLD)->>(spec->>'key')) THEN
            RAISE EXCEPTION 'Tracked primary keys are immutable';
        END IF;
        EXECUTE format('SELECT public.ST_AsGeoJSON(($1).%I,17,0)::jsonb',spec->>'geometry')
            INTO geom USING NEW;
        v := (v - (spec->>'key')) || jsonb_build_object(spec->>'geometry',geom);
    END IF;
    IF session_user=current_user THEN
        editor := coalesce(nullif(current_setting('oneqgis.client',true),''),session_user);
    END IF;
    INSERT INTO oneqgis.feature_history(layer,uid,rev,value,operation,actor)
        SELECT layer_id,k,coalesce(max(rev),0)+1,v,TG_OP,editor
        FROM oneqgis.feature_history WHERE layer=layer_id AND uid=k;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION oneqgis.track_layer() FROM PUBLIC;
