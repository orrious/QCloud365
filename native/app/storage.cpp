#include "app.hpp"
#include "database.hpp"
#include <ctime>
#include <iomanip>

namespace qc {
namespace {
std::mutex mutex, output;
std::condition_variable cv;
std::vector<Connection> idle;
int opened = 0;
int capacity() {
    static int value = std::stoi(env("ONEQGIS_POOL_SIZE", "12"));
    return value;
}
} // namespace
void log(const string &event, Json fields, bool warning) {
    std::lock_guard lock(output);
    auto t = std::time(nullptr);
    std::ostringstream stamp;
    stamp << std::put_time(std::gmtime(&t), "%FT%TZ");
    fields["time"] = stamp.str();
    fields["event"] = event;
    fields["service"] = "oneqgis";
    fields["level"] = warning ? "WARNING" : "INFO";
    std::cout << fields.dump(-1, ' ', true, Json::error_handler_t::replace) << std::endl;
}
Connection connect() {
    if (!databaseFile.empty()) return databaseConnection(runtimeConfig);
    Connection conn(PQconnectdb("connect_timeout=3 keepalives_idle=30 keepalives_interval=10 "
                                "keepalives_count=3 client_encoding=UTF8"),
                    PQfinish);
    if (!conn || PQstatus(conn.get()) != CONNECTION_OK)
        throw DatabaseError(nullptr);
    PQsetNoticeProcessor(conn.get(), [](void *, const char *) {}, nullptr);
    return conn;
}
Session::Session() {
    std::unique_lock lock(mutex);
    if (!cv.wait_for(lock, 3500ms, [] { return !idle.empty() || opened < capacity(); }))
        throw Busy{};
    if (!idle.empty()) {
        connection = std::move(idle.back());
        idle.pop_back();
    } else
        ++opened;
    lock.unlock();
    try {
        if (!connection || PQstatus(connection.get()) != CONNECTION_OK)
            connection = connect();
        ptr = reinterpret_cast<uintptr_t>(connection.get());
        sql(connection.get(), "BEGIN;SET LOCAL statement_timeout='10s';SET LOCAL lock_timeout='3s'");
    } catch (...) {
        lock.lock();
        --opened;
        cv.notify_one();
        throw;
    }
}
void Session::commit() {
    if (PQtransactionStatus(connection.get()) != PQTRANS_INTRANS)
        throw DatabaseError(nullptr);
    sql(connection.get(), "COMMIT");
}
Session::~Session() {
    try {
        if (PQtransactionStatus(connection.get()) != PQTRANS_IDLE)
            sql(connection.get(), "ROLLBACK");
        sql(connection.get(), "DISCARD ALL");
    } catch (...) {
        connection.reset();
    }
    std::lock_guard lock(mutex);
    if (connection)
        idle.emplace_back(std::move(connection));
    else
        --opened;
    cv.notify_one();
}
void scan(Transaction db) {
    db("SELECT pg_advisory_xact_lock(365,3)");
    register_layers(reinterpret_cast<uintptr_t>(db.conn), schemas);
    for (auto &schema : projectSchemas) {
        auto table = db.quote(schema) + ".qgis_projects";
        auto row = db(R"(SELECT t.oid FROM pg_class t WHERE t.oid=to_regclass($1) AND t.relkind='r'
          AND has_table_privilege(t.oid,'TRIGGER') AND NOT EXISTS (SELECT FROM pg_trigger
          WHERE tgrelid=t.oid AND tgname='oneqgis_project_history'))",
                      {table});
        if (!row.size())
            continue;
        db("CREATE OR REPLACE TRIGGER oneqgis_project_signal AFTER INSERT OR UPDATE OR DELETE ON " + table +
           " FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('projects')");
        db("CREATE OR REPLACE TRIGGER oneqgis_project_history AFTER INSERT OR UPDATE OR DELETE ON " + table +
           " FOR EACH ROW EXECUTE FUNCTION oneqgis.capture_event()");
        db("INSERT INTO oneqgis.timeline(topic,kind,actor,ref,content) SELECT "
           "'project:'||md5($1)||md5(name),'project',current_user,'',content FROM " +
               table,
           {schema});
    }
}
void install() {
    require(capacity() > 0 && capacity() <= 256, "Invalid pool size");
    idle.reserve(capacity());
    Session s;
    auto db = s.db();
    installSchema(db);
    s.commit();
}

void installSchema(Transaction db) {
    db("SELECT pg_advisory_xact_lock(365)");
    if (db("SELECT to_regclass('oneqgis.project') IS NULL").at() == "t") {
        sql(db.conn, file("schema.sql"));
    }
    for (string path : {"layers/setup.sql", "layers/schema.sql", "layers/design.sql", "layers/timeline.sql",
                        "integrations/schema.sql"})
        sql(db.conn, file(path));
    pluginsInstall(db);
    sql(db.conn, file("layers/events.sql"));
    if (includes(projectSchemas,"oneqgis_projects")) {
        db("CREATE SCHEMA IF NOT EXISTS oneqgis_projects");
        db("CREATE TABLE IF NOT EXISTS oneqgis_projects.qgis_projects "
           "(name text PRIMARY KEY, metadata jsonb, content bytea NOT NULL)");
    }
    scan(db);
}
} // namespace qc
