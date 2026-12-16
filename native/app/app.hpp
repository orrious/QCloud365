#pragma once
#include "../access.hpp"
#include "../channel.hpp"
#include "../receipt.hpp"
#include "../timeline.hpp"
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <mutex>
#include <openssl/evp.h>
#include <regex>
#include <thread>
#include <utility>

namespace qc {
using namespace std::chrono_literals;
using std::to_string;
namespace fs = std::filesystem;
using Files = std::map<string, string>;
using Set = std::set<string>;
inline string env(const char *name, string fallback = "") {
    auto p = getenv(name);
    return p && *p ? p : fallback;
}
inline string trim(string s) {
    auto i = s.find_first_not_of(" \t\n\r");
    return i == string::npos ? "" : s.substr(i, s.find_last_not_of(" \t\n\r") - i + 1);
}
inline string file(const string &path) {
    std::ifstream in(path, std::ios::binary);
    require(bool(in), "Missing application file");
    return {std::istreambuf_iterator<char>(in), {}};
}
inline string hex(std::string_view input) {
    string s;
    s.reserve(input.size() * 2);
    constexpr char digits[] = "0123456789abcdef";
    for (unsigned char c : input) {
        s += digits[c >> 4];
        s += digits[c & 15];
    }
    return s;
}
inline string unhex(string s) {
    require(s.size() % 2 == 0, "Invalid binary data");
    auto nibble = [](char c) { return c >= 'a' ? c - 'a' + 10 : c - '0'; };
    for (size_t i = 0; i < s.size() / 2; i++)
        s[i] = char(nibble(s[i * 2]) * 16 + nibble(s[2 * i + 1]));
    s.resize(s.size() / 2);
    return s;
}
inline string hash(const string &data, const EVP_MD *md = EVP_sha256()) {
    unsigned char out[EVP_MAX_MD_SIZE];
    unsigned n = 0;
    require(EVP_Digest(data.data(), data.size(), out, &n, md, nullptr) == 1, "Hash failed");
    return hex({reinterpret_cast<char *>(out), n});
}
inline string replace(string s, const string &from, const string &to) {
    for (size_t i = 0; (i = s.find(from, i)) != string::npos; i += to.size())
        s.replace(i, from.size(), to);
    return s;
}
inline Strings configured(const char *name) {
    std::istringstream in(env(name));
    string s;
    Set values;
    while (std::getline(in, s, ','))
        if (!(s = trim(s)).empty())
            values.insert(s);
    return {values.begin(), values.end()};
}
inline bool includes(const Strings &list, const string &item) {
    return std::find(list.begin(), list.end(), item) != list.end();
}
inline string str(const Json &j, const char *k) {
    return j.at(k).get<string>();
}
inline bool uuid(const string &id) {
    static const std::regex pattern("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}");
    return std::regex_match(id, pattern);
}
inline void permit(bool b) {
    if (!b)
        throw Forbidden("Access denied");
}
struct Conflict {};
struct Busy {};
struct Paused {};
inline void check(bool b) {
    if (!b)
        throw Conflict{};
}
inline const Strings schemas = configured("ONEQGIS_SCHEMAS"),
                     projectSchemas = env("ONEQGIS_PROJECT_SCHEMAS").empty() ? Strings{"oneqgis_projects"} : configured("ONEQGIS_PROJECT_SCHEMAS"),
                     editors = configured("ONEQGIS_PROJECT_EDITORS"),
                     hosts = configured("ONEQGIS_PROJECT_HOSTS");
inline const string local = "http://127.0.0.1:8765";
inline string origin, host;
inline bool proxy = false;
inline std::atomic<bool> running{true}, listening{false};
void log(const string &event, Json fields = Json::object(), bool warning = false);
using Connection = std::unique_ptr<PGconn, decltype(&PQfinish)>;
Connection connect();
Connection sourceConnection(const string &database);
Json databaseChoices(Transaction db);
Transaction sourceDatabase(Transaction db,const string &database);
Json sourceSchemas(Transaction db);
Json registerSource(Transaction db,const Json &body);
inline void sql(PGconn *c, const string &query) {
    Rows result(PQexec(c, query.c_str()));
}
struct Session {
    Connection connection{nullptr, PQfinish};
    std::map<string,Connection> sources;
    uintptr_t ptr;
    Session();
    ~Session();
    Session(const Session &) = delete;
    Transaction db() const { return Transaction(ptr); }
    void commit();
};
string zip(const Files &);
Files unzip(const string &blob);
string archive(const string &name);
Json projectInventory(Transaction db);
Json projectSources(Transaction db,const Json &body);
void manageProject(Transaction db, const Json &body, std::string_view upload = {});
string augment(const string &);
Json describe(Json, bool);
string generate(Transaction, const Json &, bool native = false, const string &at = "");
struct Project {
    Json meta;
    string xml, topic, table, blob;
};
struct User {
    int64_t device = 0;
    string actor;
    bool editable = false;
    bool editor() const { return editable && includes(editors, actor); }
};
struct Reply {
    string data = "{}", type = "json";
    int status = 200;
    std::function<Json()> after;
    void json(const Json &value) { data = value.dump(); }
    void binary(string value) {
        data = std::move(value);
        type = "zip";
    }
};
std::vector<Project> projects(Transaction, const User &, const string &pid = "", bool lock = false);
Project project(Transaction, const User &, const string &, bool lock = false);
string projectCopy(Transaction, const User &, const string &, bool);
std::pair<Json, string> prepare(Transaction, const User &, const string &);
Json publish(Transaction, const User &, const Project &, const Json &, bool prefer = false);
Json design(Transaction, const User &, const Project &, const Json &);
string section(const string &, const string &, const string &);
Json offlineWindow(Transaction, const User &, const Project &, const Json &, const string &, const string &);
void timeline(Transaction, const User &, const Route &, const Json &, Reply &);
Json demo(Transaction, const User &, const Json &, bool, const Strings &clients = {"QGIS", "QField"});
void validateDemo(const Json &, const Strings &);
Json pluginEntries(const fs::path &);
Json mergeTest(const Json &);
Json pluginCatalog(Transaction);
void pluginsInstall(Transaction);
Json pluginControl(Transaction, const Json &);
Json invoke(const Json &, const Json &);
void pluginLoop();
void wakePlugins();
Strings scan(Transaction);
void install();
void startDatabaseLogin();
string loginSetup(const Json &body);
bool setupSignedIn(const Request &request);
string setupCookie(const string &token);
void startAdmin();
bool needsAdminSetup();
string finishAdminSetup(const Request &request, const string &payload);
bool validAdmin(const string &header);
void startEvents();
void stopEvents();
void events(Channel &, const Request &, Json &);
void dashboardEvents(Channel &);
Json connected();
string exchange(uintptr_t, const string &, const string &, const string &, bool);
void resolve_group(uintptr_t, const string &, const string &, const string &);
} // namespace qc
