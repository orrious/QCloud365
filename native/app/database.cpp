#include "provision.hpp"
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
    require(!body.contains("password"), "Choose a runtime authentication method.");
    auto auth = body.value("auth","mounted");
    require(auth=="mounted" || auth=="managed" || auth=="restart" || auth=="existing" || auth=="create",
            "Invalid runtime authentication method.");
    string hostName = field(body, "host", 253), port = field(body, "port", 5);
    require(std::regex_match(hostName, std::regex("[a-zA-Z0-9.:-]+")) &&
            std::regex_match(port, std::regex("[0-9]+")) && std::stoi(port) > 0 && std::stoi(port) <= 65535,
            "Enter one host name or IP address and a port from 1 to 65535.");
    Json config = {{"host", hostName}, {"port", port}, {"database", field(body, "database", 63)},
                   {"user", field(body, "user", 63)}};
    if (auth!="mounted") config["auth"]=auth;
    return config;
}

const string runtimeRoleCheck =
    "SELECT rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication "
    "OR pg_catalog.pg_has_role(oid,'pg_write_server_files','MEMBER') "
    "OR pg_catalog.pg_has_role(oid,'pg_read_server_files','MEMBER') "
    "OR pg_catalog.pg_has_role(oid,'pg_execute_server_program','MEMBER')) "
    "FROM pg_catalog.pg_roles WHERE rolname=";

