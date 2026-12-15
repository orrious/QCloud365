#include "app.hpp"
#include <curl/curl.h>

namespace qc {
namespace {
std::mutex lock;
std::condition_variable wake;
bool queued = true;
constexpr size_t limit = 1048576;
bool contains(const Json &j, const string &s) {
    return std::find(j.begin(), j.end(), Json(s)) != j.end();
}
size_t receive(char *ptr, size_t n, size_t count, void *target) {
    auto &data = *static_cast<string *>(target);
    if (n * count > limit - data.size())
        return 0;
    data.append(ptr, n * count);
    return n * count;
}
} // namespace
Json pluginEntries(const fs::path &root) {
    Json result = Json::object();
    std::map<string, string> parents;
    Set keys;
    static const std::regex name("[a-z][a-z0-9-]{0,47}");
    if (fs::exists(root))
        for (auto &dir : fs::directory_iterator(root)) {
            auto path = dir.path() / "manifest.json";
            if (!fs::exists(path))
                continue;
            auto manifest = Json::parse(file(path.string()));
            string plugin = str(manifest, "id");
            require(plugin == dir.path().filename() && manifest.at("api") == 1 &&
                        !manifest.at("entries").empty(),
                    "Invalid plugin");
            for (auto &item : manifest.at("entries")) {
                string entry = str(item, "id"), source = str(item, "source"), owner = str(item, "owner"),
                       format = str(item, "format");
                for (auto &value : {plugin, entry, source, owner, format})
                    require(std::regex_match(value, name), "Invalid plugin identifier");
                string key = plugin + "/" + entry;
                require(keys.insert(key).second && owner != "gis" && parents.emplace(owner, source).second,
                        "Duplicate plugin");
                auto triggers = item.at("triggers");
                require(triggers.is_array() && !triggers.empty(), "Invalid triggers");
                for (auto &t : triggers)
                    require(t == "manual" || t == "source.changed" || t == "project.saved" ||
                                (t == "timeline" && source == "gis" && triggers.size() == 1),
                            "Invalid trigger");
                Json spec = {{"plugin", plugin}, {"entry", entry},   {"source", source},
                             {"owner", owner},   {"format", format}, {"triggers", triggers}};
                result[key] = spec;
            }
        }
    for (auto &[owner, _] : parents) {
        Set seen;
        for (string p = owner; p != "gis"; p = parents.at(p))
            require(seen.insert(p).second && parents.contains(p), "Invalid plugin dependency");
    }
    return result;
}
void pluginsInstall(Transaction db) {
    auto specs = pluginEntries("extensions");
    db("UPDATE oneqgis.extension SET installed=false");
    for (auto &[key, spec] : specs.items()) {
        require(db(R"(INSERT INTO oneqgis.extension AS e(key,spec,installed) VALUES($1,$2,true)
                ON CONFLICT(key) DO UPDATE SET installed=true WHERE e.spec=EXCLUDED.spec RETURNING key)",
                   {key, spec.dump()})
                    .size(),
                "Changed plugin contract");
    }
    db("UPDATE oneqgis.extension SET enabled=false WHERE NOT installed");
    db("UPDATE oneqgis.job SET status='cancelled' WHERE status='queued' AND entry IN (SELECT key FROM "
       "oneqgis.extension WHERE NOT installed)");
}
Json pluginCatalog(Transaction db) {
    return Json::parse(
        db(R"(SELECT coalesce(json_agg(e.spec||jsonb_build_object('key',e.key,'enabled',e.enabled,
        'job',j.id,'reason',j.reason,'status',j.status,'error',j.error,'result',e.latest IS NOT NULL) ORDER BY e.key),'[]')
        FROM oneqgis.extension e LEFT JOIN LATERAL(SELECT * FROM oneqgis.job WHERE entry=e.key ORDER BY id DESC LIMIT 1) j ON true
        WHERE e.installed)")
            .at());
}
Json pluginControl(Transaction db, const Json &cmd) {
    auto key = str(cmd, "key"), action = str(cmd, "action");
    auto row = db("SELECT enabled,spec FROM oneqgis.extension WHERE installed AND key=$1 FOR UPDATE", {key});
    require(row.size(), "Unknown entry");
    if (action == "enable" || action == "disable") {
        db("UPDATE oneqgis.extension SET enabled=$1 WHERE key=$2",
           {action == "enable" ? "true" : "false", key});
        if (action == "disable")
            db("UPDATE oneqgis.job SET status='cancelled' WHERE entry=$1 AND status='queued'", {key});
    } else {
        require(action == "run" && row.at() == "t" &&
                    contains(Json::parse(row.at(0, 1)).at("triggers"), "manual"),
                "Unsupported action");
        db("INSERT INTO oneqgis.job(entry,reason) VALUES($1,'manual')", {key});
    }
    return pluginCatalog(db);
}
Json invoke(const Json &spec, const Json &request) {
    string body = request.dump(), response, url = "http://" + str(spec, "plugin") + ":8080/v1/run";
    require(body.size() <= limit, "Input too large");
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> curl(curl_easy_init(), curl_easy_cleanup);
    std::unique_ptr<curl_slist, decltype(&curl_slist_free_all)> headers(
        curl_slist_append(nullptr, "Content-Type: application/json"), curl_slist_free_all);
    auto c = curl.get();
    require(c && headers, "HTTP client unavailable");
    curl_easy_setopt(c, CURLOPT_URL, url.c_str());
    curl_easy_setopt(c, CURLOPT_PROXY, "");
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 10L);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, headers.get());
    curl_easy_setopt(c, CURLOPT_POSTFIELDS, body.c_str());
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, receive);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &response);
    long status = 0;
    require(curl_easy_perform(c) == CURLE_OK &&
                curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status) == CURLE_OK && status == 200,
            "Plugin unavailable");
    auto out = Json::parse(response);
    require(out.size() == 1 && out.at("data").is_structured(), "Invalid plugin response");
    return out.at("data");
}
void wakePlugins() {
    std::lock_guard guard(lock);
    queued = true;
    wake.notify_one();
}
void pluginLoop() {
    while (running) {
        try {
            auto conn = connect();
            auto c = conn.get();
            while (running) {
                Rows claimed(PQexec(c, "SELECT pg_try_advisory_lock(365,1)"));
                if (claimed.at() == "t") {
                    sql(c, "BEGIN");
                    Transaction db(reinterpret_cast<uintptr_t>(c));
                    auto job = db(R"(SELECT j.id,e.key,e.spec,j.reason,p.name FROM oneqgis.job j
                        JOIN oneqgis.extension e ON e.key=j.entry CROSS JOIN oneqgis.settings p
                        WHERE j.status='queued' AND e.installed AND e.enabled AND p.enabled ORDER BY j.id LIMIT 1)");
                    if (job.size()) {
                        auto spec = Json::parse(job.at(0, 2));
                        try {
                            Json source;
                            if (spec.at("source") == "gis") {
                                source = {
                                    {"owner", "gis"},
                                    {"format", "survey-points"},
                                    {"data", Json::parse(db(R"(SELECT coalesce(json_agg(json_build_object('id',uid,
                                    'revision',rev,'deleted',value IS NULL,'value',value) ORDER BY uid),'[]') FROM
                                    (SELECT DISTINCT ON(uid) * FROM oneqgis.history ORDER BY uid,rev DESC) h)")
                                                             .at())}};
                            } else
                                source =
                                    Json::parse(db("SELECT latest FROM oneqgis.extension WHERE installed AND "
                                                   "spec->>'owner'=$1 AND latest IS NOT NULL",
                                                   {spec.at("source")})
                                                    .at());
                            sql(c, "COMMIT");
                            auto id = std::stoll(job.at());
                            auto data = invoke(spec, {{"api", 1},
                                                      {"job", id},
                                                      {"entry", spec.at("entry")},
                                                      {"trigger", job.at(0, 3)},
                                                      {"project", job.at(0, 4)},
                                                      {"owner", spec.at("owner")},
                                                      {"format", spec.at("format")},
                                                      {"source", source}});
                            sql(c, "BEGIN");
                            if (db("SELECT key FROM oneqgis.extension WHERE enabled AND installed AND key=$1 "
                                   "FOR UPDATE",
                                   {job.at(0, 1)})
                                    .size() &&
                                db("UPDATE oneqgis.job SET status='done' WHERE id=$1 AND status='queued' "
                                   "RETURNING id",
                                   {job.at()})
                                    .size()) {
                                Json result = {{"job", id},
                                               {"owner", spec.at("owner")},
                                               {"format", spec.at("format")},
                                               {"data", data}};
                                db("UPDATE oneqgis.extension SET latest=$1 WHERE key=$2",
                                   {result.dump(), job.at(0, 1)});
                            }
                        } catch (...) {
                            if (PQtransactionStatus(c) != PQTRANS_IDLE)
                                sql(c, "ROLLBACK");
                            sql(c, "BEGIN");
                            db("UPDATE oneqgis.job SET status='failed',error='Plugin failure' WHERE id=$1 "
                               "AND status='queued'",
                               {job.at()});
                            log("plugin.failed", {{"plugin", job.at(0, 1)}}, true);
                        }
                    }
                    sql(c, "COMMIT;SELECT pg_advisory_unlock(365,1)");
                    if (job.size())
                        continue;
                }
                std::unique_lock guard(lock);
                wake.wait(guard, [] { return queued || !running; });
                queued = false;
            }
        } catch (...) {
            log("plugin.reconnect", {}, true);
            std::this_thread::sleep_for(2s);
        }
    }
}
} // namespace qc
