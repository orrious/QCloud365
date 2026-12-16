#include "offline.hpp"
#include "../visibility.hpp"

namespace qc {
namespace {
const Strings encrypted = configured("ONEQGIS_ENCRYPTED_PROJECTS");
bool protectedCache(const string &id) {
    // Until the native provider supports encrypted GeoPackages, refuse to
    // create plaintext copies. Standalone layers could belong to any project.
    return includes(encrypted,"*") || (id.empty() ? !encrypted.empty() : includes(encrypted,id));
}
int days() {
    auto value=env("ONEQGIS_OFFLINE_DAYS","30");
    require(std::regex_match(value,std::regex("[0-9]{1,4}")), "Invalid offline period");
    return std::stoi(value);
}
}

void allowCopy(const string &id) {
    permit(!protectedCache(id));
}

// A successful response is authoritative. Authentication failures, outages
// and unsupported schema changes must never be interpreted as a revocation.
Json accessStatus(Transaction db,const User &u,const Json &body) {
    const auto &requested=body.at("layers");
    require(requested.is_object() && requested.size()<=512,"Invalid cache inventory");
    auto ptr=reinterpret_cast<uintptr_t>(db.conn);
    Json catalogById=Json::object(), result=Json::object();
    for (auto &s : Json::parse(catalog(ptr,schemas,u.device)))
        catalogById[str(s,"id")]=s;
    for (auto &[id,known] : requested.items()) {
        require(uuid(id) && known.is_array(),"Invalid cache entry");
        if (!catalogById.contains(id)) {
            auto row=db(R"(SELECT NOT (has_schema_privilege(i.role_id,c.relnamespace,'USAGE')
                      AND has_table_privilege(i.role_id,c.oid,'SELECT')
                      AND NOT pg_has_role(i.role_id,c.relowner,'USAGE'))
                FROM oneqgis.layer l JOIN pg_class c ON c.oid=l.relation
                JOIN oneqgis.identity_session i ON i.session_id=$2 WHERE l.id=$1)",
                {id,to_string(u.device)});
            bool revoked=row.size() && row.at()=="t";
            auto link=db("SELECT definition,i.role_name FROM oneqgis.layer l JOIN oneqgis.identity_session i "
                         "ON i.session_id=$2 WHERE l.id=$1 AND l.relation IS NULL",{id,to_string(u.device)});
            if(link.size()) {
                auto spec=Json::parse(link.at());
                auto source=layerDatabase(db,spec);
                auto denied=source(R"(SELECT NOT (has_database_privilege($1::name,current_database(),'CONNECT')
                    AND has_schema_privilege($1::name,c.relnamespace,'USAGE') AND has_table_privilege($1::name,c.oid,'SELECT')
                    AND NOT pg_has_role($1::name,c.relowner,'USAGE')) FROM pg_class c
                    JOIN pg_database d ON d.datname=current_database() WHERE c.oid=$2 AND d.oid=$3)",
                    {link.at(0,1),spec.at("sourceOid"),spec.at("databaseOid")});
                revoked=denied.size() && denied.at()=="t";
            }
            result[id]={{"state",revoked ? "revoked":"unavailable"}};
            continue;
        }
        auto &spec=catalogById.at(id);
        Json removed=Json::array();
        string visibility;
        if (spec.value("rls",false)) {
            auto keys=visibleKeys(layerDatabase(db,spec),spec);
            visibility=hash(keys);
            auto visible=Json::parse(keys);
            for (auto &uid : known) {
                require(uid.is_string(),"Invalid cache key");
                if (!visible.contains(uid.get<string>())) removed.push_back(uid);
            }
        }
        result[id]={{"state","available"},{"editable",spec.at("editable")},
                    {"rls",spec.value("rls",false)},{"scope",visibility},{"remove",removed}};
    }
    return {{"actor",u.actor},{"layers",result},{"days",days()},
            {"requireLogin",env("ONEQGIS_OFFLINE_REQUIRE_LOGIN","false")!="false"},
            {"encrypted",encrypted}};
}

Json reviewLayer(Transaction db,const User &u,const string &id,const string &proof) {
    auto row=db(R"(SELECT definition FROM oneqgis.layer WHERE id=$1
        AND encode(sha256(convert_to($2::text||id::text||review_secret::text,'UTF8')),'hex')=$3)",
        {id,u.actor,proof});
    permit(row.size()==1);
    auto spec=Json::parse(row.at());
    spec["id"]=id;
    return spec;
}
}
