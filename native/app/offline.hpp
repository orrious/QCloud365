#pragma once
#include "app.hpp"

namespace qc {
Json accessStatus(Transaction, const User &, const Json &);
Json reviewLayer(Transaction, const User &, const string &, const string &);
string holdOffline(uintptr_t, const string &, const string &, const string &);
void allowCopy(const string &project);
}
