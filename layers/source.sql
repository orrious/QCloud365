-- A source database owns feature revisions and retry receipts. It never
-- receives oneQGIS users, sessions, projects or application credentials.
CREATE TABLE oneqgis.link_origin (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    catalog oid NOT NULL
);
CREATE TABLE oneqgis.receipt (
    change_id uuid PRIMARY KEY,
    ephemeral_id bigint UNIQUE NOT NULL,
    actor text NOT NULL,
    request jsonb NOT NULL,
    result jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE FUNCTION oneqgis.source_signal() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_notify('oneqgis','layer:'||NEW.layer::text);
    RETURN NULL;
END $$;
CREATE TRIGGER source_change AFTER INSERT ON oneqgis.feature_history
    FOR EACH ROW EXECUTE FUNCTION oneqgis.source_signal();
CREATE TRIGGER source_conflict AFTER INSERT ON oneqgis.feature_conflict
    FOR EACH ROW EXECUTE FUNCTION oneqgis.source_signal();
