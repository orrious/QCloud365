#include "maps.hpp"
#include "offline.hpp"
#include <curl/curl.h>
#include <ctime>
#include <openssl/hmac.h>

namespace qc {
namespace {
string pluginKey, pluginCA;

// QGIS Server parses non-JSON POSTs as XML or form parameters before API
// dispatch. Keep both the WMS parameters and snapshot inside the signed body.
string signedRequest(string &package, const string &query) {
    string encoded(4 * ((package.size() + 2) / 3) + 1, '\0');
    int n = EVP_EncodeBlock(reinterpret_cast<unsigned char *>(encoded.data()),
                            reinterpret_cast<const unsigned char *>(package.data()), package.size());
    require(n > 0, "Invalid map package");
    encoded.resize(n);
    Json body = {{"time", std::time(nullptr)}, {"query", query}};
    body["package"] = std::move(encoded);
    package = body.dump();
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned count = 0;
    require(HMAC(EVP_sha256(), pluginKey.data(), pluginKey.size(),
                 reinterpret_cast<const unsigned char *>(package.data()), package.size(),
                 digest, &count) && count == 32, "Map signing failed");
    return "X-OneQGIS-Signature: " + hex({reinterpret_cast<char *>(digest), count});
}
}

void configureQgisServerPlugin() {
    qgisServerUrl = env("ONEQGIS_QGIS_SERVER_URL");
    auto keyFile = env("ONEQGIS_QGIS_SERVER_KEY_FILE");
    pluginCA = env("ONEQGIS_QGIS_SERVER_CA_FILE");
    if (qgisServerUrl.empty()) {
        require(keyFile.empty() && pluginCA.empty(), "Missing QGIS Server Plugin URL");
        return;
    }
    static const std::regex endpoint(
        R"(https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?(/[-a-zA-Z0-9_]+)*/oneqgis/render)");
    require(std::regex_match(qgisServerUrl, endpoint), "Expected HTTPS QGIS Server Plugin endpoint");
    pluginKey = trim(file(keyFile));
    require(std::regex_match(pluginKey, std::regex("[0-9a-f]{64}")), "Invalid QGIS Server Plugin key");
    if (!pluginCA.empty()) require(fs::is_regular_file(pluginCA), "Missing QGIS Server Plugin CA");
}
string browserToken(const Request &req) {
    string token;
    const string name = "__Host-oneQGIS=";
    for (auto &header : req.values("Cookie")) {
        std::istringstream cookies(header);
        string pair;
        while (std::getline(cookies, pair, ';')) {
            pair = trim(pair);
            if (!pair.starts_with(name)) continue;
            if (!token.empty()) throw Unauthorized("Ambiguous cookie");
            token = pair.substr(name.size());
        }
    }
    return token;
}

void MapRequest::prepare(Transaction db, const User &user, const Route &route,
                         const Request &request, Reply &reply) {
    // Separate the temporal selector from WMS. Reject encoded or duplicate keys
    // so the application and QGIS Server cannot disagree on the revision.
    auto pos = request.target.find('?');
    auto raw = pos == string::npos ? "" : request.target.substr(pos + 1);
    require(raw.size() <= 4096 && raw.find('#') == string::npos, "Invalid map query");
    std::istringstream args(raw);
    string field;
    Set keys;
    while (std::getline(args, field, '&')) {
        auto eq = field.find('=');
        auto key = field.substr(0, eq);
        require(eq != string::npos && !key.empty() && key.find_first_not_of(
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_") == string::npos, "Invalid map parameter");
        for (char &c : key) c = std::toupper(c);
        require(keys.insert(key).second, "Duplicate map parameter");
        if (key == "REQUEST") {
            auto operation = field.substr(eq+1);
            permit(operation == "GetCapabilities" || operation == "GetMap" || operation == "GetLegendGraphic");
        }
        if (key == "AT") {
            at = replace(replace(replace(replace(field.substr(eq+1), "%3A", ":"), "%3a", ":"), "%2B", "+"), "%2b", "+");
            static const std::regex utc(R"(^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?(Z|\+00:00)$)");
            require(std::regex_match(at, utc), "Expected a UTC map timestamp");
        } else {
            if (!query.empty()) query += '&';
            query += field;
        }
    }
    if (route.endpoint == "map_image") {
        require(query.empty(), "Invalid preview parameters");
        query = "REQUEST=Preview";
    } else {
        require(keys.contains("REQUEST"), "Missing WMS request");
    }
    allowCopy(route.ref);
    if (at.empty()) {
        auto p = project(db, {user.device, user.actor, false}, route.ref);
        reply.binary(readOnlySnapshot(db, p.meta.at("layers"), p.xml, ""));
    } else {
        timeline(db, user, route, {{"at", at}, {"download", true}}, reply);
    }
}

namespace {
size_t receiveImage(char *data, size_t size, size_t count, void *ptr) {
    auto &image = *static_cast<string *>(ptr);
    if (size * count > 20 * 1024 * 1024 - image.size()) return 0;
    image.append(data, size * count);
    return size * count;
}
}

void MapRequest::render(const string &id, Reply &reply) const {
    // Never return package bytes or forward browser credentials to the QGIS Server Plugin.
    auto package = std::exchange(reply.data, "{}");
    reply.type = "json";
    reply.status = 503;
    if (package.size() > 32 * 1024 * 1024) {
        reply.status = 413;
        return;
    }
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> handle(curl_easy_init(), curl_easy_cleanup);
    auto c = handle.get();
    if (!c) return;
    string output;
    std::unique_ptr<curl_slist, decltype(&curl_slist_free_all)> headers(
        curl_slist_append(nullptr, "Content-Type: application/json"), curl_slist_free_all);
    if (!headers) return;
    auto signature = signedRequest(package, query);
    if (!curl_slist_append(headers.get(), signature.c_str())) return;
    if (!pluginCA.empty()) curl_easy_setopt(c, CURLOPT_CAINFO, pluginCA.c_str());
    curl_easy_setopt(c, CURLOPT_URL, qgisServerUrl.c_str());
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, headers.get());
    curl_easy_setopt(c, CURLOPT_PROTOCOLS_STR, "https");
    curl_easy_setopt(c, CURLOPT_PROXY, "");
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT, 2L);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 16L);
    curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE_LARGE, curl_off_t(package.size()));
    curl_easy_setopt(c, CURLOPT_POSTFIELDS, package.data());
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, receiveImage);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &output);
    long status = 0;
    if (curl_easy_perform(c) != CURLE_OK) return;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status);
    if (status == 400 || status == 403 || status == 413 || status == 422) {
        reply.status = status;
    } else if (status == 200 && output.starts_with("\x89PNG\r\n\x1a\n")) {
        reply.type = "png";
        reply.data = std::move(output);
        reply.status = 200;
    } else if (status == 200 && output.starts_with("<WMS_Capabilities ")) {
        auto link = origin + "/maps/" + id + "/wms?";
        if (!at.empty()) link += "AT=" + replace(at, "+", "%2B") + "&amp;";
        reply.type = "xml";
        reply.data = replace(std::move(output), "ONEQGIS_WMS_ENDPOINT", link);
        reply.status = 200;
    }
}
}
