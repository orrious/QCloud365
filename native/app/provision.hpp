#pragma once
#include "database.hpp"

namespace qc {
string credentialBase(const Json &config);
string randomSecret();
void savePrivateBytes(const string &path, const string &data);
// Returns the administrator's next step, or an empty object when ready.
Json managedCertificate(PGconn *server, const Json &runtime, bool exists, bool apply, Strings &issues);
}
