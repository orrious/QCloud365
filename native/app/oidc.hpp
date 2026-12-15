#pragma once
#include "app.hpp"

namespace qc {
bool oidcEnabled();
void configureIdentity();
Json userInventory(Transaction);
void registerLocalUser(Transaction,const string &);
Json manageUser(Transaction,const Json &);
Json beginSignIn();
Json completeSignIn(const Json &body);
Json refreshSignIn(const string &secret);
Json exchangeSignIn(const string &code);
void checkIdentity(Transaction db, int64_t session);
}