void verifyRole(Transaction db) {
    require(db(runtimeRoleCheck+"current_user").at() == "t",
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

Connection openDatabase(const Json &config, const string &setupPassword, bool maintenance = false,
                        const string &target = "") {
    const bool runtime = setupPassword.empty();
    const auto mode = config.value("auth","mounted");
    const bool cert = runtime && (mode=="managed" || mode=="restart" || mode=="mounted");
    string crt=clientCert, key=clientKey, password=setupPassword;
    if (cert && mode=="mounted") requireClientFiles();
    if (cert && (mode=="managed" || mode=="restart")) {
        crt=credentialBase(config)+"/client.crt";
        key=credentialBase(config)+"/client.key";
    }
    if (runtime && !cert) {
        password = config.contains("runtimePassword") ? str(config,"runtimePassword")
                                                     : file(credentialBase(config)+".secret");
        require(!password.empty() && password.find('\0')==string::npos, "Missing runtime password.");
    }
    const char *keys[] = {"host","port","dbname","user","password","sslmode","connect_timeout",
                          "client_encoding","keepalives_idle","keepalives_interval","keepalives_count",
                          "sslcertmode","sslcert","sslkey","require_auth","gssencmode",nullptr};
    auto value = [&](const char *key) { return config.at(key).get_ref<const string &>().c_str(); };
    const char *values[] = {value("host"),value("port"),target.empty()?value("database"):target.c_str(),value("user"),
                            cert ? nullptr : password.c_str(), "verify-full","4","UTF8","30","10","3",
                            cert ? "require" : "disable", cert ? crt.c_str() : nullptr,
                            cert ? key.c_str() : nullptr, cert ? "none" : "scram-sha-256",
                            "disable",nullptr};
    // Certificate authentication completes without a password challenge.
    // require_auth=none rejects password requests even if libpq found a .pgpass.
    Connection c(PQconnectdbParams(keys, values, 0), PQfinish);
    if (!c || PQstatus(c.get()) != CONNECTION_OK || !PQsslInUse(c.get()))
        throw std::invalid_argument(!runtime ? setupFailure(c.get(), maintenance) :
            cert ? "PostGIS mutual TLS failed. Verify the certificate and the active PostgreSQL cert rule." :
                   "Runtime login failed. Check the runtime password, CONNECT privilege and PostgreSQL SCRAM rule.");
    PQsetNoticeProcessor(c.get(), [](void *, const char *) {}, nullptr);
    if (cert) {
        // A TLS server can request a certificate but still use a trust rule.
        // Require PostgreSQL to have authenticated the actual session via cert.
        Rows identity(PQexec(c.get(), "SELECT system_user LIKE 'cert:%'"));
        require(identity.at() == "t", "PostgreSQL must use cert authentication for the runtime role.");
    }
    return c;
}

// Both steps re-read the PostgreSQL catalogs. Never infer absence from a failed login.
Json prepare(const Json &body, const Json &runtime, bool apply, Json &audit) {
    Json setup = runtime;
    setup["user"] = field(body, "setupUser", 63);
    auto setupPassword = field(body, "setupPassword", 512);
    const auto auth = runtime.value("auth","mounted");
    const bool createPassword = auth=="create", managed = auth=="managed";
    auto name = str(runtime, "database"), role = str(runtime, "user");
    require(setup["user"] != role, "Use separate setup and runtime accounts.");
    setup["database"] = body.contains("maintenance") ? field(body, "maintenance", 63) : "postgres";
    audit["setup_step"] = "checking databases and roles with the setup login";
    auto maintenance = openDatabase(setup, setupPassword, true);
    sql(maintenance.get(), "BEGIN READ ONLY");
    Transaction catalog(reinterpret_cast<uintptr_t>(maintenance.get()));
    bool exists = catalog("SELECT 1 FROM pg_catalog.pg_database WHERE datname=$1", {name}).size();
    auto roles = catalog(runtimeRoleCheck+"$1", {role});
    auto rights = catalog("SELECT rolsuper, rolsuper OR rolcreatedb, rolsuper OR rolcreaterole "
                          "FROM pg_catalog.pg_roles WHERE rolname=current_user");
    auto quoted = catalog.quote(name);
    sql(maintenance.get(), "COMMIT");

    setup["database"] = name;
    bool postgis = false, events = false;
    Strings issues;
    if (exists) {
        audit["setup_step"] = "checking PostGIS and notifications with the setup login";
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
    if (auth=="mounted") inspectClientFiles(issues);
    if (auth=="existing" && !roles.size())
        issues.push_back("Runtime login not found. Choose Create a new login or correct its name.");
    if (createPassword && roles.size() && !fs::exists(credentialBase(runtime)+".secret"))
        issues.push_back("Login already exists. Enter its password under Use an existing login or choose a different name.");
    if (managed && rights.at()!="t")
        issues.push_back("Generating certificates requires a PostgreSQL superuser for provisioning only.");
    if (auth=="existing" && exists && issues.empty() && !apply) {
        audit["setup_step"] = "verifying the runtime login";
        auto check = databaseConnection(runtime);
        sql(check.get(),"BEGIN READ ONLY");
        verifyRole(Transaction(reinterpret_cast<uintptr_t>(check.get())));
    }
    Json plan = {{"databaseExists", exists}, {"roleExists", roles.size() != 0},
                 {"postgisInstalled", postgis}, {"notificationsInstalled", events}};
    if (auth!="mounted") plan["auth"]=auth;
    if (apply) require(body.contains("plan") && body.at("plan") == plan,
                       "Database or login status changed. Check the database again before initializing.");
    if (managed && issues.empty()) {
        audit["setup_step"] = apply ? "provisioning client certificate authentication with the setup login"
                                    : "checking the PostgreSQL client CA and authentication rules";
        auto step = managedCertificate(maintenance.get(),runtime,roles.size()!=0,apply,issues);
        if (step.contains("command")) return step;
        if (apply && issues.empty()) {
            // Check setup SCRAM on a fresh connection after the administrator's HBA edit.
            auto probe = setup;
            probe["database"]=body.value("maintenance","postgres");
            maintenance=openDatabase(probe,setupPassword,true);
        }
    }
    if (!apply) return {{"plan", plan}, {"issues", issues}};
    if (!issues.empty()) throw std::invalid_argument(issues.front());

    // CREATE DATABASE must be outside the target transaction.
    if (!exists) {
        audit["setup_step"] = "creating the database with the setup login";
        sql(maintenance.get(), "CREATE DATABASE " + quoted);
        log("database.created", {{"database", name}});
    }
    audit["setup_step"] = "preparing the runtime role with the setup login";
    auto admin = openDatabase(setup, setupPassword);
    sql(admin.get(), "BEGIN; SET LOCAL lock_timeout='3s'; SET LOCAL search_path=pg_catalog");
    Transaction db(reinterpret_cast<uintptr_t>(admin.get()));
    if (!roles.size()) {
        string credential="NULL";
        if (createPassword) {
            auto path=credentialBase(runtime)+".secret";
            if (!fs::exists(path)) savePrivateBytes(path,randomSecret());
            auto secret=file(path);
            require(std::regex_match(secret,std::regex("[a-f0-9]{64}")), "Invalid generated credential.");
            // Send a SCRAM verifier to CREATE ROLE, never the plaintext password.
            std::unique_ptr<char,decltype(&PQfreemem)> verifier(
                PQencryptPasswordConn(admin.get(),secret.c_str(),role.c_str(),"scram-sha-256"),PQfreemem);
            require(verifier && string(verifier.get()).starts_with("SCRAM-SHA-256$"), "Cannot generate SCRAM verifier.");
            std::unique_ptr<char,decltype(&PQfreemem)> escaped(
                PQescapeLiteral(admin.get(),verifier.get(),string(verifier.get()).size()),PQfreemem);
            require(bool(escaped),"Cannot quote the SCRAM verifier.");
            credential=escaped.get();
        }
        db("CREATE ROLE " + db.quote(role) + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
           "NOREPLICATION NOBYPASSRLS PASSWORD "+credential);
        if (managed) db("COMMENT ON ROLE "+db.quote(role)+" IS 'oneQGIS "+hash(file(credentialBase(runtime)+"/ca.crt"))+"'");
    } else {
        audit["setup_step"] = "verifying the runtime login";
        auto check = databaseConnection(runtime);
        sql(check.get(), "BEGIN");
        verifyRole(Transaction(reinterpret_cast<uintptr_t>(check.get())));
    }
    audit["setup_step"] = "installing PostGIS with the setup login";
    db("CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public");
    audit["setup_step"] = "granting CONNECT and CREATE with the setup login";
    db("GRANT CONNECT, CREATE ON DATABASE " + db.quote(name) + " TO " + db.quote(role));
    audit["setup_step"] = "installing schema notifications with the setup login";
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
    savePrivateBytes(path,config.dump());
}

void savePrivateBytes(const string &path, const string &data) {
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

Connection sourceConnection(const string &database) {
#ifdef ONEQGIS_REPLAY
    if (runtimeConfig.is_null()) {
        const char *keys[]={"dbname","connect_timeout",nullptr};
        const char *values[]={database.c_str(),"4",nullptr};
        Connection peer(PQconnectdbParams(keys,values,0),PQfinish);
        if (!peer || PQstatus(peer.get())!=CONNECTION_OK) throw DatabaseError(nullptr);
        return peer;
    }
#endif
    // The credential path is bound to the original setup configuration.
    // Only the literal libpq dbname changes, never host, user or TLS policy.
    try {
        return openDatabase(runtimeConfig,"",false,database);
    } catch(const std::invalid_argument &) {
        throw std::invalid_argument("Cannot connect to this database with the oneQGIS runtime login. "
            "Check CONNECT, the pg_hba.conf rule for this database, and the existing TLS and authentication settings.");
    }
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

Json databaseWizard(const Request &request, const Json &body, Json &audit) {
    std::lock_guard lock(setupLock);
    permit(databaseSetup && hasPendingAdmin() && setupSignedIn(request));
    auto config = connectionFields(body);
    if (config.value("auth","mounted")=="existing")
        config["runtimePassword"]=field(body,"runtimePassword",512);
    else require(!body.contains("runtimePassword"), "Unexpected runtime password.");
    auto action = body.value("action", "");
    if (config.value("auth","mounted")=="restart") {
        auto openSetup = [&] {
            Json setup=config;
            setup["user"]=field(body,"setupUser",63);
            require(setup["user"]!=config["user"],"Use separate setup and runtime accounts.");
            setup["database"]=field(body,"maintenance",63);
            return openDatabase(setup,field(body,"setupPassword",512),true);
        };
        auto result=restartWizard(body,config,openSetup,audit);
        if (!result.empty()) return result;
        // Only a verified restart and two fresh certificate logins reach installation.
        Json confirmed=body;
        auto checked=prepare(body,config,false,audit);
        require(checked["plan"]["roleExists"] && checked["plan"]["databaseExists"],
                "The staged role or database disappeared.");
        confirmed["plan"]=checked["plan"];
        prepare(confirmed,config,true,audit);
    } else {
        require(action == "check" || action == "initialize", "Check the database before initializing.");
        auto result = prepare(body, config, action == "initialize", audit);
        if (action == "check" || result.contains("command")) return result;
    }
    audit["setup_step"] = "verifying the runtime login";
    auto candidate = databaseConnection(config);
    sql(candidate.get(), "BEGIN; SET LOCAL statement_timeout='10s'; SET LOCAL lock_timeout='3s'");
    Transaction db(reinterpret_cast<uintptr_t>(candidate.get()));
    verifyRole(db);
    require(db("SELECT 1 FROM pg_extension WHERE extname='postgis'").size(),
            "PostGIS is unavailable after database preparation.");
    require(db("SELECT has_database_privilege(current_database(),'CREATE')").at()=="t",
            "The runtime login needs CREATE on this database for oneQGIS schemas.");
    audit["setup_step"] = "installing oneQGIS schemas with the runtime login";
    installSchema(db);
    bool createdAdmin = installPendingAdmin(db);
    sql(candidate.get(),"COMMIT");
    if (config.contains("runtimePassword")) {
        auto path=credentialBase(config)+".secret";
        if (!fs::exists(path)) savePrivateBytes(path,str(config,"runtimePassword"));
        require(file(path)==str(config,"runtimePassword"),"Stored credential changed during setup.");
        config.erase("runtimePassword");
    }
    savePrivateConfig(databaseFile, config);
    runtimeConfig = std::move(config);
    startAdmin();
    startEvents();
    databaseSetup = false;
    log("database.configured", {{"database",runtimeConfig.at("database")},{"role",runtimeConfig.at("user")},{"auth",runtimeConfig.value("auth","mounted")}});
    return {{"adminSetup", false}, {"existingAdmin", !createdAdmin}};
}
}
