#include "database.hpp"
#include <cerrno>
#include <fcntl.h>
#include <openssl/pem.h>
#include <sys/stat.h>
#include <unistd.h>

namespace qc {
namespace {
std::mutex setupLock;

string field(const Json &body, const char *key, size_t limit) {
    auto value = body.value(key, "");
    require(!value.empty() && value.size() <= limit && value.find('\0') == string::npos,
            "Complete all required PostGIS fields.");
    return value;
}

Json connectionFields(const Json &body) {
    require(!body.contains("password"), "Runtime passwords are unsupported. Mount the PostgreSQL client certificate and key.");
    string hostName = field(body, "host", 253), port = field(body, "port", 5);
    require(std::regex_match(hostName, std::regex("[a-zA-Z0-9.:-]+")) &&
            std::regex_match(port, std::regex("[0-9]+")) && std::stoi(port) > 0 && std::stoi(port) <= 65535,
            "Enter one host name or IP address and a port from 1 to 65535.");
    return {{"host", hostName}, {"port", port}, {"database", field(body, "database", 63)},
            {"user", field(body, "user", 63)}};
}

void verifyRole(Transaction db) {
    require(db("SELECT rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole "
               "OR rolreplication) FROM pg_catalog.pg_roles WHERE rolname=current_user").at() == "t",
            "Use a dedicated runtime login without administrative or BYPASSRLS privileges.");
}

const string clientCert = env("PGSSLCERT", "/run/oneqgis/postgis/client.crt");
const string clientKey = env("PGSSLKEY", "/run/oneqgis/postgis/client.key");

void requireClientFiles() {
    require(access(clientCert.c_str(), R_OK) == 0, "Cannot read the PostGIS client certificate (client.crt).");
    require(access(clientKey.c_str(), R_OK) == 0, "Cannot read the PostGIS private key (client.key).");
}

// Check the actual mount as the service user, without sending key material to the browser.
void inspectClientFiles(Strings &issues) {
    auto readable = [&](const string &path, bool key) {
        struct stat info{};
        const bool found = stat(path.c_str(), &info) == 0;
        if (!found && errno == ENOENT) {
            issues.push_back("Missing " + path + ". Check ONEQGIS_POSTGIS_CERT_DIR on the Docker host.");
            return false;
        }
        if (!found || !S_ISREG(info.st_mode) || access(path.c_str(), R_OK) != 0) {
            issues.push_back("Cannot read " + path + ". Grant UID " + to_string(geteuid()) +
                             " read access to the file and traversal access to its directory.");
            return false;
        }
        if (key && (info.st_mode & (info.st_uid == 0 ? 0037 : 0077))) {
            issues.push_back("Restrict " + path + " to mode 0600 for the service user or 0640 for root and the service group.");
            return false;
        }
        return true;
    };
    bool certOk = readable(clientCert, false), keyOk = readable(clientKey, true);
    if (!certOk || !keyOk) return;

    std::unique_ptr<BIO, decltype(&BIO_free)> certFile(BIO_new_file(clientCert.c_str(), "r"), BIO_free);
    std::unique_ptr<BIO, decltype(&BIO_free)> keyFile(BIO_new_file(clientKey.c_str(), "r"), BIO_free);
    auto noPassword = [](char *, int, int, void *) { return 0; };
    std::unique_ptr<X509, decltype(&X509_free)> cert(
        certFile ? PEM_read_bio_X509(certFile.get(), nullptr, noPassword, nullptr) : nullptr, X509_free);
    std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)> key(
        keyFile ? PEM_read_bio_PrivateKey(keyFile.get(), nullptr, noPassword, nullptr) : nullptr, EVP_PKEY_free);
    if (!cert) issues.push_back("Provide a PEM client certificate in " + clientCert + ".");
    else if (X509_cmp_current_time(X509_get0_notBefore(cert.get())) >= 0 ||
             X509_cmp_current_time(X509_get0_notAfter(cert.get())) <= 0)
        issues.push_back("The PostGIS client certificate is expired or not yet valid.");
    if (!key) issues.push_back("Provide an unencrypted PEM private key in " + clientKey + ".");
    if (cert && key && X509_check_private_key(cert.get(), key.get()) != 1)
        issues.push_back("The PostGIS client certificate and private key do not match.");
}

// libpq connection errors have no structured SQLSTATE. Return only fixed guidance,
// never the server's text (which may contain credentials or private host details).
const char *setupFailure(PGconn *connection, bool maintenance) {
    string message = connection ? PQerrorMessage(connection) : "";
    auto has = [&](const char *part) { return message.find(part) != string::npos; };
    if (has("could not translate host name"))
        return "The app cannot resolve the host name. Enter a name reachable from the app container.";
    if (has("Connection refused") || has("timeout expired") || has("Network is unreachable") || has("No route to host"))
        return "Cannot reach PostgreSQL. Check Host name or IP address, Port and network access from the app container.";
    if (has("does not match host name"))
        return "The server certificate does not match the host. Enter the DNS name on the PostgreSQL certificate.";
    if (has("certificate verify failed") || has("root certificate") || has("root certificates"))
        return "Cannot verify the PostgreSQL server certificate. Check the server chain and PGSSLROOTCERT in the app container.";
    if (has("does not support SSL"))
        return "PostgreSQL must accept TLS connections. Check the port and enable SSL on the server.";
    if (has("password authentication failed"))
        return "PostgreSQL rejected the setup credentials. Check Setup login and Setup password.";
    if (has("pg_hba.conf"))
        return "PostgreSQL access rules rejected the setup connection. Check pg_hba.conf for the setup login, database and app network.";
    if (has("authentication method") || has("authentication requirement"))
        return "The setup login requires SCRAM-SHA-256. Check its authentication rule in pg_hba.conf.";
    if (maintenance && (has("does not exist") || has("permission denied for database")))
        return "Maintenance database is unavailable. Enter an existing database the setup login can connect to.";
    return maintenance ? "Cannot connect to the maintenance database. Check the server address, setup login, TLS trust and access to the maintenance database."
                       : "Database found. Check that the setup login can connect to it over TLS with SCRAM authentication.";
}

Connection openDatabase(const Json &config, const string &setupPassword, bool maintenance = false) {
    const bool runtime = setupPassword.empty();
    if (runtime) requireClientFiles();
    const char *keys[] = {"host","port","dbname","user","password","sslmode","connect_timeout",
                          "client_encoding","keepalives_idle","keepalives_interval","keepalives_count",
                          "sslcertmode","sslcert","sslkey","require_auth","gssencmode",nullptr};
    auto value = [&](const char *key) { return config.at(key).get_ref<const string &>().c_str(); };
    const char *values[] = {value("host"),value("port"),value("database"),value("user"),
                            runtime ? nullptr : setupPassword.c_str(), "verify-full","4","UTF8","30","10","3",
                            runtime ? "require" : "disable", runtime ? clientCert.c_str() : nullptr,
                            runtime ? clientKey.c_str() : nullptr, runtime ? "none" : "scram-sha-256",
                            "disable",nullptr};
    // Certificate authentication completes without a password challenge.
    // require_auth=none rejects password requests even if libpq found a .pgpass.
    Connection c(PQconnectdbParams(keys, values, 0), PQfinish);
    if (!c || PQstatus(c.get()) != CONNECTION_OK || !PQsslInUse(c.get()))
        throw std::invalid_argument(runtime ? "PostGIS mutual TLS failed. Check the certificate, key, host and PostgreSQL cert mapping."
                                            : setupFailure(c.get(), maintenance));
    PQsetNoticeProcessor(c.get(), [](void *, const char *) {}, nullptr);
    if (runtime) {
        // A TLS server can request a certificate but still use a trust rule.
        // Require PostgreSQL to have authenticated the actual session via cert.
        Rows identity(PQexec(c.get(), "SELECT system_user LIKE 'cert:%'"));
        require(identity.at() == "t", "PostgreSQL must use cert authentication for the runtime role.");
    }
    return c;
}

// Both steps re-read the PostgreSQL catalogs. Never infer absence from a failed login.
Json prepare(const Json &body, const Json &runtime, bool apply) {
    Json setup = runtime;
    setup["user"] = field(body, "setupUser", 63);
    auto setupPassword = field(body, "setupPassword", 512);
    auto name = str(runtime, "database"), role = str(runtime, "user");
    require(setup["user"] != role, "Use separate setup and runtime accounts.");
    setup["database"] = body.contains("maintenance") ? field(body, "maintenance", 63) : "postgres";
    auto maintenance = openDatabase(setup, setupPassword, true);
    sql(maintenance.get(), "BEGIN READ ONLY");
    Transaction catalog(reinterpret_cast<uintptr_t>(maintenance.get()));
    bool exists = catalog("SELECT 1 FROM pg_catalog.pg_database WHERE datname=$1", {name}).size();
    auto roles = catalog("SELECT rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreatedb OR "
                         "rolcreaterole OR rolreplication) FROM pg_catalog.pg_roles WHERE rolname=$1", {role});
    auto rights = catalog("SELECT rolsuper, rolsuper OR rolcreatedb, rolsuper OR rolcreaterole "
                          "FROM pg_catalog.pg_roles WHERE rolname=current_user");
    auto quoted = catalog.quote(name);
    sql(maintenance.get(), "COMMIT");

    setup["database"] = name;
    bool postgis = false, events = false;
    Strings issues;
    if (exists) {
        auto target = openDatabase(setup, setupPassword);
        sql(target.get(), "BEGIN READ ONLY");
        Transaction db(reinterpret_cast<uintptr_t>(target.get()));
        postgis = db("SELECT 1 FROM pg_catalog.pg_extension WHERE extname='postgis'").size();
        auto trigger = db("SELECT evtenabled IN ('O','A') FROM pg_catalog.pg_event_trigger "
                          "WHERE evtname='oneqgis_schema_change'");
        events = trigger.size() && trigger.at() == "t";
        if (trigger.size() && !events)
            issues.push_back("Ask your DBA to enable the oneqgis_schema_change event trigger.");
        sql(target.get(), "COMMIT");
    }
    if (!exists && rights.at(0,1) != "t") issues.push_back("The setup login needs CREATEDB to create this database.");
    if (!roles.size() && rights.at(0,2) != "t") issues.push_back("The setup login needs CREATEROLE to create the runtime login.");
    if (roles.size() && roles.at() != "t") issues.push_back("Use a dedicated runtime role with LOGIN and no administrative or BYPASSRLS privileges.");
    if (!events && rights.at() != "t")
        issues.push_back("Ask a PostgreSQL superuser to install the required schema notifications with ci/ddl.sql.");
    inspectClientFiles(issues);
    Json plan = {{"databaseExists", exists}, {"roleExists", roles.size() != 0},
                 {"postgisInstalled", postgis}, {"notificationsInstalled", events}};
    if (!apply) return {{"plan", plan}, {"issues", issues}};
    require(issues.empty(), "Setup requirements are incomplete. Check the database again.");
    require(body.contains("plan") && body.at("plan") == plan,
            "Database or login status changed. Check the database again before initializing.");

    // CREATE DATABASE must be outside the target transaction.
    if (!exists) {
        sql(maintenance.get(), "CREATE DATABASE " + quoted);
        log("database.created", {{"database", name}});
    }
    auto admin = openDatabase(setup, setupPassword);
    sql(admin.get(), "BEGIN; SET LOCAL lock_timeout='3s'; SET LOCAL search_path=pg_catalog");
    Transaction db(reinterpret_cast<uintptr_t>(admin.get()));
    if (!roles.size()) {
        db("CREATE ROLE " + db.quote(role) + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
           "NOREPLICATION NOBYPASSRLS PASSWORD NULL");
    } else {
        auto check = databaseConnection(runtime);
        sql(check.get(), "BEGIN");
        verifyRole(Transaction(reinterpret_cast<uintptr_t>(check.get())));
    }
    db("CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public");
    db("GRANT CONNECT, CREATE ON DATABASE " + db.quote(name) + " TO " + db.quote(role));
    if (!events) {
        require(db("SELECT to_regprocedure('public.oneqgis_schema_change()') IS NULL").at() == "t",
                "The schema event function already exists. Check the installation with your DBA.");
        sql(admin.get(), file(fs::exists("ddl.sql") ? "ddl.sql" : "ci/ddl.sql"));
    }
    sql(admin.get(), "COMMIT");
    log("database.provisioned", {{"database", name}, {"role", role}, {"created_role", !roles.size()},
                                 {"schema_notifications", true}});
    return {};
}

} // namespace

