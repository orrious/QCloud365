#pragma once
#include "app.hpp"
namespace qc {
inline const string databaseFile = env("ONEQGIS_DATABASE_FILE");
inline Json runtimeConfig;
inline std::atomic<bool> databaseSetup{false};
Connection databaseConnection(const Json &config);
void installSchema(Transaction db);
void configureDatabase();
void savePrivateConfig(const string &path, const Json &config);
bool hasPendingAdmin();
bool installPendingAdmin(Transaction db);
Json databaseWizard(const Request &request, const Json &body, Json &audit);
}
