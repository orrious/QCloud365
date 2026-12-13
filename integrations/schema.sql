CREATE TABLE IF NOT EXISTS qcloud365.extension (
    key text PRIMARY KEY,
    spec jsonb NOT NULL,
    installed boolean NOT NULL,
    enabled boolean NOT NULL DEFAULT false,
    latest jsonb
);
CREATE UNIQUE INDEX IF NOT EXISTS extension_owner
    ON qcloud365.extension ((spec->>'owner'));
CREATE TABLE IF NOT EXISTS qcloud365.job (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry text NOT NULL REFERENCES qcloud365.extension(key),
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','cancelled','done','failed')),
    error text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS latest_entry_job ON qcloud365.job(entry,id DESC);
CREATE INDEX IF NOT EXISTS pending_jobs ON qcloud365.job(id) WHERE status='queued';

CREATE OR REPLACE FUNCTION qcloud365.queue_plugin() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    source_owner text := 'gis';
    reason text := 'source.changed';
BEGIN
    IF TG_TABLE_NAME = 'extension' THEN
        source_owner := NEW.spec->>'owner';
    ELSIF TG_TABLE_NAME = 'project' THEN
        reason := 'project.saved';
    END IF;
    INSERT INTO qcloud365.job(entry,reason)
        SELECT key,reason FROM qcloud365.extension
        WHERE installed AND enabled AND (spec->'triggers') ? reason
          AND (reason='project.saved' OR spec->>'source'=source_owner);
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER feature_jobs AFTER INSERT ON qcloud365.history
    FOR EACH ROW EXECUTE FUNCTION qcloud365.queue_plugin();
CREATE OR REPLACE TRIGGER project_jobs AFTER UPDATE OF package ON qcloud365.project
    FOR EACH ROW EXECUTE FUNCTION qcloud365.queue_plugin();
CREATE OR REPLACE TRIGGER publication_jobs AFTER UPDATE OF latest ON qcloud365.extension
    FOR EACH ROW EXECUTE FUNCTION qcloud365.queue_plugin();
