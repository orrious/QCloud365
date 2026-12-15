#include "receipt.hpp"
#include "visibility.hpp"
#include "db.hpp"
#include <algorithm>
#include <map>
#include <regex>

namespace qc {
namespace {
using std::to_string;

Json parse(const string& data) {
    return Json::parse(data, [](int depth, Json::parse_event_t, Json&) {
        require(depth < 128, "JSON nesting limit");
        return true;
    });
}

void revision(const Json& value) {
    require(value.is_number_integer() && value >= 0 && value <= INT32_MAX, "Invalid revision");
}

struct Stage {
    int rev = 0;
    Json patch;
    Strings reasons;
};

struct Change {
    string key;
    int rev;
    string number;
};

struct Layer {
    Transaction db;
    Json spec;
    string id, table, pk, geometry;
    bool automatic;
    std::set<string> writable;

    Layer(uintptr_t conn, const string& metadata)
        : db(conn), spec(parse(metadata)), id(spec.at("id")),
          table(db.quote(spec.at("schema")) + "." + db.quote(spec.at("table"))),
          pk(db.quote(spec.at("key"))), geometry(spec.at("geometry")), automatic(spec.at("automatic")) {
        for (auto& column : spec.at("columns"))
            if (column.at("writable")) writable.insert(column.at("name"));
    }

    string pull(const Json& body) const {
        auto& known = body.at("known");
        require(known.is_object(), "Invalid revision map");
        for (const auto& value : known) revision(value);
        revision(body.at("conflict"));
        auto keys = visibleKeys(db,spec);
        auto rows = db(R"(SELECT DISTINCT ON (uid) uid,rev,value,ephemeral_id
            FROM oneqgis.feature_history
            WHERE layer=$1 AND ($3='' OR uid IN (SELECT jsonb_object_keys(nullif($3,'')::jsonb)))
              AND rev>coalesce(($2::jsonb->>uid)::integer,0)
            ORDER BY uid,rev DESC)", {id,known.dump(),keys});
        // Only typed integer and JSONB columns are emitted verbatim.
        string output = R"({"features":{)";
        for (int i=0; i<rows.size(); ++i) {
            if (i) output += ',';
            output += Json(rows.at(i)).dump() + R"(:{"rev":)" + rows.at(i,1)
                + R"(,"v":)" + rows.at(i,2) + R"(,"ephemeral_id":)" + Json(rows.at(i,3)).dump() + "}";
        }
        // Only return cache removals for keys supplied by this client. No hidden
        // revision, actor, geometry or indication of deletion vs policy change.
        if (!keys.empty()) {
            auto visible=Json::parse(keys);
            for (auto& [key,rev] : known.items()) {
                if (visible.contains(key)) continue;
                if (output.back()!='{') output+=',';
                output+=Json(key).dump()+R"(:{"rev":0,"v":null,"evict":true})";
            }
        }
        auto conflicts = db(R"(SELECT id,uid,to_json(fields),ephemeral_id FROM oneqgis.feature_conflict
            WHERE layer=$1 AND NOT ('offline'=ANY(fields)) AND ($2='' OR uid IN (SELECT jsonb_object_keys(nullif($2,'')::jsonb)))
            AND NOT EXISTS (SELECT FROM oneqgis.decision d
            WHERE d.proposal=(feature_conflict.proposal->>'id')::uuid) ORDER BY id)", {id,keys});
        Json list = Json::array();
        for (int i=0; i<conflicts.size(); ++i)
            list.push_back({{"id",parse(conflicts.at(i))},{"uid",conflicts.at(i,1)},
                            {"fields",parse(conflicts.at(i,2))},{"ephemeral_id",conflicts.at(i,3)}});
        return output + R"(},"replaceConflicts":true,"conflicts":)" + list.dump() + "}";
    }

