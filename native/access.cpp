#include "access.hpp"
#include <openssl/crypto.h>
#include <openssl/evp.h>
#include <openssl/rand.h>
#include <openssl/sha.h>
#include <algorithm>
#include <array>
#include <regex>

namespace qc {
namespace {
string base64(const unsigned char* input, size_t length) {
    string result(4*((length+2)/3)+1,'\0');
    int size = EVP_EncodeBlock(reinterpret_cast<unsigned char*>(result.data()),input,length);
    if (size<0) throw std::runtime_error("Encoding failed");
    result.resize(size);
    return result;
}

string token() {
    std::array<unsigned char,32> bytes{};
    if (RAND_bytes(bytes.data(),bytes.size())!=1)
        throw std::runtime_error("Random generator unavailable");
    string value = base64(bytes.data(),bytes.size());
    value.pop_back(); // Exactly one padding byte for 32 bytes of entropy.
    std::replace(value.begin(),value.end(),'+','-');
    std::replace(value.begin(),value.end(),'/','_');
    return value;
}

// Only send a digest to PostgreSQL, even when query logging is enabled.
string digest(const string& value) {
    static const std::regex valid("[A-Za-z0-9_-]{43}");
    if (!std::regex_match(value,valid)) throw Unauthorized("Invalid token");
    std::array<unsigned char,SHA256_DIGEST_LENGTH> bytes{};
    if (!SHA256(reinterpret_cast<const unsigned char*>(value.data()),value.size(),bytes.data()))
        throw std::runtime_error("Digest failed");
    const char* hex = "0123456789abcdef";
    string result;
    for (auto byte : bytes) {
        result += hex[byte>>4];
        result += hex[byte&15];
    }
    return result;
}
}

bool admin_authorized(const string& header, const string& password) {
    if (password.empty()) return false;
    string plain = "admin:"+password;
    string expected = "Basic "+base64(reinterpret_cast<const unsigned char*>(plain.data()),plain.size());
    return header.size()==expected.size() && CRYPTO_memcmp(header.data(),expected.data(),header.size())==0;
}

Device authenticate(uintptr_t conn, const Strings& headers) {
    if (headers.size()!=1 || !headers.front().starts_with("Bearer "))
        throw Unauthorized("Expected one bearer token");
    Transaction db(conn);
    auto row = db(R"(SELECT id,actor,editable,revoked,expires_at<=clock_timestamp() FROM oneqgis.device
        WHERE digest=decode($1,'hex')
        FOR SHARE)",{digest(headers.front().substr(7))});
    if (!row.size()) throw Unauthorized("Invalid credentials");
    if (row.at(0,3)=="t") throw Unauthorized("revoked");
    if (row.at(0,4)=="t") throw Unauthorized("expired");
    return {std::stoll(row.at()),row.at(0,1),row.at(0,2)=="t"};
}

string manage(uintptr_t conn, const string& payload) {
    Transaction db(conn);
    auto body = Json::parse(payload);
    auto& action = body.at("action");
    if (action=="issue") {
        static const std::regex allowed("[a-zA-Z0-9_@.-]{1,80}");
        string actor = body.at("actor");
        require(std::regex_match(actor,allowed) && body.at("editable").is_boolean(),
                "Invalid actor or permissions");
        auto secret = token();
        auto row = db(R"(INSERT INTO oneqgis.device(digest,actor,editable,expires_at)
            VALUES (decode($1,'hex'),$2,$3,now()+interval '30 days') RETURNING id)",
            {digest(secret),actor,body.at("editable").dump()});
        return Json{{"id",std::stoll(row.at())},{"token",secret}}.dump();
    }
    if (action=="revoke" && body.at("id").is_number_integer()) {
        auto row = db("UPDATE oneqgis.device SET revoked=true WHERE id=$1 RETURNING id",
                      {body.at("id").dump()});
        if (row.size()) return R"({"revoked":true})";
    }
    throw std::invalid_argument("Invalid device request");
}

string devices(uintptr_t conn) {
    Transaction db(conn);
    return db(R"(SELECT coalesce(json_agg(d ORDER BY id),'[]') FROM (
        SELECT id,actor,editable,expires_at AS expires,renew.deadline AS renewable_until,i.role_name AS role,r.rolcanlogin AS pg_login,ARRAY(
            SELECT layer FROM oneqgis.layer_access WHERE device=dev.id ORDER BY layer
        ) AS layers FROM oneqgis.device dev
        LEFT JOIN oneqgis.identity_session i ON i.session_id=dev.id
        LEFT JOIN pg_roles r ON r.oid=i.role_id AND r.rolname=i.role_name
        LEFT JOIN oneqgis.renewal renew ON renew.session_id=dev.id
        WHERE NOT revoked AND (expires_at>now() OR renew.deadline>now()) AND i.pending_until IS NULL
    ) d)").at();
}

string package_name(const OptionalText& layer, const OptionalText& project) {
    if (project) {
        string name = "QP-"+*project;
        std::replace(name.begin(),name.end(),'/','-');
        return name;
    }
    return layer ? "QC-"+*layer : "oneQGIS";
}

string ticket(uintptr_t conn, int64_t device, const OptionalText& layer, const OptionalText& project) {
    Transaction db(conn);
    const auto secret = token();
    db("DELETE FROM oneqgis.download WHERE expires_at<=now()");
    db(R"(INSERT INTO oneqgis.download(digest,device,expires_at,layer_id,project_ref)
        VALUES (decode($1,'hex'),$2,now()+interval '60 seconds',nullif($3,'')::uuid,nullif($4,'')))",
        {digest(secret),std::to_string(device),layer.value_or(""),project.value_or("")});
    return "/download/"+secret+"/"+package_name(layer,project)+".zip";
}

Download redeem(uintptr_t conn, const string& path) {
    static const std::regex route("/download/([A-Za-z0-9_-]{43})/(oneQGIS|QP-[a-f0-9-]{36}-[a-f0-9]{24}|QC-[a-f0-9-]{36})[.]zip");
    std::smatch match;
    if (!std::regex_match(path,match,route)) throw Unauthorized("Invalid ticket");
    Transaction db(conn);
    auto row = db(R"(DELETE FROM oneqgis.download
        WHERE digest=decode($1,'hex') AND expires_at>clock_timestamp()
        RETURNING device,layer_id,project_ref)",{digest(match[1].str())});
    if (!row.size()) throw Unauthorized("Unknown ticket");
    OptionalText layer, project;
    if (!row.is_null(0,1)) layer = row.at(0,1);
    if (!row.is_null(0,2)) project = row.at(0,2);
    if (match[2].str()!=package_name(layer,project)) throw Unauthorized("Incorrect package");
    auto current = db(R"(SELECT editable FROM oneqgis.device WHERE id=$1 AND NOT revoked
        AND expires_at>clock_timestamp() FOR SHARE)",{row.at()});
    if (!current.size()) throw Unauthorized("Device unavailable");
    return {std::stoll(row.at()),layer,project,current.at()=="t"};
}
}
