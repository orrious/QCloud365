#pragma once
#include "database.hpp"

namespace qc {
string credentialBase(const Json &config);
string randomSecret();
void savePrivateBytes(const string &path, const string &data);
void generate(const string &base, const string &role, const string &cluster);
void validateBundle(const string &base, const string &role);
void publish(Transaction db, const string &name, const string &contents);
using SetupConnection = std::function<Connection()>;
Json restartWizard(const Json &body, const Json &runtime, const SetupConnection &connectSetup, Json &audit);
// Returns the administrator's next step, or an empty object when ready.
Json managedCertificate(PGconn *server, const Json &runtime, bool exists, bool apply, Strings &issues);
}
