#pragma once
#include "app.hpp"
namespace qc {
inline const string databaseFile = env("ONEQGIS_DATABASE_FILE");
inline Json runtimeConfig;
inline std::atomic<bool> databaseSetup{false};
Connection databaseConnection(const Json &config);
void installSchema(Transaction db);
void configureDatabase();
void finishDatabaseSetup(const Request &request, const Json &body);
}
