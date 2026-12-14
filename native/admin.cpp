#include "access.hpp"

namespace qc {
// Read the dashboard summaries in one PostgreSQL statement. Concurrent edits
// cannot leave the visible history and the corresponding counters out of sync.
string dashboard(uintptr_t conn, const Strings& schemas) {
    Transaction db(conn);
    auto row = db(R"(
        SELECT json_build_object(
            'name', name, 'enabled', enabled,
            'points', (SELECT count(*) FROM qcloud365.points),
            'revisions', (SELECT count(*) FROM qcloud365.history),
            'total', (SELECT count(*) FROM qcloud365.conflicts),
            'history', coalesce((
                SELECT json_agg(json_build_array(uid,rev,actor,changed_at)
                                ORDER BY changed_at DESC,uid,rev DESC)
                FROM (SELECT uid,rev,actor,changed_at FROM qcloud365.history
                      ORDER BY changed_at DESC,uid,rev DESC LIMIT 12) recent
            ), '[]'),
            'conflicts', coalesce((
                SELECT json_agg(json_build_array(uid,fields,client) ORDER BY id DESC)
                FROM (SELECT id,uid,fields,client FROM qcloud365.conflicts
                      ORDER BY id DESC LIMIT 20) recent
            ), '[]')
        ) FROM qcloud365.project
    )");
    auto data = Json::parse(row.at());
    data["devices"] = Json::parse(devices(conn));
    data["layers"] = Json::parse(catalog(conn,schemas,std::nullopt));
    return data.dump();
}

void update_settings(uintptr_t conn, const string& name, bool enabled) {
    Transaction db(conn);
    // The host trims Unicode whitespace before crossing the language boundary.
    auto result = db(R"(UPDATE qcloud365.project SET name=$1,enabled=$2
                       WHERE char_length($1::text) BETWEEN 1 AND 64 RETURNING name)",
                     {name, enabled ? "true" : "false"});
    require(result.size()==1,"Enter a project name of 1–64 characters and a sync state.");
}
}
