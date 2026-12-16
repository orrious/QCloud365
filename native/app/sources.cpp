#include "app.hpp"
#include "../role.hpp"

namespace qc {
Json databaseChoices(Transaction db) {
    auto rows=db(R"(SELECT datname FROM pg_catalog.pg_database WHERE NOT datistemplate
        AND datallowconn AND has_database_privilege(oid,'CONNECT')
        ORDER BY datname=current_database() DESC,datname)");
    Strings names;
    for(int i=0;i<rows.size();++i) names.push_back(rows.at(i));
    return {{"current",PQdb(db.conn)},{"names",names}};
}

Json sourceSchemas(Transaction db) {
    auto rows=db(R"(SELECT nspname FROM pg_namespace WHERE has_schema_privilege(oid,'USAGE')
        AND nspname NOT IN ('oneqgis','information_schema') AND nspname !~ '^pg_'
        ORDER BY nspname='public' DESC,nspname)");
    Json result=Json::array();
    for(int i=0;i<rows.size();++i) result.push_back({{"name",rows.at(i)},{"automatic",false}});
    return {{"schemas",result}};
}

namespace {
string databaseOid(Transaction db) {
    return db("SELECT oid FROM pg_database WHERE datname=current_database()").at();
}

void prepareLedger(Transaction db,Transaction source) {
    source("SELECT pg_advisory_xact_lock(365,3)");
    auto ns=source(R"(SELECT nspowner=current_user::regrole,
        EXISTS (SELECT FROM pg_class c WHERE c.relnamespace=n.oid)
        OR EXISTS (SELECT FROM pg_proc p WHERE p.pronamespace=n.oid)
        FROM pg_namespace n WHERE nspname='oneqgis')");
    if(!ns.size()) {
        require(source("SELECT has_database_privilege(current_database(),'CREATE')").at()=="t",
            "Ask the DBA to create an empty oneqgis schema owned by the service login in this source database.");
        source("CREATE SCHEMA oneqgis");
    } else {
        require(ns.at()=="t","The source oneqgis schema must belong to the service login.");
        if(ns.at(0,1)=="t") {
            require(source("SELECT to_regclass('oneqgis.link_origin') IS NOT NULL").at()=="t" &&
                source("SELECT 1 FROM oneqgis.link_origin WHERE catalog=$1",{databaseOid(db)}).size(),
                "The source oneqgis schema is already in use by another installation.");
            return;
        }
    }
    source("REVOKE ALL ON SCHEMA oneqgis FROM PUBLIC");
    source("CREATE SEQUENCE oneqgis.change_number");
    sql(source.conn,file("layers/schema.sql"));
    sql(source.conn,file("layers/source.sql"));
    sql(source.conn,file("layers/design.sql"));
    sql(source.conn,file("layers/timeline.sql"));
    source("INSERT INTO oneqgis.link_origin(catalog) VALUES ($1)",{databaseOid(db)});
}
}

Json registerSource(Transaction db,const Json &body) {
    auto name=str(body,"database");
    require(!name.empty() && name!=PQdb(db.conn) && !body.at("automatic").get<bool>(),
            "Select individual tables in an additional database.");
    db("SELECT pg_advisory_xact_lock(365,3)");
    auto source=sourceDatabase(db,name);
    prepareLedger(db,source);
    approveLayers(source,body);
    auto skipped=register_layers(reinterpret_cast<uintptr_t>(source.conn),{});
    require(skipped.empty(),"Source tracking failed. Check the table permissions, existing triggers and locks.");
    for(auto &table:body.at("tables")) {
        auto row=source("SELECT id,definition FROM oneqgis.layer WHERE relation=$1",{table.at("oid")});
        require(row.size()==1,"The source changed. Refresh the list.");
        auto spec=Json::parse(row.at(0,1));
        spec.update({{"database",name},{"databaseOid",databaseOid(source)},{"sourceOid",table.at("oid")}});
        spec["id"]=row.at();
        require(!verifySource(source,spec,"").is_null(),"Source definition or tracking triggers changed.");
        spec.erase("id");
        // A retry can encounter a committed source ledger after the catalog
        // connection failed. Reuse its UUID and never replace a different link.
        check(db("INSERT INTO oneqgis.layer(id,relation,definition) VALUES($1,NULL,$2) "
                 "ON CONFLICT(id) DO UPDATE SET definition=excluded.definition "
                 "WHERE oneqgis.layer.relation IS NULL AND oneqgis.layer.definition=excluded.definition RETURNING id",
                 {row.at(),spec.dump()}).size());
    }
    return {{"database",name},{"added",body.at("tables").size()}};
}

Json linkedLayers(Transaction db,std::optional<int64_t> device,const OptionalText& wanted) {
    auto rows=db(R"(SELECT l.id,l.definition,i.role_name,
         encode(sha256(convert_to(d.actor||l.id::text||l.review_secret::text,'UTF8')),'hex')
        FROM oneqgis.layer l LEFT JOIN oneqgis.identity_session i ON i.session_id=nullif($1,'')::bigint
        LEFT JOIN oneqgis.device d ON i.session_id=d.id
        WHERE l.relation IS NULL AND ($2='' OR l.id=nullif($2,'')::uuid)
        AND ($1='' OR (i.session_id IS NULL AND EXISTS (SELECT FROM oneqgis.layer_access a
             WHERE a.layer=l.id AND a.device=nullif($1,'')::bigint))
             OR i.role_name=current_setting('oneqgis.mapped_role',true)) ORDER BY l.id)",
        {device?to_string(*device):"",wanted.value_or("")});
    Json result=Json::array();
    Set unavailable;
    for(int i=0;i<rows.size();++i) {
        auto spec=Json::parse(rows.at(i,1));
        spec["id"]=rows.at(i);
        if(device && oidcEnabled() && rows.is_null(i,2)) continue;
        auto name=str(spec,"database");
        if(unavailable.contains(name)) continue;
        try {
            auto source=layerDatabase(db,spec);
            if(databaseOid(source)!=str(spec,"databaseOid")) continue;
            source("SAVEPOINT check_link");
            Json item;
            try {
                item=verifySource(source,spec,rows.is_null(i,2)?"":rows.at(i,2));
            } catch(const DatabaseError &) {
                source("ROLLBACK TO SAVEPOINT check_link");
                throw;
            }
            source("RELEASE SAVEPOINT check_link");
            if(item.is_null()) continue;
            if(!rows.is_null(i,3) && item.at("editable")==true) item["reviewProof"]=rows.at(i,3);
            result.push_back(std::move(item));
        } catch(const std::exception &) {
            // Unavailable sources must not prevent administration of healthy
            // databases. Never return a stale grant from the saved definition.
            if(wanted) throw;
            unavailable.insert(name);
            log("source.unavailable",{{"database",name}},true);
        }
    }
    return result;
}
}
