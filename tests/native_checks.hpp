// Compiled only into the disposable Ubuntu replay binary.
namespace qc {
int unit() {
    try {
        Json args;
        std::cin >> args;
        auto op = str(args, "op");
        Json result;
        if (op == "route") {
            auto r = route(args.at("method"), args.at("path"), {"plugin.zip"});
            result = {{"label", r.label}, {"endpoint", r.endpoint}, {"ref", r.ref}, {"guarded", r.guarded}};
            if (args.contains("size")) {
                auto &a = args.at("size");
                result = r.body_size(a.at(0), a.at(1), a.at(2), a.at(3), a.at(4));
            }
            if (args.contains("headers")) {
                auto &a = args.at("headers");
                result = r.headers(a.at(0), a.at(1), a.at(2));
            }
        } else if (op == "validate")
            validateDemo(args.at("body"), args.at("clients"));
        else if (op == "merge")
            result = mergeTest(args.at("values"));
        else if (op == "plugins")
            result = pluginEntries(str(args, "root"));
        else if (op == "archive") {
            std::cout << archive(args.at("name"));
            return 0;
        } else
            throw std::invalid_argument("Invalid test");
        std::cout << result.dump();
        return 0;
    } catch (const std::invalid_argument &e) {
        std::cerr << e.what();
        return 1;
    } catch (...) {
        std::cerr << "Invalid input";
        return 1;
    }
}
int databaseTest() {
    require(env("PGDATABASE").ends_with("_test") && env("ONEQGIS_POOL_SIZE") == "1",
            "Needs single-slot test database");
    int pid;
    {
        Session s;
        auto db = s.db();
        pid = PQbackendPID(db.conn);
        require(db("SHOW lock_timeout").at() == "3s" && db("SHOW statement_timeout").at() == "10s",
                "Request timeout mismatch");
        db("SELECT pg_advisory_lock(365,9877)");
        db("CREATE TEMP TABLE previous_device(id int)");
        db("SET application_name='previous-device'");
        s.commit();
    }
    {
        Session s;
        auto db = s.db();
        require(
            PQbackendPID(db.conn) == pid &&
                db(R"(SELECT to_regclass('previous_device') IS NULL AND current_setting('application_name')<>'previous-device'
            AND NOT EXISTS(SELECT FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'))")
                        .at() == "t",
            "Session state leaked");
        db("UPDATE oneqgis.points SET status='Reviewed' WHERE uid='1'");
        Json data = Json::parse(
            R"({"client":"ExampleAdapter","points":{"1":{"rev":1,"v":["Field","Open",1,1]},"2":{"rev":1,"v":["Alex","Open",2,1]}}})");
        auto result = demo(db, {1, "ExampleAdapter", true}, data, false, {"ExampleAdapter"});
        require(result.at("points").at("1").at("v") == Json::array({"Field", "Reviewed", 1, 1}) &&
                    result.at("conflicts").empty(),
                "Adapter merge failed");
        require(db("SELECT actor FROM oneqgis.history WHERE uid='1' AND rev=3").at() == "ExampleAdapter",
                "Attribution failed");
        try {
            Session other;
            throw std::invalid_argument("Exceeded pool size");
        } catch (const Busy &) {
        }
    }
    {
        Session s;
        auto db = s.db();
        require(PQbackendPID(db.conn) == pid && db("SELECT count(*) FROM oneqgis.history").at() == "2",
                "Rollback failed");
        try {
            authenticate(s.ptr, {});
            throw std::invalid_argument("Missing auth");
        } catch (const Unauthorized &) {
        }
    }
    {
        Session s;
        require(PQbackendPID(s.db().conn) == pid, "Lease not reused");
        s.commit();
    }
    std::cout << "PASS: native pool admission, session reset, external edits, attribution and rollback\n";
    return 0;
}
} // namespace qc
