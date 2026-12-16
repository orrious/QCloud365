#include "app.hpp"
#include "maps.hpp"
#include "../visibility.hpp"
#include "offline.hpp"
namespace qc {
namespace {
// Page by seven active UTC dates. Summarize dense quarters without transferring
// their feature IDs. The ordinary history cursor still keeps transactions intact.
Json calendar(Transaction db, const Strings &topics, const string &before,const string &visibility,const string &start) {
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
            AND stamp<$2 AND stamp>=$3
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
        FROM items)", {Json(topics).dump(), before, start,visibility});
    return {{"events", Json::parse(result.at())}, {"before", result.at(0, 1)}};
}
Json reviews(Transaction db, const User &u, const Project &p, const string &only = "") {
    std::map<PGconn*,Strings> byDatabase;
    byDatabase[db.conn]={};
    Json specs, issues = Json::array();
    for (auto &s : p.meta.at("layers")) {
        byDatabase[layerDatabase(db,s).conn].push_back(s.at("id"));
        specs[str(s,"id")] = s;
    }
    for (auto &[connection,ids]:byDatabase)
    for (auto issue : Json::parse(proposals(reinterpret_cast<uintptr_t>(connection), p.meta.at("id"), ids, only))) {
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
            auto source=layerDatabase(db,spec);
            if (spec.value("rls",false) && !canReview(source,spec,req.at("edits"))) continue;
            auto rows = Json::parse(feature_state(reinterpret_cast<uintptr_t>(source.conn), spec.dump(), req.at("edits").dump(), !only.empty()));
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
    for(auto &spec:p.meta.at("layers")) {
        if(!spec.contains("database")) continue;
        auto source=layerDatabase(db,spec);
        if(source("SELECT 1 FROM oneqgis.feature_conflict WHERE layer=$1 AND proposal->>'id'=$2",
                  {spec.at("id"),proposal}).size()) {
            ptr=reinterpret_cast<uintptr_t>(source.conn);
            break;
        }
    }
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
        std::map<PGconn*,Strings> groups;
        groups[db.conn]={p.topic, "review:" + route.ref};
        for (auto &s : p.meta.at("layers"))
            groups[layerDatabase(db,s).conn].push_back("layer:" + str(s, "id"));
        Json visibility = Json::object();
        for (auto &s : p.meta.at("layers"))
            if (s.value("rls",false))
                visibility["layer:"+str(s,"id")] = Json::parse(visibleKeys(layerDatabase(db,s),s));
        auto before = body.contains("before") ? timestamp(db, str(body, "before")) : now;
        auto start=db("SELECT coalesce(min(stamp),'infinity') FROM oneqgis.timeline JOIN oneqgis.boundary USING(xid) "
                      "WHERE topic=$1 AND kind='project'",{p.topic}).at();
        bool grouped=body.value("calendar",false);
        Json events=Json::array();
        string cursor;
        for(auto &[connection,topics]:groups) {
            auto ptr=reinterpret_cast<uintptr_t>(connection);
            if(grouped) {
                auto page=calendar(Transaction(ptr),topics,before,visibility.dump(),start);
                cursor=std::max(cursor,str(page,"before"));
                for(auto &event:page.at("events")) events.push_back(std::move(event));
            } else {
                auto page=Json::parse(history(ptr,topics,before,visibility.dump(),start));
                for(auto &event:page) events.push_back(std::move(event));
            }
        }
        std::stable_sort(events.begin(),events.end(),[](const Json &a,const Json &b){return a.at("at")>b.at("at");});
        // A source can have a shorter page. Keep all sources on the same
        // date/transaction boundary so the next cursor cannot skip events.
        size_t count=0;
        Set dates;
        for(auto &event:events) {
            auto at=str(event,"at");
            if(grouped) {
                auto day=at.substr(0,10);
                if(day<cursor.substr(0,10)) break;
                if(dates.size()==7 && !dates.contains(day)) { cursor=*dates.begin()+"T00:00:00Z"; break; }
                dates.insert(day);
            } else if(count>=200 && event.at("at")!=events.at(count-1).at("at")) break;
            ++count;
        }
        events.erase(events.begin()+count,events.end());
        Json page={{"now",now},{"actions",keys},{"events",events},{"conflicts",reviews(db,u,p)}};
        if(grouped) page["before"]=cursor;
        reply.json(page);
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
        s["features"] = Json::parse(preview(reinterpret_cast<uintptr_t>(layerDatabase(db,s).conn), s, at));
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
