#include "timeline.hpp"
#include "visibility.hpp"
#include "receipt.hpp"

namespace qc {
string pending(uintptr_t conn, const Strings& projects, const string& actor) {
    Transaction db(conn);
    return db(R"(WITH open_edits AS (
        SELECT h.project,json_agg(h.change_id ORDER BY r.recorded_at,h.change_id) AS ids
        FROM oneqgis.project_history h JOIN oneqgis.receipt r USING(change_id)
        WHERE h.project IN (SELECT jsonb_array_elements_text($1::jsonb)::uuid)
        AND h.held AND r.actor=$2
        AND NOT EXISTS(SELECT FROM oneqgis.decision WHERE proposal=h.change_id)
        GROUP BY h.project
    ) SELECT coalesce(json_object_agg(project,ids),'{}') FROM open_edits)",
        {Json(projects).dump(),actor}).at();
}

string history(uintptr_t conn, const Strings& topics, const string& before, const string& visibility) {
    Transaction db(conn);
    require(!topics.empty(),"Missing project topic");
    // Keep complete transactions on one page even if the last one crosses the limit.
    return db(R"(SELECT coalesce(json_agg(page),'[]') FROM (
        SELECT to_char(stamp AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00' AS "at",
               kind,actor,topic,ref FROM oneqgis.timeline JOIN oneqgis.boundary USING(xid)
        WHERE topic IN (SELECT jsonb_array_elements_text($1::jsonb))
            AND (NOT ($4::jsonb ? topic) OR
                (kind IN ('BASELINE','INSERT','UPDATE') AND ($4::jsonb->topic) ? ref
                 AND NOT EXISTS (SELECT FROM oneqgis.feature_history gone
                     JOIN oneqgis.boundary deleted ON deleted.xid=gone.transaction_id
                     WHERE 'layer:'||gone.layer=topic AND gone.uid=ref AND gone.operation='DELETE'
                     AND deleted.stamp>=boundary.stamp)))
        AND stamp<$2 AND stamp>=(
            SELECT min(stamp) FROM oneqgis.timeline JOIN oneqgis.boundary USING(xid)
            WHERE topic=$3 AND kind='project')
        ORDER BY stamp DESC FETCH FIRST 200 ROWS WITH TIES) page)",
        {Json(topics).dump(),before,topics.front(),visibility}).at();
}

string preview(uintptr_t conn, const Json& spec, const string& at) {
    Transaction db(conn);
    auto rows = db(R"(SELECT uid,value FROM (SELECT DISTINCT ON(uid) uid,value
        FROM oneqgis.feature_history h LEFT JOIN oneqgis.boundary b ON b.xid=h.transaction_id
        WHERE layer=$1 AND ($3='' OR (
              uid IN (SELECT jsonb_object_keys(nullif($3,'')::jsonb))
              AND NOT EXISTS (SELECT FROM oneqgis.feature_history gone
                  WHERE gone.layer=h.layer AND gone.uid=h.uid AND gone.operation='DELETE' AND gone.rev>=h.rev))) AND (b.xid IS NULL OR stamp<=$2) ORDER BY uid,rev DESC) current_rows
        WHERE value IS NOT NULL LIMIT 10001)",{spec.at("id"),at,visibleKeys(db,spec)});
    require(rows.size()<=10000,"Preview exceeds 10,000 features per layer. Download the snapshot.");
    string result = "{";
    for (int i=0; i<rows.size(); ++i) {
        if (i) result += ',';
        result += Json(rows.at(i)).dump()+":"+rows.at(i,1);
    }
    return result+"}";
}

string proposals(uintptr_t conn, const string& project, const Strings& layers, const string& only) {
    Transaction db(conn);
    // A held command has one receipt per change. Present only its first ID.
    return db(R"(WITH candidates AS (
        SELECT change_id FROM oneqgis.project_history WHERE project=$1 AND held
        UNION ALL
        SELECT r.change_id FROM oneqgis.feature_conflict f
        JOIN oneqgis.receipt r ON r.change_id=(f.proposal->>'id')::uuid
        WHERE f.layer IN (SELECT jsonb_array_elements_text($2::jsonb)::uuid)
        AND r.request->'edits'->0->>'id'=r.change_id::text
    ) SELECT coalesce(json_agg(json_build_object('id',r.change_id,'actor',r.actor,'request',
        CASE WHEN EXISTS(SELECT FROM oneqgis.feature_conflict f WHERE f.proposal->>'id'=r.change_id::text
          AND 'offline'=ANY(f.fields)) THEN r.request || '{"offline":true}'::jsonb ELSE r.request END,
        'at',to_char(recorded_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00')
        ORDER BY recorded_at,r.change_id),'[]')
        FROM candidates JOIN oneqgis.receipt r USING(change_id)
        WHERE ($3='' OR r.change_id=nullif($3,'')::uuid)
        AND NOT EXISTS(SELECT FROM oneqgis.decision WHERE proposal=r.change_id))",
        {project,Json(layers).dump(),only}).at();
}

