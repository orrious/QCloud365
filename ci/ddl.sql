-- Install once as database owner with event-trigger privileges.
CREATE OR REPLACE FUNCTION public.oneqgis_schema_change() RETURNS event_trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_notify('oneqgis','ddl');
END $$;
DROP EVENT TRIGGER IF EXISTS oneqgis_schema_change;
CREATE EVENT TRIGGER oneqgis_schema_change ON ddl_command_end
    WHEN TAG IN ('CREATE TABLE','CREATE TABLE AS','ALTER TABLE','DROP TABLE','GRANT','REVOKE',
                 'CREATE POLICY','ALTER POLICY','DROP POLICY')
    EXECUTE FUNCTION public.oneqgis_schema_change();
