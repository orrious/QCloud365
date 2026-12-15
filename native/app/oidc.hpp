#pragma once
#include "app.hpp"

namespace qc {
bool oidcEnabled();
void configureIdentity();
Json beginSignIn();
Json completeSignIn(const Json &body);
Json refreshSignIn(const string &secret);
Json exchangeSignIn(const string &code);
void checkIdentity(Transaction db, int64_t session);
}
