-- One boundary for all changes made by a transaction, including direct SQL.
CREATE TABLE IF NOT EXISTS oneqgis.boundary (
    xid xid8 PRIMARY KEY DEFAULT pg_current_xact_id(),
    stamp timestamptz UNIQUE
);
CREATE OR REPLACE FUNCTION oneqgis.finish_boundary() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(365,7);
    UPDATE oneqgis.boundary SET stamp=greatest(clock_timestamp(),
        (SELECT max(stamp)+interval '1 microsecond' FROM oneqgis.boundary))
        WHERE xid=NEW.xid;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS finish_boundary ON oneqgis.boundary;
CREATE CONSTRAINT TRIGGER finish_boundary AFTER INSERT ON oneqgis.boundary
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION oneqgis.finish_boundary();

CREATE TABLE IF NOT EXISTS oneqgis.timeline (
    xid xid8 NOT NULL DEFAULT pg_current_xact_id(),
    topic text NOT NULL, kind text NOT NULL, actor text NOT NULL,
    ref text NOT NULL, content bytea,
    PRIMARY KEY(topic,xid,kind,ref)
);
CREATE INDEX IF NOT EXISTS timeline_by_xid ON oneqgis.timeline(xid);
CREATE TABLE IF NOT EXISTS oneqgis.decision (
    proposal uuid PRIMARY KEY REFERENCES oneqgis.receipt(change_id),
    resolution uuid NOT NULL REFERENCES oneqgis.receipt(change_id),
    choice text NOT NULL
);
CREATE OR REPLACE FUNCTION oneqgis.mark_boundary() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO oneqgis.boundary DEFAULT VALUES ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER mark_boundary AFTER INSERT ON oneqgis.timeline
    FOR EACH ROW EXECUTE FUNCTION oneqgis.mark_boundary();

CREATE OR REPLACE FUNCTION oneqgis.capture_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE route text; editor text := session_user;
BEGIN
    IF TG_TABLE_NAME='qgis_projects' THEN
        IF session_user=current_user THEN
            editor := coalesce(nullif(current_setting('oneqgis.client',true),''),session_user);
        END IF;
        IF TG_OP='DELETE' OR (TG_OP='UPDATE' AND OLD.name<>NEW.name) THEN
            route := 'project:'||md5(TG_TABLE_SCHEMA)||md5(OLD.name);
            INSERT INTO oneqgis.timeline(topic,kind,actor,ref) VALUES(route,'project',editor,'')
                ON CONFLICT(topic,xid,kind,ref) DO UPDATE SET content=NULL;
        END IF;
        IF TG_OP<>'DELETE' THEN
            route := 'project:'||md5(TG_TABLE_SCHEMA)||md5(NEW.name);
            INSERT INTO oneqgis.timeline(topic,kind,actor,ref,content)
                VALUES(route,'project',editor,'',NEW.content)
                ON CONFLICT(topic,xid,kind,ref) DO UPDATE SET content=excluded.content;
        END IF;
    ELSIF TG_TABLE_NAME='feature_history' THEN
        INSERT INTO oneqgis.timeline(topic,kind,actor,ref)
            VALUES('layer:'||NEW.layer,NEW.operation,NEW.actor,NEW.uid) ON CONFLICT DO NOTHING;
    ELSE
        INSERT INTO oneqgis.timeline(topic,kind,actor,ref)
            VALUES('layer:'||NEW.layer,'conflict',NEW.actor,NEW.proposal->>'id');
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION oneqgis.capture_event() FROM PUBLIC;
CREATE OR REPLACE TRIGGER timeline_feature AFTER INSERT ON oneqgis.feature_history
    FOR EACH ROW EXECUTE FUNCTION oneqgis.capture_event();
CREATE OR REPLACE TRIGGER timeline_conflict AFTER INSERT ON oneqgis.feature_conflict
    FOR EACH ROW EXECUTE FUNCTION oneqgis.capture_event();
CREATE INDEX IF NOT EXISTS feature_conflict_proposal ON oneqgis.feature_conflict((proposal->>'id'));
