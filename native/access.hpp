#pragma once
#include "db.hpp"
#include <optional>
#include <tuple>

namespace qc {
struct Unauthorized : std::runtime_error { using runtime_error::runtime_error; };
using OptionalText = std::optional<string>;
using Device = std::tuple<int64_t,string,bool>;
using Download = std::tuple<int64_t,OptionalText,OptionalText,bool>;

bool admin_authorized(const string& header, const string& password);
Device authenticate(uintptr_t conn, const Strings& headers);
string manage(uintptr_t conn, const string& payload);
string devices(uintptr_t conn);
string package_name(const OptionalText& layer, const OptionalText& project);
string ticket(uintptr_t conn, int64_t device, const OptionalText& layer, const OptionalText& project);
Download redeem(uintptr_t conn, const string& path);

Json rowSecuredLayers(Transaction db, const Strings& schemas);
string dashboard(uintptr_t conn, const Strings& schemas);
void update_settings(uintptr_t conn, const string& name, bool enabled);
string catalog(uintptr_t conn, const Strings& schemas, std::optional<int64_t> device);
string resolve(uintptr_t conn, const Strings& schemas, int64_t device, const string& layer);
void grant(uintptr_t conn, const Strings& schemas, int64_t device, const Strings& layers);
Strings register_layers(uintptr_t conn, const Strings& schemas);
Json layerSchemas(Transaction db,const Strings& configured);
Json browseLayers(Transaction db,const string& schema,bool external=false);
Transaction layerDatabase(Transaction db,const Json& spec);
Json linkedLayers(Transaction db,std::optional<int64_t> device,const OptionalText& wanted);
Json verifySource(Transaction db,const Json& spec,const string& role);
void approveLayers(Transaction db,const Json& body);
}
