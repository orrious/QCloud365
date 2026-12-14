#pragma once
#include "db.hpp"
#include <optional>

namespace qc {
// All command types share one UUID namespace. Take the locks in the same
// order, then read in a fresh statement so a concurrent commit is visible.
inline std::optional<string> replay(const Transaction& db, const std::set<string>& ids,
                                    const string& actor, const string& request) {
    for (const auto& id : ids)
        db("SELECT pg_advisory_xact_lock(hashtextextended($1,365))",{id});
    auto prior = db(R"(SELECT actor,request=$1::jsonb,result FROM oneqgis.receipt
        WHERE change_id=ANY($2::uuid[]))",{request,"{"+join(Strings(ids.begin(),ids.end()))+"}"});
    if (!prior.size()) return std::nullopt;
    if (prior.size()!=int(ids.size())) throw Reused("Partial replay");
    for (int i=0; i<prior.size(); ++i)
        if (prior.at(i)!=actor || prior.at(i,1)!="t") throw Reused("Change ID already in use");
    return prior.at(0,2);
}

inline void record(const Transaction& db, const string& id, const string& number,
                   const string& actor, const string& request, const string& result) {
    db("INSERT INTO oneqgis.receipt(change_id,ephemeral_id,actor,request,result) VALUES ($1,$2,$3,$4,$5)",
       {id,number,actor,request,result});
}
}
