#include "database.hpp"
#include <fcntl.h>
#include <openssl/crypto.h>
#include <openssl/rand.h>
#include <unistd.h>

namespace qc {
namespace {
std::mutex setupLock;
string secret;
std::chrono::steady_clock::time_point deadline;

string field(const Json &body, const char *key, size_t limit) {
    auto value = body.value(key, "");
    require(!value.empty() && value.size() <= limit && value.find('\0') == string::npos,
            "Complete all required PostGIS fields.");
    return value;
}

Json connectionFields(const Json &body) {
    string hostName = field(body, "host", 253), port = field(body, "port", 5);
    require(std::regex_match(hostName, std::regex("[a-zA-Z0-9.:-]+")) &&
            std::regex_match(port, std::regex("[0-9]+")) && std::stoi(port) > 0 && std::stoi(port) <= 65535,
            "Enter one host name or IP address and a port from 1 to 65535.");
    return {{"host", hostName}, {"port", port}, {"database", field(body, "database", 63)},
            {"user", field(body, "user", 63)}, {"password", field(body, "password", 512)}};
}

void verifyRole(Transaction db) {
    require(db("SELECT rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole "
               "OR rolreplication) FROM pg_catalog.pg_roles WHERE rolname=current_user").at() == "t",
            "Use a dedicated runtime login without administrative or BYPASSRLS privileges.");
}

// This connection is never pooled. Individual creation steps require explicit
// consent because PostgreSQL cannot include CREATE DATABASE in a transaction.
void provision(const Json &body, const Json &runtime) {
    Json setup = runtime;
    setup["user"] = field(body, "setupUser", 63);
    setup["password"] = field(body, "setupPassword", 512);
    auto name = str(runtime, "database"), role = str(runtime, "user");
    require(setup["user"] != role, "Use separate setup and runtime accounts.");
    bool createDb = body.at("createDatabase"), createRole = body.at("createRole");
    if (createDb) {
        setup["database"] = field(body, "maintenance", 63);
        auto maintenance = databaseConnection(setup);
        sql(maintenance.get(), "BEGIN");
        Transaction db(reinterpret_cast<uintptr_t>(maintenance.get()));
        require(!db("SELECT 1 FROM pg_catalog.pg_database WHERE datname=$1", {name}).size(),
                "Database already exists. Choose the existing database option.");
        auto quoted = db.quote(name);
        sql(maintenance.get(), "COMMIT");
        sql(maintenance.get(), "CREATE DATABASE " + quoted);
        log("database.created", {{"database", name}});
        setup["database"] = name;
    }
    auto admin = databaseConnection(setup);
    sql(admin.get(), "BEGIN; SET LOCAL lock_timeout='3s'; SET LOCAL search_path=pg_catalog");
    Transaction db(reinterpret_cast<uintptr_t>(admin.get()));
    if (createRole) {
        require(str(runtime, "password").size() >= 12, "Use at least 12 characters for the new login.");
        require(!db("SELECT 1 FROM pg_roles WHERE rolname=$1", {role}).size(),
                "Login already exists. Use its current credentials.");
        // Do not put the cleartext password into SQL or database statement logs.
        std::unique_ptr<char, decltype(&PQfreemem)> digest(
            PQencryptPasswordConn(admin.get(), str(runtime, "password").c_str(), role.c_str(), "scram-sha-256"),
            PQfreemem);
        require(bool(digest), "Unable to prepare the new login.");
        std::unique_ptr<char, decltype(&PQfreemem)> literal(
            PQescapeLiteral(admin.get(), digest.get(), std::strlen(digest.get())), PQfreemem);
        require(bool(literal), "Unable to prepare the new login.");
        db("CREATE ROLE " + db.quote(role) + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
           "NOREPLICATION NOBYPASSRLS PASSWORD " + literal.get());
    } else {
        auto check = databaseConnection(runtime);
        sql(check.get(), "BEGIN");
        verifyRole(Transaction(reinterpret_cast<uintptr_t>(check.get())));
    }
    db("CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public");
    db("GRANT CONNECT, CREATE ON DATABASE " + db.quote(name) + " TO " + db.quote(role));
    if (body.value("events", false) &&
        !db("SELECT 1 FROM pg_event_trigger WHERE evtname='oneqgis_schema_change'").size()) {
        require(db("SELECT to_regprocedure('public.oneqgis_schema_change()') IS NULL").at() == "t",
                "The schema event function already exists. Check the installation with your DBA.");
        sql(admin.get(), file(fs::exists("ddl.sql") ? "ddl.sql" : "ci/ddl.sql"));
    }
    sql(admin.get(), "COMMIT");
    log("database.provisioned", {{"database", name}, {"role", role}, {"created_role", createRole},
                                 {"schema_notifications", body.value("events", false)}});
}

void save(const Json &config) {
    auto data = config.dump();
    string tmp = databaseFile + ".tmp.XXXXXX";
    int fd = mkstemp(tmp.data());
    if (fd == -1) throw std::runtime_error("Configuration volume unavailable");
    bool ok = write(fd, data.data(), data.size()) == ssize_t(data.size()) && fsync(fd) == 0;
    ok = close(fd) == 0 && ok;
    // Publish only a complete file. A competing setup cannot overwrite it.
    ok = ok && link(tmp.c_str(), databaseFile.c_str()) == 0;
    unlink(tmp.c_str());
    if (!ok) throw std::runtime_error("Configuration save failed");
}
}

Connection databaseConnection(const Json &config) {
    const char *keys[] = {"host","port","dbname","user","password","sslmode","connect_timeout",
                          "client_encoding","keepalives_idle","keepalives_interval","keepalives_count",nullptr};
    auto value = [&](const char *key) { return config.at(key).get_ref<const string &>().c_str(); };
    const char *values[] = {value("host"),value("port"),value("database"),value("user"),value("password"),
                            "verify-full","4","UTF8","30","10","3",nullptr};
    // Never expand a database name as a libpq URI or connection string.
    Connection c(PQconnectdbParams(keys, values, 0), PQfinish);
    require(c && PQstatus(c.get()) == CONNECTION_OK && PQsslInUse(c.get()),
            "Connection failed. Check the host, port, database, credentials and trusted TLS certificate.");
    PQsetNoticeProcessor(c.get(), [](void *, const char *) {}, nullptr);
    return c;
}

void configureDatabase() {
    if (databaseFile.empty()) return;
    if (fs::exists(databaseFile)) {
        runtimeConfig = connectionFields(Json::parse(file(databaseFile)));
        return;
    }
    require(access(fs::path(databaseFile).parent_path().c_str(), W_OK) == 0,
            "Configuration directory is not writable");
    string bytes(16, '\0');
    require(RAND_bytes(reinterpret_cast<unsigned char *>(bytes.data()), bytes.size()) == 1,
            "Secure random generator unavailable");
    secret = hex(bytes);
    deadline = std::chrono::steady_clock::now() + 15min;
    databaseSetup = true;
    log("database.setup_required", {{"url", origin + "/"}, {"setup_password", secret},
        {"expires_in_seconds", 900}, {"message", "Choose the PostGIS connection in the setup wizard."}}, true);
}

void finishDatabaseSetup(const Json &body) {
    std::lock_guard lock(setupLock);
    auto initial = str(body, "initial");
    permit(databaseSetup && !secret.empty() && std::chrono::steady_clock::now() < deadline &&
           initial.size() == secret.size() && CRYPTO_memcmp(initial.data(), secret.data(), secret.size()) == 0);
    auto config = connectionFields(body);
    bool provisionDb = body.at("provision");
    if (provisionDb) provision(body, config);
    else require(!body.value("createDatabase",false) && !body.value("createRole",false) &&
                 !body.value("events",false), "Select setup credentials before provisioning.");
    auto candidate = databaseConnection(config);
    sql(candidate.get(), "BEGIN; SET LOCAL statement_timeout='10s'; SET LOCAL lock_timeout='3s'");
    Transaction db(reinterpret_cast<uintptr_t>(candidate.get()));
    verifyRole(db);
    require(db("SELECT 1 FROM pg_extension WHERE extname='postgis'").size(),
            "Enable PostGIS or use setup credentials to install it.");
    require(db("SELECT has_database_privilege(current_database(),'CREATE')").at()=="t",
            "The runtime login needs CREATE on this database for oneQGIS schemas.");
    installSchema(db);
    sql(candidate.get(),"COMMIT");
    save(config);
    secret.clear();
    runtimeConfig = std::move(config);
    startAdmin();
    startEvents();
    databaseSetup = false;
    log("database.configured", {{"database",runtimeConfig.at("database")},{"role",runtimeConfig.at("user")}});
}
}
