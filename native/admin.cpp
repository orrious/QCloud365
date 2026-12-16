#include "access.hpp"

namespace qc {
// Inventory only. No data reads, grants or registration for these relations.
Json rowSecuredLayers(Transaction db, const Strings& schemas) {
    auto rows = db(R"(SELECT n.nspname,c.relname,c.relforcerowsecurity,
            (SELECT count(*) FROM pg_policy p WHERE p.polrelid=c.oid)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN ('r','p') AND c.relrowsecurity
          AND (n.nspname IN (SELECT jsonb_array_elements_text($1::jsonb)) OR EXISTS (
              SELECT FROM oneqgis.layer_source s WHERE s.namespace_id=n.oid AND s.schema_name=n.nspname
                AND (s.relation=0 OR (s.relation=c.oid AND s.table_name=c.relname))))
          AND n.nspname NOT IN ('oneqgis','information_schema') AND n.nspname !~ '^pg_'
          AND has_schema_privilege(n.oid,'USAGE') AND has_table_privilege(c.oid,'SELECT')
          AND EXISTS (SELECT FROM pg_attribute a JOIN pg_type t ON t.oid=a.atttypid
            WHERE a.attrelid=c.oid AND NOT a.attisdropped AND a.attnum>0
              AND t.typname IN ('geometry','geography') AND t.typnamespace='public'::regnamespace)
        ORDER BY n.nspname,c.relname)", {Json(schemas).dump()});
    Json layers = Json::array();
    for (int i=0; i<rows.size(); ++i)
        layers.push_back({{"schema",rows.at(i,0)}, {"table",rows.at(i,1)},
                          {"forced",rows.at(i,2)=="t"}, {"policies",std::stoi(rows.at(i,3))}});
    return layers;
}

// Read the dashboard summaries in one PostgreSQL statement. Concurrent edits
// cannot leave the visible history and the corresponding counters out of sync.
string dashboard(uintptr_t conn, const Strings& schemas) {
    Transaction db(conn);
    auto row = db(R"(
        SELECT json_build_object(
            'name', name, 'enabled', enabled,
            'points', (SELECT count(*) FROM oneqgis.points),
            'revisions', (SELECT count(*) FROM oneqgis.history),
            'total', (SELECT count(*) FROM oneqgis.conflicts),
            'history', coalesce((
                SELECT json_agg(json_build_array(uid,rev,actor,changed_at)
                                ORDER BY changed_at DESC,uid,rev DESC)
                FROM (SELECT uid,rev,actor,changed_at FROM oneqgis.history
                      ORDER BY changed_at DESC,uid,rev DESC LIMIT 12) recent
            ), '[]'),
            'conflicts', coalesce((
                SELECT json_agg(json_build_array(uid,fields,client) ORDER BY id DESC)
                FROM (SELECT id,uid,fields,client FROM oneqgis.conflicts
                      ORDER BY id DESC LIMIT 20) recent
            ), '[]')
        ) FROM oneqgis.settings
    )");
    auto data = Json::parse(row.at());
    data["rowSecuredLayers"] = rowSecuredLayers(db,schemas);
    data["devices"] = Json::parse(devices(conn));
    data["layers"] = Json::parse(catalog(conn,schemas,std::nullopt));
    return data.dump();
}

void update_settings(uintptr_t conn, const string& name, bool enabled) {
    Transaction db(conn);
    // The host trims Unicode whitespace before crossing the language boundary.
    auto result = db(R"(UPDATE oneqgis.settings SET name=$1,enabled=$2
                       WHERE char_length($1::text) BETWEEN 1 AND 64 RETURNING name)",
                     {name, enabled ? "true" : "false"});
    require(result.size()==1,"Enter a catalog name of 1–64 characters and a sync state.");
}
}
