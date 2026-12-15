#pragma once
#include "role.hpp"

namespace qc {
// Specs come from the live server catalog, never the request. An empty string
// denotes an unrestricted layer. An empty JSON object denies every row.
// Evaluate the actual source policy, including joins against other tables,
// without granting the mapped role access to the private journal.
inline string visibleKeys(Transaction db,const Json &spec) {
    if (!spec.value("rls",false)) return "";
    if (!oidcEnabled()) throw Forbidden("User role required");
    string table=db.quote(spec.at("schema"))+"."+db.quote(spec.at("table"));
    auto result=asUser(db,"SELECT coalesce(jsonb_object_agg("+db.quote(spec.at("key"))+
                       "::text,true),'{}') FROM "+table,{});
    return result.at();
}

inline bool visibleKey(Transaction db,const Json &spec,const string &uid) {
    auto table=db.quote(spec.at("schema"))+"."+db.quote(spec.at("table"));
    return asUser(db,"SELECT 1 FROM "+table+" WHERE "+db.quote(spec.at("key"))+"=$1",{uid}).size();
}

// A reused key does not confer visibility into its previous lifetime.
inline bool currentLifetime(Transaction db,const Json &spec,const Json &edit) {
    return !db("SELECT 1 FROM oneqgis.feature_history WHERE layer=$1 AND uid=$2 "
               "AND operation='DELETE' AND rev>=$3 LIMIT 1",
               {spec.at("id"),edit.at("uid"),edit.at("rev").dump()}).size();
}

inline bool canReview(Transaction db,const Json &spec,const Json &edits) {
    for (auto &edit : edits)
        if (!visibleKey(db,spec,edit.at("uid")) || !currentLifetime(db,spec,edit)) return false;
    return true;
}
}
