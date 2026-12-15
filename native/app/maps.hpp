#pragma once
#include "app.hpp"
namespace qc {
inline string renderer, rendererMode;
void configureRenderer();
string readOnlySnapshot(Transaction, const Json &, const string &, const string &);
string browserToken(const Request &);
struct MapRequest {
    string query, at;
    void prepare(Transaction, const User &, const Route &, const Request &, Reply &);
    void render(const string &id, Reply &) const;
};
}