    void validate(const Json& edit, bool review=false) const {
        require(edit.is_object() && edit.size()==5u+edit.contains("expected"), "Invalid edit");
        const string uid = edit.at("uid"), kind = edit.at("kind"), uuid = edit.at("id");
        static const std::regex canonical("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}");
        require(std::regex_match(uuid, canonical) && !uid.empty(), "Invalid change ID or feature key");
        revision(edit.at("rev"));
        require((kind=="insert" || kind=="update" || kind=="delete") &&
                (kind=="insert")== (edit.at("rev")==0), "Invalid operation or revision");
        if (oidcEnabled() && !review) {
            auto privilege = kind=="insert" ? "INSERT" : kind=="delete" ? "DELETE" : "UPDATE";
            if (db("SELECT has_table_privilege(current_setting('oneqgis.mapped_role')::name,"
                   "$1::regclass,$2)", {table,privilege}).at() != "t")
                throw Forbidden("Operation denied");
        }
        auto& patch = edit.at("changes");
        require(patch.is_object() && !(kind=="delete" && !patch.empty()) &&
                !(kind=="update" && patch.empty()), "Invalid fields");
        for (auto& [name,value] : patch.items()) {
            require(writable.contains(name), "Field is not writable");
            if (name==geometry && !value.is_null())
                require(value.is_object() && value.size()==2 && value.contains("coordinates") &&
                        value.at("type")==spec.at("shape"), "Expected layer-native GeoJSON geometry");
        }
        if (edit.contains("expected"))
            require(kind!="insert" && edit.at("expected").is_object(), "Invalid local base");
    }

    Stage stage(const Json& edit) const {
        const string uid = edit.at("uid"), kind = edit.at("kind");
        Stage result{0,edit.at("changes"),{}};
        if (kind=="insert" && automatic) return result;
        auto latest = db(R"(SELECT rev,value FROM oneqgis.feature_history
            WHERE layer=$1 AND uid=$2 ORDER BY rev DESC LIMIT 1)", {id,uid});
        if (latest.size()) result.rev = std::stoi(latest.at());
        if (spec.value("rls",false) && (kind!="insert" || result.rev) &&
            (!visibleKey(db,spec,uid) || !currentLifetime(db,spec,edit)))
            throw Forbidden("Feature unavailable");
        if (kind=="insert") {
            if (result.rev) result.reasons.push_back("duplicate");
            return result;
        }
        auto original = db("SELECT value FROM oneqgis.feature_history WHERE layer=$1 AND uid=$2 AND rev=$3",
                           {id,uid,edit.at("rev").dump()});
        require(original.size() && original.at()!="null", "Unknown or deleted base");
        Json base = parse(original.at()), remote = parse(latest.at(0,1));
        if (edit.contains("expected")) {
            auto& expected = edit.at("expected");
            auto& fields = kind=="delete" ? base : result.patch;
            require(fields.size()==expected.size(), "Invalid expected fields");
            for (auto& [key,value] : expected.items())
                require(fields.contains(key), "Invalid expected fields");
            base.update(expected);
        }
        if (kind=="delete") {
            if (remote.is_null()) result.patch = nullptr;
            else if (remote!=base) result.reasons.push_back("deletion");
        } else if (remote.is_null()) {
            result.reasons.push_back("deletion");
        } else {
            for (auto& [key,value] : edit.at("changes").items()) {
                if (remote.at(key)==value) result.patch.erase(key);
                else if (remote.at(key)!=base.at(key)) result.reasons.push_back(key);
            }
        }
        return result;
    }

    Change mutate(const Json& edit, const Stage& staged) const {
        const string uid = edit.at("uid"), kind = edit.at("kind");
        if ((kind=="update" && staged.patch.empty()) || (kind=="delete" && staged.patch.is_null()))
            return {uid,staged.rev,db("SELECT nextval('oneqgis.change_number')").at()};

        Strings args, names, expressions, clauses;
        auto bind = [&](string value) {
            args.push_back(std::move(value));
            return "$"+to_string(args.size());
        };
        string sql;
        if (kind=="delete") {
            sql = "DELETE FROM "+table+" WHERE "+pk+"="+bind(uid);
        } else {
            Json values = staged.patch;
            if (kind=="insert" && !automatic) values[spec.at("key").get<string>()] = uid;
            for (auto& [key,value] : values.items()) {
                string column = db.quote(key);
                string expr;
                if (key==geometry && !value.is_null()) {
                    expr = "public.ST_SetSRID(public.ST_GeomFromGeoJSON("+bind(value.dump())+"::jsonb),";
                    expr += bind(spec.at("srid").dump())+"::integer)";
                } else {
                    expr = "(jsonb_populate_record(NULL::"+table+","+bind(Json{{key,value}}.dump())
                         + "::jsonb))."+column;
                }
                names.push_back(column);
                expressions.push_back(expr);
                clauses.push_back(column+"="+expr);
            }
            if (kind=="insert") {
                sql = "INSERT INTO "+table;
                sql += names.empty() ? " DEFAULT VALUES" :
                    " ("+join(names)+") OVERRIDING SYSTEM VALUE VALUES ("+join(expressions)+")";
            } else {
                sql = "UPDATE "+table+" SET "+join(clauses)+" WHERE "+pk+"="+bind(uid);
            }
        }
        auto changed = asUser(db,sql+" RETURNING "+pk+"::text",args);
        require(changed.size()==1, "Feature unavailable");
        auto row = db(R"(SELECT rev,ephemeral_id FROM oneqgis.feature_history
            WHERE layer=$1 AND uid=$2 AND transaction_id=pg_current_xact_id()
            ORDER BY rev DESC LIMIT 1)", {id,changed.at()});
        return {changed.at(),std::stoi(row.at()),row.at(0,1)};
    }

