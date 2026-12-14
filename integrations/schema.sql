CREATE TABLE IF NOT EXISTS oneqgis.extension (
    key text PRIMARY KEY,
    spec jsonb NOT NULL,
    installed boolean NOT NULL,
    enabled boolean NOT NULL DEFAULT false,
    latest jsonb
);
CREATE UNIQUE INDEX IF NOT EXISTS extension_owner
    ON oneqgis.extension ((spec->>'owner'));
CREATE TABLE IF NOT EXISTS oneqgis.job (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry text NOT NULL REFERENCES oneqgis.extension(key),
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','cancelled','done','failed')),
    error text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS latest_entry_job ON oneqgis.job(entry,id DESC);
CREATE INDEX IF NOT EXISTS pending_jobs ON oneqgis.job(id) WHERE status='queued';

CREATE OR REPLACE FUNCTION oneqgis.queue_plugin() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    source_owner text := 'gis';
    reason text := 'source.changed';
BEGIN
    IF TG_TABLE_NAME = 'extension' THEN
        source_owner := NEW.spec->>'owner';
    ELSIF TG_TABLE_NAME = 'project' THEN
        reason := 'project.saved';
    END IF;
    INSERT INTO oneqgis.job(entry,reason)
        SELECT key,reason FROM oneqgis.extension
        WHERE installed AND enabled AND (spec->'triggers') ? reason
          AND (reason='project.saved' OR spec->>'source'=source_owner);
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER feature_jobs AFTER INSERT ON oneqgis.history
    FOR EACH ROW EXECUTE FUNCTION oneqgis.queue_plugin();
CREATE OR REPLACE TRIGGER project_jobs AFTER UPDATE OF package ON oneqgis.project
    FOR EACH ROW EXECUTE FUNCTION oneqgis.queue_plugin();
CREATE OR REPLACE TRIGGER publication_jobs AFTER UPDATE OF latest ON oneqgis.extension
    FOR EACH ROW EXECUTE FUNCTION oneqgis.queue_plugin();