string feature_state(uintptr_t conn, const string& metadata, const string& edits, bool lock) {
    Transaction db(conn);
    auto spec = Json::parse(metadata);
    if (lock) {
        std::set<string> keys;
        auto command = Json::parse(edits);
        for (const auto& edit : command)
            if (edit.at("kind")!="insert" || !spec.at("automatic").get<bool>())
                keys.insert(edit.at("uid"));
        auto table = db.quote(spec.at("schema"))+"."+db.quote(spec.at("table"));
        for (const auto& key : keys)
            db("SELECT 1 FROM "+table+" WHERE "+db.quote(spec.at("key"))+"=$1 FOR UPDATE",{key});
    }
    // Read all revisions in one snapshot after obtaining the write locks.
    return db(R"(SELECT json_agg(json_build_object('rev',coalesce(h.rev,0),'current',h.value,
        'base',b.value,'proposal',e.edit) ORDER BY e.pos)
        FROM jsonb_array_elements($2::jsonb) WITH ORDINALITY e(edit,pos)
        LEFT JOIN LATERAL (SELECT rev,value FROM oneqgis.feature_history
            WHERE layer=$1 AND uid=e.edit->>'uid' ORDER BY rev DESC LIMIT 1) h ON true
        LEFT JOIN oneqgis.feature_history b ON b.layer=$1 AND b.uid=e.edit->>'uid'
            AND b.rev=(e.edit->>'rev')::integer)",{spec.at("id"),edits}).at();
}

// The host holds the authorized project lock across this call, XML merge or
// feature mutation, and the final receipt. Replay precedes all stale checks.
std::pair<string,bool> begin_review(uintptr_t conn, const string& actor, const string& request) {
    Transaction db(conn);
    auto body = Json::parse(request);
    bool resolving = body.contains("resolution");
    const auto& cmd = body.at(resolving ? "resolution" : "edit");
    if (auto prior = replay(db,{cmd.at("id").get<string>()},actor,request)) return {*prior,false};
    if (resolving) {
        db("SELECT pg_advisory_xact_lock(hashtextextended($1,367))",{cmd.at("proposal")});
    } else if (db(R"(SELECT 1 FROM oneqgis.project_history h WHERE project=$1
        AND layer_id=$2 AND section=$3 AND held AND NOT EXISTS (
            SELECT FROM oneqgis.decision WHERE proposal=h.change_id) LIMIT 1)",
        {body.at("project"),cmd.at("layer"),cmd.at("section")}).size()) {
        return {"",true};
    }
    return {"",false};
}

namespace {
void notify(const Transaction& db, const string& topic, const string& kind,
            const string& actor, const string& ref) {
    db("INSERT INTO oneqgis.timeline(topic,kind,actor,ref) VALUES ($1,$2,$3,$4)",
       {topic,kind,actor,ref});
    db("SELECT pg_notify('oneqgis',$1)",{topic});
}

string acknowledge(const Transaction& db, const string& id, const string& actor,
                   const string& request, Json result) {
    auto number = db("SELECT nextval('oneqgis.change_number')").at();
    result["ack"][id] = number;
    auto reply = result.dump();
    record(db,id,number,actor,request,reply);
    return reply;
}
}

string finish_edit(uintptr_t conn, const string& actor, const string& request, const string& base,
                   bool held, bool merged, const string& before, const string& after) {
    Transaction db(conn);
    auto body = Json::parse(request);
    const auto& edit = body.at("edit");
    string id = edit.at("id"), project = body.at("project");
    auto reply = acknowledge(db,id,actor,request,{{"base",base},{"held",held},{"merged",merged}});
    db(R"(INSERT INTO oneqgis.project_history
        (change_id,project,layer_id,section,before_xml,after_xml,held)
        VALUES ($1,$2,$3,$4,$5,$6,$7))",
        {id,project,edit.at("layer"),edit.at("section"),before,after,held ? "true":"false"});
    if (held) notify(db,"review:"+project,"conflict",actor,id);
    return reply;
}

string finish_decision(uintptr_t conn, const string& actor, const string& request,
                       const string& topic, const Strings& ids) {
    Transaction db(conn);
    auto cmd = Json::parse(request).at("resolution");
    string id = cmd.at("id"), choice = cmd.at("choice");
    require(!ids.empty() && ids.front()==cmd.at("proposal").get<string>(),"Invalid proposal group");
    auto reply = acknowledge(db,id,actor,request,{{"resolved",ids}});
    db(R"(INSERT INTO oneqgis.decision(proposal,resolution,choice)
          SELECT value::uuid,$2::uuid,$3 FROM jsonb_array_elements_text($1::jsonb))",
       {Json(ids).dump(),id,choice});
    notify(db,topic,"resolved-"+choice,actor,ids.front());
    return reply;
}
}
