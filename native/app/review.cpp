#include "app.hpp"
#include "maps.hpp"
#include "../visibility.hpp"
#include "offline.hpp"
namespace qc {
namespace {
// Page by seven active UTC dates. Summarize dense quarters without transferring
// their feature IDs. The ordinary history cursor still keeps transactions intact.
Json calendar(Transaction db, const Strings &topics, const string &before,const string &visibility) {
    auto result = db(R"(
        WITH visible AS NOT MATERIALIZED (
            SELECT stamp,kind,actor,topic,ref, (stamp AT TIME ZONE 'UTC')::date AS day
            FROM oneqgis.timeline JOIN oneqgis.boundary USING(xid)
            WHERE topic IN (SELECT jsonb_array_elements_text($1::jsonb))
            AND (NOT ($4::jsonb ? topic) OR
                (kind IN ('BASELINE','INSERT','UPDATE') AND ($4::jsonb->topic) ? ref
                 AND NOT EXISTS (SELECT FROM oneqgis.feature_history gone
                     JOIN oneqgis.boundary deleted ON deleted.xid=gone.transaction_id
                     WHERE 'layer:'||gone.layer=topic AND gone.uid=ref AND gone.operation='DELETE'
                     AND deleted.stamp>=boundary.stamp)))
            AND stamp<$2 AND stamp>=(SELECT min(stamp) FROM oneqgis.timeline
              JOIN oneqgis.boundary USING(xid) WHERE topic=$3 AND kind='project')
        ), days AS (
            SELECT DISTINCT day FROM visible ORDER BY day DESC LIMIT 8
        ), page AS (
            SELECT *,date_bin('15 minutes',stamp,'2000-01-01 00:00:00+00'::timestamptz) AS slot
            FROM visible WHERE day IN (SELECT day FROM days ORDER BY day DESC LIMIT 7)
        ), bins AS (
            SELECT slot,count(*) AS n,max(stamp) AS last_at,min(stamp) AS first_at
            FROM page GROUP BY slot
        ), items AS (
            SELECT stamp, json_build_object('at', to_char(stamp AT TIME ZONE 'UTC',
                'YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00','kind',kind,'actor',actor,
                'topic',topic,'ref',ref) AS item
            FROM page JOIN bins USING(slot) WHERE n<=20
            UNION ALL
            SELECT last_at,json_build_object('count',n,
                'at',to_char(last_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
                'from',to_char(first_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
                'before',to_char((last_at+interval '1 microsecond') AT TIME ZONE 'UTC',
                    'YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00') FROM bins WHERE n>20
        )
        SELECT coalesce(json_agg(item ORDER BY stamp DESC),'[]'),
          CASE WHEN (SELECT count(*) FROM days)>7 THEN
            to_char((SELECT min(day) FROM page),'YYYY-MM-DD')||'T00:00:00Z' ELSE '' END
        FROM items)", {Json(topics).dump(), before, topics.front(),visibility});
    return {{"events", Json::parse(result.at())}, {"before", result.at(0, 1)}};
}
Json reviews(Transaction db, const User &u, const Project &p, const string &only = "") {
    auto ptr = reinterpret_cast<uintptr_t>(db.conn);
    Strings ids;
    Json specs, issues = Json::array();
    for (auto &s : p.meta.at("layers")) {
        ids.push_back(s.at("id"));
        specs[ids.back()] = s;
    }
    for (auto issue : Json::parse(proposals(ptr, p.meta.at("id"), ids, only))) {
        auto req = issue.at("request");
        issue.erase("request");
        if (req.contains("edit")) {
            if (p.meta.contains("restricted")) continue;
            auto edit = req.at("edit");
            string mid = edit.at("layer"), key = edit.at("section");
            if (!p.meta.at("bases").contains(mid))
                continue;
            issue.update({{"section", key},
                          {"proposal", edit},
                          {"version", p.meta.at("bases").at(mid).at(key)},
                          {"current", section(p.xml, mid, key)},
                          {"editable", u.editor()}});
        } else {
            auto spec = specs.at(str(req, "layer"));
            if (req.value("offline",false) && !spec.value("editable",false)) continue;
            // Never split an atomic proposal or disclose a hidden member to a reviewer.
            if (spec.value("rls",false) && !canReview(db,spec,req.at("edits"))) continue;
            auto rows = Json::parse(feature_state(ptr, spec.dump(), req.at("edits").dump(), !only.empty()));
            Json version = Json::array();
            for (auto &row : rows)
                version.push_back(row.at("rev"));
            issue.update({{"layer", req.at("layer")},
                          {"name", spec.at("table")},
                          {"version", version},
                          {"rows", rows},
                          {"editable", u.editable && spec.value("editable", false)}});
        }
        issues.push_back(issue);
    }
    return issues;
}
Json decide(Transaction db, const User &user, const Project &p, const Json &body) {
    auto ptr = reinterpret_cast<uintptr_t>(db.conn);
    permit(user.editable);
    string pid = p.meta.at("id"), proposal = str(body, "proposal"), choice = str(body, "choice");
    require(body.size() == 4 && uuid(str(body, "id")) && uuid(proposal) &&
                (choice == "proposal" || choice == "current"),
            "Invalid decision");
    auto request = Json{{"project", pid}, {"resolution", body}}.dump();
    auto prior = begin_review(ptr, user.actor, request).first;
    if (!prior.empty())
        return Json::parse(prior);
    auto issues = reviews(db, user, p, proposal);
    check(issues.size() == 1 && issues.front().at("version") == body.at("version"));
    auto issue = issues.front();
    permit(issue.at("editable"));
    string topic = "review:" + pid;
    Strings ids;
    if (issue.contains("rows")) {
        string layer = issue.at("layer");
        topic = "layer:" + layer;
        for (auto &r : issue.at("rows"))
            ids.push_back(r.at("proposal").at("id"));
        if (choice == "proposal")
            for (auto &spec : p.meta.at("layers"))
                if (spec.at("id") == layer) {
                    try {
                        resolve_group(ptr, spec.dump(), issue.at("rows").dump(), user.actor);
                    } catch (const DatabaseError &ex) {
                        if (ex.constraint())
                            throw Conflict{};
                        throw;
                    }
                }
    } else {
        ids.push_back(proposal);
        if (choice == "proposal")
            publish(db, user, p, issue.at("proposal"), true);
    }
    return Json::parse(finish_decision(ptr, user.actor, request, topic, ids));
}
string timestamp(Transaction db, const string &value) {
    static const std::regex iso(R"(^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)$)");
    require(value.size() <= 48 && std::regex_match(value, iso), "Expected timestamp with timezone");
    return db(R"(SELECT to_char($1::timestamptz AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00')",
              {value})
        .at();
}
} // namespace
string readOnlySnapshot(Transaction db, const Json &layers, const string &xml, const string &at) {
    Files files = {{"History.qgs", xml}};
    for (auto &s : layers)
        files[str(s, "id") + ".gpkg"] = generate(db, describe(s, false), true, at);
    return zip(files);
}

void timeline(Transaction db, const User &u, const Route &route, const Json &body, Reply &reply) {
    auto ptr = reinterpret_cast<uintptr_t>(db.conn);
    bool deciding = route.endpoint == "project_resolve";
    auto p = project(db, u, route.ref, deciding);
    if (deciding) {
        reply.json(decide(db, u, p, body));
        return;
    }
    db("SELECT pg_advisory_lock_shared(365,7)");
    auto now =
        db(R"(SELECT to_char(greatest(clock_timestamp(),max(stamp)) AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00' FROM oneqgis.boundary)")
            .at();
    db("SELECT pg_advisory_unlock_shared(365,7)");
    if (oidcEnabled() && (body.contains("window") || body.value("download",false) || body.contains("entry")))
        allowCopy(route.ref);
    if (body.contains("window")) {
        const auto &options = body.at("window");
        require(options.is_object() && body.size() == 1, "Invalid history window");
        auto end = options.contains("end") ? timestamp(db, str(options, "end")) : now;
        auto days=options.value("days",30);
        require(days>0 && days<=36500,"Invalid rolling period");
        auto start = options.contains("start") ? timestamp(db, str(options, "start")) :
            timestamp(db, db(R"(SELECT to_char(($1::timestamptz AT TIME ZONE 'UTC') - make_interval(days=>$2::int),
                              'YYYY-MM-DD"T"HH24:MI:SS.US')||'Z')", {end,to_string(days)}).at());
        require(start <= end && end <= now, "Invalid history range");
        reply.json(offlineWindow(db, u, p, options, start, end));
        return;
    }
    auto actions = db("SELECT key,spec FROM oneqgis.extension WHERE installed AND enabled AND "
                      "(spec->'triggers') ? 'timeline' ORDER BY key");
    Strings keys;
    Json entries;
    for (int i = 0; i < actions.size(); ++i) {
        keys.push_back(actions.at(i));
        entries[keys.back()] = Json::parse(actions.at(i, 1));
    }
    if (!body.contains("at")) {
        Strings topics = {p.topic, "review:" + route.ref};
        for (auto &s : p.meta.at("layers"))
            topics.push_back("layer:" + str(s, "id"));
        Json visibility = Json::object();
        for (auto &s : p.meta.at("layers"))
            if (s.value("rls",false))
                visibility["layer:"+str(s,"id")] = Json::parse(visibleKeys(db,s));
        auto before = body.contains("before") ? timestamp(db, str(body, "before")) : now;
        if (body.value("calendar", false)) {
            auto page = calendar(db, topics, before,visibility.dump());
            page["now"] = now;
            page["actions"] = keys;
            page["conflicts"] = reviews(db, u, p);
            reply.json(page);
            return;
        }
        reply.json({{"now", now},
                    {"actions", keys},
                    {"events", Json::parse(history(ptr, topics, before,visibility.dump()))},
                    {"conflicts", reviews(db, u, p)}});
        return;
    }
    auto at = timestamp(db, str(body, "at"));
    require(at <= now, "Future snapshot");
    if (body.contains("entry"))
        permit(entries.contains(str(body, "entry")));
    auto row = db(R"(SELECT encode(content,'hex') FROM oneqgis.timeline JOIN oneqgis.boundary USING(xid)
        WHERE topic=$1 AND kind='project' AND stamp<=$2 ORDER BY stamp DESC LIMIT 1)",
                  {p.topic, at});
    require(row.size() && !row.is_null(0, 0), "No project snapshot at this time");
    auto [layers, xml] = prepare(db, {u.device, u.actor, false}, unhex(row.at()));
    if (!body.contains("entry") && body.value("download", false)) {
        reply.binary(readOnlySnapshot(db, layers, xml, at));
        return;
    }
    for (auto &s : layers)
        s["features"] = Json::parse(preview(ptr, s, at));
    Json snapshot = {{"at", at}, {"layers", std::move(layers)}, {"xml", xml}};
    if (!body.contains("entry")) {
        reply.json(snapshot);
        return;
    }
    auto spec = entries.at(str(body, "entry"));
    Json req = {
        {"api", 1},
        {"entry", spec.at("entry")},
        {"trigger", "timeline"},
        {"project", route.ref},
        {"owner", spec.at("owner")},
        {"format", spec.at("format")},
        {"source", {{"owner", "gis"}, {"format", "project-snapshot"}, {"data", std::move(snapshot)}}}};
    reply.after = [spec, req = std::move(req)] {
        return Json{{"format", spec.at("format")}, {"data", invoke(spec, req)}};
    };
}
} // namespace qc
