CREATE TABLE IF NOT EXISTS qcloud365.layer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    relation oid NOT NULL UNIQUE,
    definition jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS qcloud365.layer_access (
    device bigint REFERENCES qcloud365.device ON DELETE CASCADE,
    layer uuid REFERENCES qcloud365.layer,
    PRIMARY KEY(device,layer)
);
CREATE TABLE IF NOT EXISTS qcloud365.feature_history (
    layer uuid REFERENCES qcloud365.layer,
    uid text NOT NULL,
    rev integer NOT NULL,
    value jsonb,
    operation text NOT NULL,
    actor text NOT NULL,
    transaction_id xid8 NOT NULL DEFAULT pg_current_xact_id(),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ephemeral_id bigint UNIQUE NOT NULL DEFAULT nextval('qcloud365.change_number'),
    PRIMARY KEY(layer,uid,rev)
);
CREATE TABLE IF NOT EXISTS qcloud365.feature_conflict (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    layer uuid REFERENCES qcloud365.layer,
    uid text NOT NULL,
    base_rev integer NOT NULL,
    server_rev integer NOT NULL,
    proposal jsonb NOT NULL,
    fields text[] NOT NULL,
    actor text NOT NULL,
    ephemeral_id bigint UNIQUE NOT NULL DEFAULT nextval('qcloud365.change_number'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Dedicated trigger privileges let external writers edit the source table without
-- receiving access to other users' history, credentials or conflict records.
CREATE OR REPLACE FUNCTION qcloud365.track_layer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    spec jsonb;
    layer_id uuid := TG_ARGV[0]::uuid;
    k text;
    v jsonb;
    geom jsonb;
    editor text := session_user;
BEGIN
    SELECT definition INTO STRICT spec FROM qcloud365.layer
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
        editor := coalesce(nullif(current_setting('qcloud365.client',true),''),session_user);
    END IF;
    INSERT INTO qcloud365.feature_history(layer,uid,rev,value,operation,actor)
        SELECT layer_id,k,coalesce(max(rev),0)+1,v,TG_OP,editor
        FROM qcloud365.feature_history WHERE layer=layer_id AND uid=k;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION qcloud365.track_layer() FROM PUBLIC;
