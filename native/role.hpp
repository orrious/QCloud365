#pragma once
#include "db.hpp"

namespace qc {
bool oidcEnabled();

// The internal ledger remains private to the service. Apply user DML on the
// source table as the approved role. On error Session rolls back the transaction.
inline Rows asUser(Transaction db, const string &query, const Strings &args) {
    if (!oidcEnabled())
        return db(query, args);
    auto role = db("SELECT nullif(current_setting('oneqgis.mapped_role',true),'')").at();
    if (role == "null")
        throw Forbidden("No authorized role");
    db("SET LOCAL row_security=on");
    db("SET LOCAL ROLE " + db.quote(role));
    auto result = db(query, args);
    db("RESET ROLE");
    return result;
}
}
