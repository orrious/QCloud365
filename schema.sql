-- Fresh, disposable database with PostGIS already installed.
CREATE SCHEMA qcloud365;
CREATE TABLE qcloud365.project (
    name text PRIMARY KEY,
    enabled boolean NOT NULL DEFAULT true,
    package bytea NOT NULL
);
CREATE TABLE qcloud365.points (
    uid text PRIMARY KEY CHECK (uid IN ('1','2')),
    owner text NOT NULL,
    status text NOT NULL,
    geom geometry(Point,4326) NOT NULL CHECK (NOT ST_IsEmpty(geom))
);
CREATE TABLE qcloud365.history (
    uid text, rev integer, value jsonb, actor text NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(uid,rev)
);
CREATE TABLE qcloud365.conflicts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    uid text, base_rev integer, server_rev integer, proposal jsonb NOT NULL,
    fields text[] NOT NULL, client text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(uid,base_rev) REFERENCES qcloud365.history,
    FOREIGN KEY(uid,server_rev) REFERENCES qcloud365.history
);
CREATE FUNCTION qcloud365.capture() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    k text := coalesce(NEW.uid, OLD.uid);
    v jsonb;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.uid <> OLD.uid THEN
        RAISE EXCEPTION 'Demo point identifiers are immutable';
    END IF;
    IF TG_OP <> 'DELETE' THEN
        v := jsonb_build_array(NEW.owner, NEW.status, ST_X(NEW.geom), ST_Y(NEW.geom));
    END IF;
    INSERT INTO qcloud365.history(uid,rev,value,actor)
        SELECT k, coalesce(max(rev),0)+1, v,
               coalesce(nullif(current_setting('qcloud365.client',true),''), current_user)
        FROM qcloud365.history WHERE uid=k;
    RETURN NULL;
END $$;
CREATE TRIGGER capture AFTER INSERT OR UPDATE OR DELETE ON qcloud365.points
FOR EACH ROW EXECUTE FUNCTION qcloud365.capture();
INSERT INTO qcloud365.points VALUES
('1','Alex','Open',ST_SetSRID(ST_Point(1,1),4326)),
('2','Alex','Open',ST_SetSRID(ST_Point(2,1),4326));
