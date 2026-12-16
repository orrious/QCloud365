#include "app.hpp"
#include "database.hpp"
#include <ctime>
#include <iomanip>

namespace qc {
namespace {
std::mutex mutex, output;
std::condition_variable cv;
std::vector<Connection> idle;
// A request borrows at most one transaction per source and never shares its
// role settings or snapshots with another request.
thread_local std::map<PGconn*,Session*> sessions;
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
#ifdef ONEQGIS_REPLAY
    if (runtimeConfig.is_null()) {
        Connection peer(PQconnectdb("connect_timeout=3 client_encoding=UTF8"), PQfinish);
        if (!peer || PQstatus(peer.get()) != CONNECTION_OK) throw DatabaseError(nullptr);
        PQsetNoticeProcessor(peer.get(), [](void *, const char *) {}, nullptr);
        return peer;
    }
#endif
    return databaseConnection(runtimeConfig);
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
        sessions.emplace(connection.get(),this);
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
    for(auto &[name,c]:sources) {
        if(PQtransactionStatus(c.get())!=PQTRANS_INTRANS) throw DatabaseError(nullptr);
        sql(c.get(),"COMMIT");
    }
    sql(connection.get(), "COMMIT");
}
Session::~Session() {
    sessions.erase(connection.get());
    sources.clear();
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
Transaction sourceDatabase(Transaction db,const string &database) {
    if(database.empty() || database==PQdb(db.conn)) return db;
    auto &sources=sessions.at(db.conn)->sources;
    if(!sources.contains(database)) {
        permit(db(R"(SELECT 1 FROM pg_catalog.pg_database WHERE datname::text=$1
            AND NOT datistemplate AND datallowconn AND has_database_privilege(oid,'CONNECT'))",{database}).size());
        Connection c=sourceConnection(database);
        sql(c.get(),"BEGIN;SET LOCAL statement_timeout='10s';SET LOCAL lock_timeout='3s';"
                    "SET LOCAL search_path=pg_catalog,public");
        Transaction source(reinterpret_cast<uintptr_t>(c.get()));
        require(source("SELECT current_database()=$1 AND current_user=$2",
                       {database,PQuser(db.conn)}).at()=="t","Unexpected database or service login.");
        require(source("SELECT 1 FROM pg_extension WHERE extname='postgis' AND extnamespace='public'::regnamespace").size(),
                "This database requires PostGIS in the public schema.");
        sources.emplace(database,std::move(c));
    }
    return Transaction(reinterpret_cast<uintptr_t>(sources.at(database).get()));
}
Transaction layerDatabase(Transaction db,const Json &spec) {
    return sourceDatabase(db,spec.value("database",""));
}
Strings scan(Transaction db) {
    db("SELECT pg_advisory_xact_lock(365,3)");
    auto skipped=register_layers(reinterpret_cast<uintptr_t>(db.conn), schemas);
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
    return skipped;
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
    // Linked tables have no relation OID in this database.
    db("ALTER TABLE oneqgis.layer ALTER COLUMN relation DROP NOT NULL");
    db("CREATE TABLE IF NOT EXISTS oneqgis.layer_access ("
       "device bigint REFERENCES oneqgis.device ON DELETE CASCADE,"
       "layer uuid REFERENCES oneqgis.layer,PRIMARY KEY(device,layer))");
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