void savePrivateConfig(const string &path, const Json &config) {
    auto data = config.dump();
    string tmp = path + ".tmp.XXXXXX";
    int fd = mkstemp(tmp.data());
    if (fd == -1) throw std::runtime_error("Configuration volume unavailable");
    bool ok = write(fd, data.data(), data.size()) == ssize_t(data.size()) && fsync(fd) == 0;
    ok = close(fd) == 0 && ok;
    // Publish only a complete file. A competing setup cannot overwrite it.
    ok = ok && link(tmp.c_str(), path.c_str()) == 0;
    unlink(tmp.c_str());
    if (!ok) throw std::runtime_error("Configuration save failed");
}

Connection databaseConnection(const Json &config) {
    return openDatabase(config, "");
}

void configureDatabase() {
    if (databaseFile.empty()) {
#ifdef ONEQGIS_REPLAY
        // The isolated Ubuntu harness runs as its local OS/database owner.
        if (env("PGHOST").starts_with("/") && env("PGUSER").empty()) return;
#endif
        runtimeConfig = connectionFields({{"host",env("PGHOST")}, {"port",env("PGPORT","5432")},
                                          {"database",env("PGDATABASE")}, {"user",env("PGUSER")}});
        return;
    }
    if (fs::exists(databaseFile)) {
        runtimeConfig = connectionFields(Json::parse(file(databaseFile)));
        return;
    }
    require(access(fs::path(databaseFile).parent_path().c_str(), W_OK) == 0,
            "Configuration directory is not writable");
    startDatabaseLogin();
    databaseSetup = true;
}