    string push(Json request, const string& actor) const {
        request["layer"] = id;
        auto& edits = request.at("edits");
        require(edits.is_array() && !edits.empty() && edits.size()<=64, "Expected one command");
        std::set<string> ids;
        std::map<string,size_t> keys;
        for (size_t i=0; i<edits.size(); ++i) {
            validate(edits[i]);
            require(ids.insert(edits[i].at("id")).second, "Duplicate change ID");
            require(keys.emplace(edits[i].at("uid").get<string>(),i).second, "Duplicate feature key");
        }
        const string payload = request.dump();
        if (auto prior = replay(db,ids,actor,payload)) return *prior;

        db("SELECT set_config('oneqgis.client',$1,true)", {actor});
        for (auto& [uid,index] : keys)
            if (!automatic || edits[index].at("kind")!="insert")
                db("SELECT 1 FROM "+table+" WHERE "+pk+"=$1 FOR UPDATE",{uid});
        std::vector<Stage> stages;
        for (auto& edit : edits) stages.push_back(stage(edit));

        auto open = db(R"(SELECT f.uid,f.proposal FROM oneqgis.feature_conflict f
            WHERE f.layer=$1 AND NOT ('offline'=ANY(f.fields)) AND f.uid IN (SELECT e->>'uid' FROM jsonb_array_elements($2::jsonb) e)
            AND NOT EXISTS (SELECT FROM oneqgis.decision d WHERE d.proposal=(f.proposal->>'id')::uuid))",
            {id,edits.dump()});
        for (int i=0; i<open.size(); ++i) {
            size_t index = keys.at(open.at(i));
            auto& staged = stages[index];
            if (!staged.reasons.empty() || staged.patch.is_null()) continue;
            auto proposal = parse(open.at(i,1));
            auto& kind = edits[index].at("kind");
            if (kind!="update" || proposal.at("kind")!="update")
                staged.reasons.push_back(kind=="delete" || proposal.at("kind")=="delete" ? "deletion" : "duplicate");
            else
                for (auto& [key,value] : staged.patch.items())
                    if (proposal.at("changes").contains(key)) staged.reasons.push_back(key);
        }
        bool held = std::any_of(stages.begin(),stages.end(),[](auto& s){ return !s.reasons.empty(); });
        std::vector<Change> changes;
        if (!held) {
            db("SAVEPOINT layer_command");
            try {
                for (size_t i=0; i<edits.size(); ++i)
                    changes.push_back(mutate(edits[i],stages[i]));
            } catch (const DatabaseError& error) {
                if (!error.constraint()) throw;
                db("ROLLBACK TO SAVEPOINT layer_command");
                stages.at(changes.size()).reasons.push_back("constraint");
                changes.clear();
                held = true;
            }
            db("RELEASE SAVEPOINT layer_command");
        }
        if (held) {
            db("SELECT pg_advisory_xact_lock(365,2)");
            for (size_t i=0; i<edits.size(); ++i) {
                auto& staged = stages[i];
                auto& edit = edits[i];
                if (staged.reasons.empty()) staged.reasons.push_back("group");
                auto record = db(R"(INSERT INTO oneqgis.feature_conflict
                    (layer,uid,base_rev,server_rev,proposal,fields,actor)
                    VALUES ($1,$2,$3,$4,$5,ARRAY(SELECT jsonb_array_elements_text($6::jsonb)),$7)
                    RETURNING ephemeral_id)", {id,edit.at("uid"),edit.at("rev").dump(),to_string(staged.rev),
                    edit.dump(),Json(staged.reasons).dump(),actor});
                changes.push_back({edit.at("uid"),staged.rev,record.at()});
            }
        }
        Json result = {{"ack",Json::object()},{"held",held},{"keys",Json::object()},{"revisions",Json::object()}};
        for (size_t i=0; i<edits.size(); ++i) {
            const string uid = edits[i].at("uid"), uuid = edits[i].at("id");
            result["ack"][uuid] = changes[i].number;
            result["revisions"][uid] = changes[i].rev;
            if (!held && edits[i].at("kind")=="insert") result["keys"][uid] = changes[i].key;
        }
        const string reply = result.dump();
        for (size_t i=0; i<edits.size(); ++i)
            record(db,edits[i].at("id"),changes[i].number,actor,payload,reply);
        return reply;
    }
};
}

