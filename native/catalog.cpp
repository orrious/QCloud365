#include "access.hpp"
#include "role.hpp"
#include <algorithm>
#include <map>
#include <regex>

namespace qc {
namespace {
using Tables = std::map<string,Json>;

Tables discover(const Transaction& db, const Strings& schemas, const string& oid = "") {
    if (schemas.empty()) return {};
    static const std::set<string> keys{"int2","int4","int8","text","varchar","uuid"};
    static const std::set<string> attributes{"float4","float8","numeric","bool","date","timestamp","timestamptz","jsonb"};
    static const std::set<string> shapes{"POINT","LINESTRING","POLYGON","MULTIPOINT","MULTILINESTRING","MULTIPOLYGON"};
    auto rows = db(R"(
        SELECT t.oid,n.nspname,t.relname,a.attname,ty.typname,format_type(a.atttypid,a.atttypmod),
               a.attnotnull,a.atthasdef,a.attidentity,a.attgenerated,
               a.attnum=i.indkey[0],public.postgis_typmod_type(a.atttypmod),
               public.postgis_typmod_srid(a.atttypmod),public.postgis_typmod_dims(a.atttypmod)
        FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
        JOIN pg_index i ON i.indrelid=t.oid AND i.indisprimary AND i.indnkeyatts=1
        JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum>0 AND NOT a.attisdropped
        JOIN pg_type ty ON ty.oid=a.atttypid
        WHERE n.nspname IN (SELECT jsonb_array_elements_text($1::jsonb))
          AND ($2='' OR t.oid=nullif($2,'')::oid) AND t.relkind='r' AND NOT t.relispartition
          AND ($3::boolean OR NOT t.relrowsecurity)
          AND NOT EXISTS (SELECT FROM pg_inherits WHERE t.oid IN (inhparent,inhrelid))
          AND NOT EXISTS (SELECT FROM pg_attribute b JOIN pg_type bt ON bt.oid=b.atttypid
                          WHERE b.attrelid=t.oid AND b.attnum>0 AND NOT b.attisdropped
                          AND bt.typnamespace<>'pg_catalog'::regnamespace AND bt.oid<>'public.geometry'::regtype)
          AND has_schema_privilege(n.oid,'USAGE') AND has_table_privilege(t.oid,'SELECT')
          AND has_table_privilege(t.oid,'TRIGGER')
        ORDER BY n.nspname,t.relname,a.attnum
    )",{Json(schemas).dump(),oid,oidcEnabled()?"true":"false"});
    Tables tables;
    std::set<string> invalid;
    for (int i=0; i<rows.size(); ++i) {
        auto relation = rows.at(i);
        const string schema = rows.at(i,1), name = rows.at(i,3), type = rows.at(i,4);
        if (schema=="oneqgis" || schema=="information_schema" || schema.starts_with("pg_")) continue;
        auto& spec = tables[relation];
        if (spec.is_null()) spec = {{"schema",schema},{"table",rows.at(i,2)},{"columns",Json::array()}};
        bool identity = !rows.at(i,8).empty(), generated = !rows.at(i,9).empty();
        bool automatic = rows.at(i,7)=="t" || identity, pk = rows.at(i,10)=="t";
        if (pk) {
            if (!keys.contains(type) || generated) invalid.insert(relation);
            spec["key"] = name;
            spec["automatic"] = automatic;
        } else if (type=="geometry") {
            string shape = rows.at(i,11), upper = shape;
            std::transform(shape.begin(),shape.end(),upper.begin(),[](unsigned char c){return std::toupper(c);});
            int srid = std::stoi(rows.at(i,12));
            if (spec.contains("geometry") || rows.at(i,13)!="2" || !shapes.contains(upper) ||
                srid<=0 || generated) invalid.insert(relation);
            spec["geometry"] = name;
            spec["shape"] = shape;
            spec["srid"] = srid;
        } else if (!keys.contains(type) && !attributes.contains(type)) {
            invalid.insert(relation);
        }
        spec["columns"].push_back({{"name",name},{"type",rows.at(i,5)},{"nullable",rows.at(i,6)!="t"},
            {"default",automatic},{"writable",!(pk || identity || generated)}});
    }
    std::erase_if(tables,[&](const auto& entry) {
        auto& [relation,spec] = entry;
        return invalid.contains(relation) || !spec.contains("geometry") || !spec.contains("key");
    });
    return tables;
}

string table(const Transaction& db, const Json& spec) {
    return db.quote(spec.at("schema"))+"."+db.quote(spec.at("table"));
}

// Restrict point lookups to one relation. Recheck the grant, definition and
// triggers after acquiring the table lock, before accessing feature history.
Json available(const Transaction& db, const Strings& schemas, std::optional<int64_t> device,
               const OptionalText& wanted = {}) {
    auto rows = db(R"(SELECT l.id,l.relation,l.definition,
            CASE WHEN i.role_id IS NOT NULL THEN has_table_privilege(i.role_id,l.relation,'INSERT,UPDATE,DELETE') END,c.relrowsecurity,
            CASE WHEN i.role_id IS NOT NULL THEN
              encode(sha256(convert_to(d.actor||l.id::text||l.review_secret::text,'UTF8')),'hex') END
        FROM oneqgis.layer l
        LEFT JOIN oneqgis.identity_session i ON i.session_id=nullif($1,'')::bigint
        LEFT JOIN oneqgis.device d ON i.session_id=d.id
        JOIN pg_class c ON c.oid=l.relation
        WHERE ($1='' OR (i.session_id IS NULL AND EXISTS (SELECT FROM oneqgis.layer_access a
            WHERE a.layer=l.id AND a.device=nullif($1,'')::bigint))
            OR (i.role_name=current_setting('oneqgis.mapped_role',true)
                AND has_schema_privilege(i.role_id,c.relnamespace,'USAGE')
                AND has_table_privilege(i.role_id,l.relation,'SELECT')
                AND NOT pg_has_role(i.role_id,c.relowner,'USAGE')))
        AND ($2='' OR l.id=nullif($2,'')::uuid)
        AND (SELECT count(*) FROM pg_trigger WHERE tgrelid=l.relation AND tgenabled IN ('O','A')
            AND tgname IN ('oneqgis_row','oneqgis_truncate')
            AND tgfoid='oneqgis.track_layer()'::regprocedure)=2 ORDER BY l.id)",
        {device ? std::to_string(*device) : "",wanted.value_or("")});
    Json result = Json::array();
    if (!rows.size() || (wanted && *wanted!=rows.at())) return result;
    auto live = discover(db,schemas,wanted ? rows.at(0,1) : "");
    for (int i=0; i<rows.size(); ++i) {
        auto it = live.find(rows.at(i,1));
        if (it==live.end() || it->second!=Json::parse(rows.at(i,2))) continue;
        auto spec = it->second;
        spec["id"] = rows.at(i);
        if (!rows.is_null(i,5) && rows.at(i,3)=="t") spec["reviewProof"]=rows.at(i,5);
        if (rows.at(i,4)=="t") spec["rls"] = true;
        if (!rows.is_null(i,3)) spec["editable"] = rows.at(i,3)=="t";
        result.push_back(std::move(spec));
    }
    return result;
}

void install_table(const Transaction& db, const Strings& schemas, const string& oid, const Json& spec) {
    auto relation = table(db,spec);
    db("LOCK TABLE "+relation+" IN SHARE ROW EXCLUSIVE MODE");
    auto locked = discover(db,schemas,oid);
    if (!locked.contains(oid) || locked.at(oid)!=spec) return;
    auto id = db("INSERT INTO oneqgis.layer(relation,definition) VALUES ($1,$2) RETURNING id",
                 {oid,spec.dump()}).at();
    // DDL cannot bind parameters. Quote the identifier and PostgreSQL UUID literal separately.
    std::unique_ptr<char,decltype(&PQfreemem)> literal(
        PQescapeLiteral(db.conn,id.data(),id.size()),PQfreemem);
    if (!literal) throw DatabaseError(nullptr);
    string fn = string(" EXECUTE FUNCTION oneqgis.track_layer(")+literal.get()+")";
    db("CREATE TRIGGER oneqgis_row AFTER INSERT OR UPDATE OR DELETE ON "+relation+" FOR EACH ROW"+fn);
    db("CREATE TRIGGER oneqgis_truncate BEFORE TRUNCATE ON "+relation+" FOR EACH STATEMENT"+fn);
    db("INSERT INTO oneqgis.feature_history(layer,uid,rev,value,operation,actor) SELECT $1,t."+
       db.quote(spec.at("key"))+"::text,1,(to_jsonb(t)-$2::text) || "
       "jsonb_build_object($2::text,public.ST_AsGeoJSON(t."+db.quote(spec.at("geometry"))+
       ",17,0)::jsonb),'BASELINE',current_user FROM "+relation+" t",{id,spec.at("geometry")});
}
}

