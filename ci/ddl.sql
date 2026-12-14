-- Install once as database owner with event-trigger privileges.
CREATE OR REPLACE FUNCTION public.qc365_schema_change() RETURNS event_trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_notify('qc365','ddl');
END $$;
DROP EVENT TRIGGER IF EXISTS qc365_schema_change;
CREATE EVENT TRIGGER qc365_schema_change ON ddl_command_end
    WHEN TAG IN ('CREATE TABLE','CREATE TABLE AS','ALTER TABLE','DROP TABLE','GRANT','REVOKE')
    EXECUTE FUNCTION public.qc365_schema_change();
