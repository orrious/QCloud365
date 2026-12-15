CREATE OR REPLACE FUNCTION oneqgis.signal() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE topic text := TG_ARGV[0];
BEGIN
    IF topic='projects' THEN
        IF TG_OP<>'INSERT' THEN
            PERFORM pg_notify('oneqgis','project:'||md5(TG_TABLE_SCHEMA)||md5(OLD.name));
        END IF;
        IF TG_OP<>'DELETE' THEN
            PERFORM pg_notify('oneqgis','project:'||md5(TG_TABLE_SCHEMA)||md5(NEW.name));
        END IF;
        RETURN NULL;
    ELSIF topic='settings' THEN
        IF OLD.enabled IS NOT DISTINCT FROM NEW.enabled THEN
            topic := 'demo';
        END IF;
    ELSIF topic='layer' THEN topic := 'layer:'||NEW.layer::text;
    ELSIF topic='device' THEN
        IF TG_OP='UPDATE' AND NEW.revoked AND NOT OLD.revoked THEN
            DELETE FROM oneqgis.renewal WHERE session_id=NEW.id;
        END IF;
        topic := 'device:'||COALESCE(NEW.id,OLD.id)::text;
    ELSIF topic='grant' THEN topic := 'device:'||COALESCE(NEW.device,OLD.device)::text;
    END IF;
    PERFORM pg_notify('oneqgis',topic);
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER INSERT ON oneqgis.history
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('demo');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER INSERT ON oneqgis.conflicts
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('demo');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER INSERT ON oneqgis.feature_history
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('layer');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER INSERT ON oneqgis.feature_conflict
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('layer');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER UPDATE ON oneqgis.project
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('settings');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER INSERT OR UPDATE OR DELETE ON oneqgis.device
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('device');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER INSERT OR UPDATE OR DELETE ON oneqgis.layer_access
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('grant');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER INSERT OR UPDATE ON oneqgis.job
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('jobs');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER UPDATE ON oneqgis.extension
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('admin');
CREATE OR REPLACE TRIGGER oneqgis_signal AFTER INSERT OR UPDATE OR DELETE ON oneqgis.layer
    FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('catalog');
