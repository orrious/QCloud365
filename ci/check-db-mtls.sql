DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_authid WHERE rolname='oneqgis_app'
                   AND rolcanlogin AND rolpassword IS NULL) THEN
        RAISE EXCEPTION 'Expected a passwordless runtime role';
    END IF;
    IF NOT coalesce((SELECT bool_and(ssl AND client_dn='/CN=oneqgis_app' AND client_dn IS NOT NULL)
                     FROM pg_stat_activity LEFT JOIN pg_stat_ssl USING(pid)
                     WHERE usename='oneqgis_app'),false) THEN
        RAISE EXCEPTION 'Expected authenticated oneQGIS TLS sessions';
    END IF;
END $$;