Json databaseWizard(const Request &request, const Json &body) {
    std::lock_guard lock(setupLock);
    permit(databaseSetup && hasPendingAdmin() && setupSignedIn(request));
    auto config = connectionFields(body);
    auto action = body.value("action", "");
    require(action == "check" || action == "initialize", "Check the database before initializing.");
    auto result = prepare(body, config, action == "initialize");
    if (action == "check") return result;
    auto candidate = databaseConnection(config);
    sql(candidate.get(), "BEGIN; SET LOCAL statement_timeout='10s'; SET LOCAL lock_timeout='3s'");
    Transaction db(reinterpret_cast<uintptr_t>(candidate.get()));
    verifyRole(db);
    require(db("SELECT 1 FROM pg_extension WHERE extname='postgis'").size(),
            "PostGIS is unavailable after database preparation.");
    require(db("SELECT has_database_privilege(current_database(),'CREATE')").at()=="t",
            "The runtime login needs CREATE on this database for oneQGIS schemas.");
    installSchema(db);
    bool createdAdmin = installPendingAdmin(db);
    sql(candidate.get(),"COMMIT");
    savePrivateConfig(databaseFile, config);
    runtimeConfig = std::move(config);
    startAdmin();
    startEvents();
    databaseSetup = false;
    log("database.configured", {{"database",runtimeConfig.at("database")},{"role",runtimeConfig.at("user")}});
    return {{"adminSetup", false}, {"existingAdmin", !createdAdmin}};
}
}