Strings register_layers(uintptr_t conn, const Strings& schemas) {
    Transaction db(conn);
    db("SELECT pg_advisory_xact_lock(365,3)");
    auto candidates = discover(db,schemas);
    auto registered = db("SELECT relation FROM oneqgis.layer");
    for (int i=0; i<registered.size(); ++i) candidates.erase(registered.at(i));
    Strings skipped;
    for (auto& [oid,spec] : candidates) {
        db("SAVEPOINT one_layer");
        try {
            install_table(db,schemas,oid,spec);
        } catch (const DatabaseError& error) {
            db("ROLLBACK TO SAVEPOINT one_layer");
            skipped.push_back(oid+" ("+error.state+")");
        }
        db("RELEASE SAVEPOINT one_layer");
    }
    return skipped;
}

string catalog(uintptr_t conn, const Strings& schemas, std::optional<int64_t> device) {
    return available(Transaction(conn),schemas,device).dump();
}

void grant(uintptr_t conn, const Strings& schemas, int64_t device, const Strings& layers) {
    if (layers.empty()) return;
    Transaction db(conn);
    std::set<string> ids;
    for (auto& spec : available(db,schemas,{})) ids.insert(spec.at("id"));
    for (auto& id : layers) require(ids.erase(id)==1,"Duplicate or unknown layer");
    db(R"(INSERT INTO oneqgis.layer_access(device,layer)
          SELECT $1,value::uuid FROM jsonb_array_elements_text($2::jsonb))",
          {std::to_string(device),Json(layers).dump()});
}

string resolve(uintptr_t conn, const Strings& schemas, int64_t device, const string& layer) {
    Transaction db(conn);
    static const std::regex uuid("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}");
    if (!std::regex_match(layer,uuid)) throw Forbidden("Unknown layer");
    auto before = available(db,schemas,device,layer);
    if (before.empty()) throw Forbidden("Unavailable layer");
    db("LOCK TABLE "+table(db,before.at(0))+" IN ACCESS SHARE MODE");
    if (available(db,schemas,device,layer)!=before) throw Forbidden("Layer changed");
    return before.at(0).dump();
}
}