string exchange(uintptr_t conn, const string& metadata, const string& payload,
                const string& actor, bool editable) {
    auto body = parse(payload);
    const string client = body.at("client");
    require(!client.empty() && std::count_if(client.begin(),client.end(),
        [](unsigned char c){return (c & 0xc0)!=0x80;}) <= 64, "Expected client label");
    Layer layer(conn,metadata);
    if (body.size()==3 && body.contains("known") && body.contains("conflict"))
        return layer.pull(body);
    require(body.size()==2 && body.contains("edits"), "Invalid exchange");
    if (!editable || !layer.spec.value("editable", true)) throw Forbidden("Read only");
    return layer.push(std::move(body),actor);
}

void resolve_group(uintptr_t conn,const string& metadata,const string& payload,const string& actor) {
    Layer layer(conn,metadata);
    layer.db("SELECT set_config('oneqgis.client',$1,true)",{actor});
    for (const auto& row : parse(payload)) {
        auto edit = row.at("proposal");
        layer.validate(edit);
        Stage staged{row.at("rev").get<int>(),edit.at("changes"),{}};
        if (row.at("current").is_null()) {
            if (edit.at("kind")=="delete") continue;
            if (edit.at("kind")=="update") {
                // Restore only writable fields and preserve the original key,
                // even if the next edit in the group uses an identity default.
                const auto& base = row.at("base");
                require(base.is_object(),"Missing restoration base");
                for (const auto& name : layer.writable)
                    if (base.contains(name) && !staged.patch.contains(name))
                        staged.patch[name] = base.at(name);
                auto restore = layer;
                restore.automatic = false;
                edit["kind"] = "insert";
                restore.mutate(edit,staged);
                continue;
            }
        } else if (edit.at("kind")=="insert" && !layer.automatic) {
            edit["kind"] = "update";
        }
        layer.mutate(edit,staged);
    }
}
}

namespace qc {
// Write-only intake. Do not look up source values or leak current revisions.
// Existing conflict review re-authorizes the reviewer and performs all source
// writes as that reviewer. The original author's UUIDs remain idempotent.
string holdOffline(uintptr_t conn,const string &metadata,const string &payload,const string &actor) {
    Layer layer(conn,metadata);
    auto db=layer.db;
    auto request=parse(payload);
    auto &edits=request.at("edits");
    require(request.size()==2 && request.at("client").is_string() && edits.is_array() &&
            !edits.empty() && edits.size()<=64,"Invalid offline command");
    request["layer"]=layer.id;
    std::set<string> ids,uids;
    for (auto &edit : edits) {
        layer.validate(edit,true);
        require(ids.insert(edit.at("id")).second && uids.insert(edit.at("uid")).second,"Duplicate edit");
    }
    // A lost acknowledgment can precede revocation. Return that same receipt.
    if (auto prior=replay(db,ids,actor,request.dump())) return *prior;
    Json reply={{"ack",Json::object()},{"held",true},{"keys",Json::object()},{"revisions",Json::object()}};
    for (auto &edit : edits) {
        auto row=db(R"(INSERT INTO oneqgis.feature_conflict
            (layer,uid,base_rev,server_rev,proposal,fields,actor)
            VALUES ($1,$2,$3,0,$4,ARRAY['offline'],$5) RETURNING ephemeral_id)",
            {layer.id,edit.at("uid"),edit.at("rev").dump(),edit.dump(),actor});
        reply["ack"][edit.at("id").get<string>()]=row.at();
        reply["revisions"][edit.at("uid").get<string>()]=edit.at("rev");
    }
    auto result=reply.dump();
    for (auto &id:ids)
        record(db,id,reply.at("ack").at(id),actor,request.dump(),result);
    return result;
}
}
