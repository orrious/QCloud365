#include "access.hpp"
#include "role.hpp"
#include <algorithm>
#include <map>
#include <regex>

namespace qc {
namespace {
using Tables = std::map<string,Json>;

Tables discover(const Transaction& db, const Strings& schemas, const string& oid = "", bool approved=true) {
    static const std::set<string> keys{"int2","int4","int8","text","varchar","uuid"};
    static const std::set<string> attributes{"float4","float8","numeric","bool","date","timestamp","timestamptz","jsonb"};
    static const std::set<string> shapes{"POINT","LINESTRING","POLYGON","MULTIPOINT","MULTILINESTRING","MULTIPOLYGON"};
    const string approval=approved?R"( OR EXISTS (
              SELECT FROM oneqgis.layer_source s WHERE s.namespace_id=n.oid AND s.schema_name=n.nspname
                AND (s.relation=0 OR (s.relation=t.oid AND s.table_name=t.relname))))":"";
    auto rows = db(R"(
        SELECT t.oid,n.nspname,t.relname,a.attname,ty.typname,format_type(a.atttypid,a.atttypmod),
               a.attnotnull,a.atthasdef,a.attidentity,a.attgenerated,
               a.attnum=i.indkey[0],public.postgis_typmod_type(a.atttypmod),
               public.postgis_typmod_srid(a.atttypmod),public.postgis_typmod_dims(a.atttypmod)
        FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
        JOIN pg_index i ON i.indrelid=t.oid AND i.indisprimary AND i.indnkeyatts=1
        JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum>0 AND NOT a.attisdropped
        JOIN pg_type ty ON ty.oid=a.atttypid
        WHERE (n.nspname IN (SELECT jsonb_array_elements_text($1::jsonb)))"+approval+R"()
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
    // SELECT is enough for this identity check. CREATE TRIGGER acquires the
    // write-blocking lock before the baseline is read, without granting DML.
    db("LOCK TABLE ONLY "+relation+" IN ACCESS SHARE MODE");
    if (db("SELECT to_regclass($1)::oid=$2::oid",{relation,oid}).at()!="t") return;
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

Json layerSchemas(Transaction db,const Strings& configured) {
    auto rows=db(R"(SELECT n.nspname,coalesce(bool_or(s.relation=0),false),count(s.relation) FILTER (WHERE s.relation<>0)
        FROM pg_namespace n LEFT JOIN oneqgis.layer_source s ON s.namespace_id=n.oid AND s.schema_name=n.nspname
        WHERE n.nspname NOT IN ('oneqgis','information_schema') AND n.nspname !~ '^pg_'
          AND has_schema_privilege(n.oid,'USAGE')
        GROUP BY n.nspname ORDER BY n.nspname='public' DESC,n.nspname)");
    Json items=Json::array();
    std::set<string> missing(configured.begin(),configured.end());
    for(int i=0;i<rows.size();++i) {
        bool automatic=missing.erase(rows.at(i)) || rows.at(i,1)=="t";
        items.push_back({{"name",rows.at(i)},{"automatic",automatic},{"selected",std::stoi(rows.at(i,2))}});
    }
    return {{"schemas",items},{"unavailable",missing}};
}

Json browseLayers(Transaction db,const string& schema,bool external) {
    auto candidates=discover(db,{schema},"",false);
    const string status=external?"false,false":R"(
        EXISTS (SELECT FROM oneqgis.layer WHERE relation=t.oid),
        EXISTS (SELECT FROM oneqgis.layer_source WHERE namespace_id=n.oid AND schema_name=n.nspname
                AND relation=t.oid AND table_name=t.relname))";
    auto rows=db(R"(SELECT t.oid,t.relname,t.relkind='r' AND NOT t.relispartition,
        has_table_privilege(t.oid,'SELECT'),has_table_privilege(t.oid,'TRIGGER'),t.relrowsecurity,
        EXISTS (SELECT FROM pg_index WHERE indrelid=t.oid AND indisprimary AND indnkeyatts=1),
        )"+status+R"(
        FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
        WHERE n.nspname::text=$1 AND t.relkind IN ('r','p','v','m','f')
          AND n.nspname NOT IN ('oneqgis','information_schema') AND n.nspname !~ '^pg_'
          AND has_schema_privilege(n.oid,'USAGE') AND EXISTS (
            SELECT FROM pg_attribute a JOIN pg_type ty ON ty.oid=a.atttypid
            WHERE a.attrelid=t.oid AND a.attnum>0 AND NOT a.attisdropped
              AND ty.typnamespace='public'::regnamespace AND ty.typname IN ('geometry','geography'))
        ORDER BY t.relname)",{schema});
    Json items=Json::array();
    for(int i=0;i<rows.size();++i) {
        auto oid=rows.at(i);
        string reason;
        if(rows.at(i,2)!="t") reason="Requires an ordinary, non-partitioned table";
        else if(rows.at(i,3)!="t") reason="Missing SELECT permission";
        else if(rows.at(i,4)!="t") reason="Missing TRIGGER permission";
        else if(rows.at(i,5)=="t" && !oidcEnabled()) reason="Row-level security requires OpenID";
        else if(rows.at(i,6)!="t") reason="Requires a single-column primary key";
        else if(!candidates.contains(oid)) reason="Check the key, field types and single 2D geometry with a declared SRID";
        else if(rows.at(i,7)=="t") reason="Already tracked";
        items.push_back({{"table",rows.at(i,1)},{"oid",oid},{"reason",reason},{"selected",rows.at(i,8)=="t"}});
    }
    return {{"tables",items}};
}

void approveLayers(Transaction db,const Json& body) {
    db("SELECT pg_advisory_xact_lock(365,3)");
    auto schema=body.at("schema").get<string>();
    auto ns=db(R"(SELECT oid FROM pg_namespace WHERE nspname::text=$1 AND nspname !~ '^pg_'
         AND nspname NOT IN ('oneqgis','information_schema') AND has_schema_privilege(oid,'USAGE'))",{schema});
    if(!ns.size()) throw Forbidden("Unavailable schema");
    auto approve=[&](const string& oid,const string& name) {
        db("INSERT INTO oneqgis.layer_source(namespace_id,schema_name,relation,table_name) "
           "VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING",{ns.at(),schema,oid,name});
    };
    auto& tables=body.at("tables");
    bool automatic=body.at("automatic").get<bool>();
    require(tables.is_array() && automatic==tables.empty(),"Select tables or approve the schema.");
    if(automatic) {
        approve("0","");
    } else {
        auto candidates=discover(db,{schema},"",false);
        for(auto& item:tables) {
            auto oid=item.at("oid").get<string>();
            auto name=item.at("table").get<string>();
            require(candidates.contains(oid) && candidates.at(oid).at("table")==name,
                    "A table changed or is ineligible. Refresh the table list.");
            approve(oid,name);
        }
    }
    db("SELECT pg_notify('oneqgis','catalog')");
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
            skipped.push_back(spec.at("schema").get<string>()+"."+spec.at("table").get<string>()+
                              " (SQLSTATE "+error.state+")");
        }
        db("RELEASE SAVEPOINT one_layer");
    }
    return skipped;
}

