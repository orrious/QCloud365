#pragma once
#include "db.hpp"
#include <utility>

namespace qc {
struct Route {
    string endpoint = "unknown";
    string ref;
    string label = "unknown";
    bool management = false;
    bool guarded = false;
    enum class Body { none, settings, project, layer, demo } body = Body::none;

    string sessionCookie, setupCookie;

    size_t bodyLimit() const {
        if (body!=Body::settings || endpoint=="admin_projects") return 65536;
        return endpoint=="database_setup" ? 8192 : 2048;
    }
    size_t body_size(const Strings& lengths, bool transfer_encoded, const Strings& origins,
                     const Strings& markers, const string& origin) const;
    std::vector<std::pair<string,string>> headers(int status, const string& type, size_t length) const;
};

Route route(const string& method, const string& path, const Strings& plugins);
}
