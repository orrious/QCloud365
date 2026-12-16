#include "app.hpp"
#include "../visibility.hpp"
#include "oidc.hpp"
#include "templates.hpp"
#include <sqlite3.h>
#include <zip.h>
namespace qc {
using Zip = std::unique_ptr<zip_t, decltype(&zip_discard)>;
using Source = std::unique_ptr<zip_source_t, decltype(&zip_source_free)>;
string zip(const Files &files) {
    Source src(zip_source_buffer_create(nullptr, 0, 0, nullptr), zip_source_free);
    require(bool(src), "Archive allocation failed");
    Zip out(zip_open_from_source(src.get(), ZIP_CREATE | ZIP_TRUNCATE, nullptr), zip_discard);
    require(bool(out), "Archive unavailable");
    zip_source_keep(src.get());
    for (auto &[name, data] : files) {
        Source entry(zip_source_buffer(out.get(), data.data(), data.size(), 0), zip_source_free);
        require(entry && zip_file_add(out.get(), name.c_str(), entry.get(), ZIP_FL_ENC_UTF_8) >= 0,
                "Invalid archive entry");
        entry.release();
    }
    require(zip_close(out.get()) == 0, "Archive write failed");
    out.release();
    zip_stat_t stat{};
    require(zip_source_stat(src.get(), &stat) == 0 && zip_source_open(src.get()) == 0, "Archive read failed");
    string result(stat.size, '\0');
    auto n = zip_source_read(src.get(), result.data(), stat.size);
    zip_source_close(src.get());
    require(n == zip_int64_t(stat.size), "Incomplete archive");
    return result;
}
Files unzip(const string &blob) {
    Source src(zip_source_buffer_create(blob.data(), blob.size(), 0, nullptr), zip_source_free);
    require(bool(src), "Invalid archive");
    Zip z(zip_open_from_source(src.get(), ZIP_RDONLY, nullptr), zip_discard);
    require(bool(z), "Invalid project");
    src.release();
    Files files;
    size_t remaining = 33554432;
    for (zip_int64_t i = 0; i < zip_get_num_entries(z.get(), 0); ++i) {
        zip_stat_t info{};
        require(zip_stat_index(z.get(), i, 0, &info) == 0 && info.size <= remaining, "Project too large");
        remaining -= info.size;
        std::unique_ptr<zip_file_t, decltype(&zip_fclose)> f(zip_fopen_index(z.get(), i, 0), zip_fclose);
        string data(info.size, '\0');
        require(f && zip_fread(f.get(), data.data(), data.size()) == zip_int64_t(info.size) &&
                    files.emplace(info.name, std::move(data)).second,
                "Invalid project archive");
    }
    return files;
}
string archive(const string &name) {
    if (name == "oneqgis_server.zip") {
        Files files;
        for (auto item : {"__init__.py", "metadata.txt", "api.py", "plugin.py", "snapshot.py", "view.py", "README.md"}) {
            string path = string("oneqgis_server/") + item;
            files[path] = file("extensions/qgis-server/" + path);
        }
        return zip(files);
    }
    bool field = name == "oneQGIS-QField.zip";
    Strings paths = field ? Strings{"main.qml", "LayerSync.qml", "History.js", "metadata.txt"}
                          : Strings{"__init__.py",   "metadata.txt", "plugin.py",  "outbox.py",
                                    "registered.py", "cache.py", "design.py",    "timeline.py", "offline.py"};
    Files files;
    for (auto &path : paths) {
        string data = file((field ? "qfield/" : "qgis/oneqgis/") + path);
        if (path == "main.qml" || path == "plugin.py") {
            require(data.find(local) != string::npos && data.find(local) == data.rfind(local),
                    "Invalid client endpoint");
            data = replace(data, local, origin);
            string cache = field ? "oneQGIS_demo" : "oneqgis-demo";
            if (oidcEnabled()) {
                data = field ? replace(data, "bool oidc: false", "bool oidc: true")
                             : replace(data, "OIDC = False", "OIDC = True");
                data = replace(data, cache, cache + "-oidc");
            }
            if (origin != local)
                data = replace(data, cache, cache + "-" + hash(origin).substr(0, 16));
        }
        files["oneqgis/" + path] = std::move(data);
    }
    return zip(files);
}
namespace {
struct SQLite {
    sqlite3 *db = nullptr;
    explicit SQLite(const string &data) {
        require(sqlite3_open(":memory:", &db) == SQLITE_OK, "SQLite open failed");
        auto bytes = static_cast<unsigned char *>(sqlite3_malloc64(data.size()));
        if (!bytes) {
            sqlite3_close(db);
            throw std::bad_alloc();
        }
        memcpy(bytes, data.data(), data.size());
        if (sqlite3_deserialize(db, "main", bytes, data.size(), data.size(),
                                SQLITE_DESERIALIZE_FREEONCLOSE | SQLITE_DESERIALIZE_RESIZEABLE) !=
            SQLITE_OK) {
            sqlite3_close(db);
            throw std::invalid_argument("Invalid template");
        }
    }
    ~SQLite() { sqlite3_close(db); }
    void run(const string &command) {
        require(sqlite3_exec(db, command.c_str(), nullptr, nullptr, nullptr) == SQLITE_OK,
                "GeoPackage generation failed");
    }
    string save() {
        sqlite3_int64 size = 0;
        std::unique_ptr<unsigned char, decltype(&sqlite3_free)> image(sqlite3_serialize(db, "main", &size, 0),
                                                                      sqlite3_free);
        require(bool(image), "Cannot serialize GeoPackage");
        return {reinterpret_cast<char *>(image.get()), size_t(size)};
    }
};
string quote(const string &v) {
    return "'" + replace(v, "'", "''") + "'";
}
string xml(const string &v) {
    return replace(replace(replace(replace(v, "&", "&amp;"), "\"", "&quot;"), "<", "&lt;"), ">", "&gt;");
}
string layerXml(const Json &spec, double *e) {
    string srid = spec.at("srid").dump(), shape = spec.at("shape"),
           title = str(spec, "schema") + "." + str(spec, "table");
    string crs = "<spatialrefsys><authid>EPSG:" + srid + "</authid><srid>" + srid + "</srid></spatialrefsys>";
    string config, aliases, readonly, bounds;
    double pad = std::max({(e[2] - e[0]) * 0.1, (e[3] - e[1]) * 0.1, 0.001});
    int i = 0;
    for (string key : {"xmin", "ymin", "xmax", "ymax"}) {
        bounds += "<" + key + ">" + Json(e[i] + (i < 2 ? -pad : pad)).dump() + "</" + key + ">";
        ++i;
    }
    for (string k : {"fid", "qc_rev", "qc_key"})
        if (k != "qc_key" || spec.at("automatic") == true)
            config += "<field name=\"" + k + "\"><editWidget type=\"Hidden\"/></field>";
    for (auto &f : spec.at("fields")) {
        string col = f.at("local");
        aliases += "<alias field=\"" + col + "\" name=\"" + xml(str(f, "name")) + "\"/>";
        if (!f.at("writable").get<bool>())
            readonly += "<field name=\"" + col + "\" editable=\"0\"/>";
    }
    Files args = {{"title", xml(title)},
                  {"key", xml(str(spec, "key"))},
                  {"shape", shape},
                  {"geom", replace(replace(shape, "Multi", ""), "LineString", "Line")},
                  {"layer", "qc_" + replace(spec.at("id"), "-", "")},
                  {"crs", crs},
                  {"bounds", bounds},
                  {"config", config},
                  {"srid", srid},
                  {"aliases", aliases},
                  {"readonly", readonly},
                  {"ro", spec.at("editable") == true ? "0" : "1"}};
    string result = layerTemplate;
    for (auto &[k, v] : args)
        result = replace(result, "{" + k + "}", v);
    return result;
}
} // namespace
string augment(const string &input) {
    auto entries = unzip(input);
    auto &xml = entries.at("oneQGIS.qgs");
    if (xml.find("oneqgis_events") == string::npos)
        xml = replace(xml, "</projectlayers>", string(journalLayer) + "</projectlayers>");
    SQLite db(entries.at("points.gpkg"));
    db.run(journalSQL);
    for (string action : {"insert", "delete", "update"}) {
        string ref = action == "delete" ? "OLD" : "NEW";
        db.run("CREATE TRIGGER oneqgis_" + action + " AFTER " + action +
               " ON points BEGIN INSERT INTO oneqgis_events(geom,uid,owner,status,kind,changeid) VALUES(" +
               ref + ".geom," + ref + ".uid," + ref + ".owner," + ref + ".status,'" + action + "'," +
               uuidSQL + ");END");
    }
    entries["points.gpkg"] = db.save();
    return zip(entries);
}
Json describe(Json spec, bool editable) {
    spec["editable"] = editable && spec.value("editable", true);
    spec["fields"] = Json::array();
    static const Files types = {{"smallint", "INTEGER"},
                                {"integer", "INTEGER"},
                                {"real", "REAL"},
                                {"double precision", "REAL"},
                                {"boolean", "BOOLEAN"}};
    int i = 0;
    for (auto f : spec.at("columns")) {
        f["local"] = "attr_" + to_string(i++);
        if (f.at("name") == spec.at("key") || f.at("name") == spec.at("geometry"))
            continue;
        string type = f.at("type");
        f["storage"] = types.contains(type) ? types.at(type) : "TEXT";
        spec["fields"].push_back(f);
    }
    return spec;
}
string generate(Transaction pg, const Json &spec, bool native, const string &at) {
    pg=layerDatabase(pg,spec);
    auto srid = spec.at("srid").dump();
    auto crs =
        pg("SELECT srtext FROM public.spatial_ref_sys WHERE srid=$1 AND auth_srid=srid AND auth_name='EPSG'",
           {srid});
    require(crs.size(), "EPSG coordinate system required");
    auto rows = pg(R"(WITH latest AS (
          SELECT DISTINCT ON(uid) uid,rev,value FROM oneqgis.feature_history h
          WHERE layer=$1 AND ($4='' OR (
              uid IN (SELECT jsonb_object_keys(nullif($4,'')::jsonb))
              AND NOT EXISTS (SELECT FROM oneqgis.feature_history gone
                  WHERE gone.layer=h.layer AND gone.uid=h.uid AND gone.operation='DELETE' AND gone.rev>=h.rev))) AND ($2='' OR NOT EXISTS (SELECT FROM oneqgis.boundary b WHERE b.xid=transaction_id
          AND b.stamp>nullif($2,'')::timestamptz)) ORDER BY uid,rev DESC
        ), data AS (
          SELECT uid,rev,value,ST_GeomFromGeoJSON(NULLIF(value->$3::text,'null'::jsonb)) AS g
          FROM latest WHERE value IS NOT NULL
        ) SELECT uid,rev,value,encode(ST_AsBinary(g,'NDR'),'hex'),ST_XMin(g),ST_YMin(g),ST_XMax(g),ST_YMax(g)
          FROM data ORDER BY uid)",
                   {spec.at("id"), at, spec.at("geometry"), visibleKeys(pg,spec)});
    double extent[] = {-1, -1, 1, 1};
    bool first = true;
    for (int i = 0; i < rows.size(); i++)
        if (!rows.is_null(i, 4)) {
            for (int j = 0; j < 4; j++) {
                auto x = std::stod(rows.at(i, j + 4));
                extent[j] = first ? x : (j < 2 ? std::min(x, extent[j]) : std::max(x, extent[j]));
            }
            first = false;
        }
    SQLite db(file("seed/empty.gpkg"));
    db.run("BEGIN");
    db.run("INSERT OR IGNORE INTO gpkg_spatial_ref_sys VALUES('EPSG:" + srid + "'," + srid + ",'EPSG'," +
           srid + "," + quote(crs.at()) + ",NULL)");
    string shape = spec.at("shape");
    for (auto &c : shape)
        c = std::toupper(c);
    Strings columns = {"geom", "qc_key", "qc_rev"},
            ddl = {"fid INTEGER PRIMARY KEY AUTOINCREMENT", "geom " + shape, "qc_key TEXT",
                   "qc_rev INTEGER DEFAULT 0"};
    std::vector<std::pair<string, string>> rename = {{"fid", "_qc_fid"}, {"qc_key", spec.at("key")}};
    for (auto &field : spec.at("fields")) {
        string name = field.at("local");
        columns.push_back(name);
        ddl.push_back(name + " " + str(field, "storage"));
        rename.emplace_back(name, field.at("name"));
    }
    string bounds;
    for (double d : extent)
        bounds += "," + Json(d).dump();
    for (string table : {"features", "oneqgis_events"}) {
        db.run("CREATE TABLE " + table + "(" + join(ddl) +
               (table == "features" ? ",UNIQUE(qc_key))" : ",kind TEXT,changeid TEXT)"));
        db.run("INSERT INTO gpkg_contents(table_name,data_type,identifier,srs_id,min_x,min_y,max_x,max_y) "
               "VALUES('" +
               table + "','features','" + table + "'," + srid + bounds + ")");
        db.run("INSERT INTO gpkg_geometry_columns VALUES('" + table + "','geom','" + shape + "'," + srid +
               ",0,0)");
    }
    string names = join(columns);
    string insert = "INSERT INTO features(" + names + ") VALUES(" + join(Strings(columns.size(), "?")) + ")";
    sqlite3_stmt *stmt = nullptr;
    require(sqlite3_prepare_v2(db.db, insert.c_str(), -1, &stmt, nullptr) == SQLITE_OK, "Invalid fields");
    std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)> guard(stmt, sqlite3_finalize);
    for (int i = 0; i < rows.size(); i++) {
        sqlite3_reset(stmt);
        sqlite3_clear_bindings(stmt);
        if (!rows.is_null(i, 3)) {
            string blob("GP\0\1", 4);
            unsigned id = std::stoul(srid);
            for (int b = 0; b < 4; b++)
                blob += char(id >> (8 * b));
            blob += unhex(rows.at(i, 3));
            sqlite3_bind_blob(stmt, 1, blob.data(), blob.size(), SQLITE_TRANSIENT);
        }
        auto bind = [&](int k, const string &v) {
            sqlite3_bind_text(stmt, k, v.data(), v.size(), SQLITE_TRANSIENT);
        };
        bind(2, rows.at(i));
        bind(3, rows.at(i, 1));
        Json values = Json::parse(rows.at(i, 2));
        int n = 3;
        for (auto &f : spec.at("fields")) {
            ++n;
            auto &value = values.at(str(f, "name"));
            if (value.is_null())
                continue;
            if (f.at("type") == "jsonb")
                bind(n, value.dump());
            else if (value.is_boolean())
                sqlite3_bind_int(stmt, n, value.get<bool>());
            else
                bind(n, value.is_string() ? value.get<string>() : value.dump());
        }
        require(sqlite3_step(stmt) == SQLITE_DONE, "Invalid GeoPackage feature");
    }
    guard.reset();
    db.run("INSERT INTO oneqgis_events(" + names + ",kind) SELECT " + names +
           ",'base' FROM features ORDER BY fid");
    if (spec.at("automatic") == true)
        db.run(string("CREATE TRIGGER qc_assign AFTER INSERT ON features WHEN NEW.qc_key IS NULL BEGIN "
                      "UPDATE features SET qc_key=") +
               uuidSQL + " WHERE fid=NEW.fid; END");
    db.run("CREATE TRIGGER qc_stable BEFORE UPDATE OF qc_key ON features WHEN OLD.qc_key IS NOT NULL AND "
           "NEW.qc_key IS NOT OLD.qc_key BEGIN SELECT RAISE(ABORT,'Feature keys are immutable'); END");
    for (string action : {"insert", "update", "delete"}) {
        string ref = action == "delete" ? "OLD" : "NEW";
        Strings vals;
        for (auto &k : columns)
            vals.push_back(ref + "." + k);
        db.run("CREATE TRIGGER qc_" + action + " AFTER " + action + " ON features WHEN " + ref +
               ".qc_key IS NOT NULL BEGIN INSERT INTO oneqgis_events(" + names + ",kind,changeid) VALUES(" +
               join(vals) + ",'" + action + "'," + uuidSQL + "); END");
    }
    if (native)
        for (int pass = 0; pass < 2; pass++)
            for (size_t i = 0; i < rename.size(); ++i) {
                string tmp = "_qc_tmp_" + to_string(i), old = pass ? tmp : rename[i].first,
                       next = pass ? rename[i].second : tmp;
                db.run("ALTER TABLE features RENAME COLUMN \"" + old + "\" TO \"" +
                       replace(next, "\"", "\"\"") + "\"");
            }
    db.run("COMMIT;VACUUM");
    if (native)
        return db.save();
    return zip({{"QC-" + str(spec, "id") + ".qgs", layerXml(spec, extent)},
                {"features.gpkg", db.save()},
                {"layer.json", spec.dump()}});
}
} // namespace qc