Json verifySource(Transaction db,const Json& spec,const string& role) {
    string oid=spec.at("sourceOid");
    auto rows=db(R"(SELECT l.definition,t.relrowsecurity,
        has_table_privilege(coalesce(nullif($3,'')::name,current_user),t.oid,'INSERT,UPDATE,DELETE')
        FROM oneqgis.layer l JOIN pg_class t ON t.oid=l.relation WHERE l.id=$1 AND t.oid=$2
        AND ($3='' OR (has_database_privilege($3::name,current_database(),'CONNECT')
            AND has_schema_privilege($3::name,t.relnamespace,'USAGE')
            AND has_table_privilege($3::name,t.oid,'SELECT')
            AND NOT pg_has_role($3::name,t.relowner,'USAGE')))
        AND (SELECT count(*) FROM pg_trigger WHERE tgrelid=t.oid AND tgenabled IN ('O','A')
            AND tgname IN ('oneqgis_row','oneqgis_truncate')
            AND tgfoid='oneqgis.track_layer()'::regprocedure)=2)",{spec.at("id"),oid,role});
    if(!rows.size()) return nullptr;
    auto definition=Json::parse(rows.at());
    auto live=discover(db,{spec.at("schema")},oid,false);
    if(!live.contains(oid) || live.at(oid)!=definition) return nullptr;
    for(auto &[k,value]:definition.items()) if(!spec.contains(k)||spec.at(k)!=value) return nullptr;
    db("LOCK TABLE ONLY "+table(db,spec)+" IN ACCESS SHARE MODE");
    Json item=spec;
    item["editable"]=rows.at(0,2)=="t";
    if(rows.at(0,1)=="t") item["rls"]=true;
    if(!role.empty()) db("SELECT set_config('oneqgis.mapped_role',$1,true)",{role});
    return item;
}

string catalog(uintptr_t conn, const Strings& schemas, std::optional<int64_t> device) {
    auto items=available(Transaction(conn),schemas,device);
    for(auto& item:linkedLayers(Transaction(conn),device,{})) items.push_back(std::move(item));
    return items.dump();
}

void grant(uintptr_t conn, const Strings& schemas, int64_t device, const Strings& layers) {
    if (layers.empty()) return;
    Transaction db(conn);
    std::set<string> ids;
    for (auto& spec : available(db,schemas,{})) ids.insert(spec.at("id"));
    for (auto& spec : linkedLayers(db,{},{})) ids.insert(spec.at("id"));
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
    if (before.empty()) {
        auto linked=linkedLayers(db,device,layer);
        if(linked.empty()) throw Forbidden("Unavailable layer");
        return linked.at(0).dump();
    }
    db("LOCK TABLE "+table(db,before.at(0))+" IN ACCESS SHARE MODE");
    if (available(db,schemas,device,layer)!=before) throw Forbidden("Layer changed");
    return before.at(0).dump();
}
}
