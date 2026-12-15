#include "app.hpp"
#include <algorithm>
#include <openssl/crypto.h>
#include <openssl/rand.h>
#include <mutex>

namespace qc {
namespace {
using Clock = std::chrono::steady_clock;
std::mutex adminLock;
string temporaryDigest, sessionDigest, salt, verifier, accepted;
Clock::time_point expires;

string randomBytes() {
    string bytes(16, '\0');
    if (RAND_bytes(reinterpret_cast<unsigned char *>(bytes.data()), bytes.size()) != 1)
        throw std::runtime_error("Random generator unavailable");
    return bytes;
}

bool same(const string &a, const string &b) {
    return a.size() == b.size() && CRYPTO_memcmp(a.data(), b.data(), a.size()) == 0;
}

string derive(const string &password, const string &seed) {
    string key(32, '\0');
    if (PKCS5_PBKDF2_HMAC(password.data(), password.size(),
                          reinterpret_cast<const unsigned char *>(seed.data()), seed.size(),
                          600000, EVP_sha256(), key.size(), reinterpret_cast<unsigned char *>(key.data())) != 1)
        throw std::runtime_error("Password hashing unavailable");
    return key;
}

// A second instance may have completed the same first-run flow.
bool loadPassword() {
    Session session;
    auto row = session.db()("SELECT encode(salt,'hex'),encode(verifier,'hex') FROM oneqgis.admin_password");
    session.commit();
    if (!row.size())
        return false;
    salt = unhex(row.at());
    verifier = unhex(row.at(0, 1));
    temporaryDigest.clear();
    sessionDigest.clear();
    return true;
}

void issuePassword(const string &event) {
    auto initial = hex(randomBytes());
    temporaryDigest = hash(initial);
    expires = Clock::now() + 15min;
    log(event, {{"actor", "admin"}, {"url", origin + "/"}, {"setup_password", initial},
        {"expires_in_seconds", 900},
        {"message", "Sign in to start setup. Restart the app for a fresh setup password."}}, true);
}

string cookieName() {
    return origin == local ? "oneQGIS-setup=" : "__Host-oneQGIS-setup=";
}

// Called with adminLock held. This session grants setup access only.
bool authorized(const Request &request) {
    if (sessionDigest.empty() || Clock::now() >= expires) return false;
    auto prefix = cookieName();
    bool found = false;
    for (auto &header : request.values("Cookie")) {
        std::istringstream cookies(header);
        string pair;
        while (std::getline(cookies, pair, ';')) {
            pair = trim(pair);
            if (!pair.starts_with(prefix)) continue;
            if (found || !same(sessionDigest, hash(pair.substr(prefix.size())))) return false;
            found = true;
        }
    }
    return found;
}
} // namespace

void startDatabaseLogin() {
    std::lock_guard lock(adminLock);
    issuePassword("database.setup_required");
}

void startAdmin() {
    std::lock_guard lock(adminLock);
    // Continue the existing setup session only for an unclaimed database.
    if (!loadPassword() && temporaryDigest.empty()) issuePassword("admin.setup_required");
}

string setupCookie(const string &token) {
    return cookieName() + token + "; Path=/; HttpOnly; SameSite=Strict; Max-Age=" +
           (token.empty() ? "0" : "900") + (origin == local ? "" : "; Secure");
}

string loginSetup(const Json &body) {
    auto initial = str(body, "initial");
    std::lock_guard lock(adminLock);
    permit(!temporaryDigest.empty() && sessionDigest.empty() && Clock::now() < expires &&
           same(temporaryDigest, hash(initial)));
    auto token = hex(randomBytes()) + hex(randomBytes());
    sessionDigest = hash(token);
    expires = Clock::now() + 15min;
    return setupCookie(token);
}

bool setupSignedIn(const Request &request) {
    std::lock_guard lock(adminLock);
    return authorized(request);
}

bool needsAdminSetup() {
    std::lock_guard lock(adminLock);
    return !temporaryDigest.empty() && !loadPassword();
}

void finishAdminSetup(const Request &request, const string &payload) {
    std::lock_guard lock(adminLock);
    permit(authorized(request));
    auto password = str(Json::parse(payload), "password");
    require(password.size() >= 12 && password.size() <= 256 && !same(hash(password), temporaryDigest) &&
                password.find_first_not_of(' ') != string::npos &&
                std::none_of(password.begin(), password.end(), [](unsigned char c) { return c < 32 || c == 127; }),
            "Choose a different password of 12 to 256 bytes without control characters.");
    auto seed = randomBytes();
    auto key = derive(password, seed);
    Session session;
    auto row = session.db()(R"(INSERT INTO oneqgis.admin_password(salt,verifier)
        VALUES (decode($1,'hex'),decode($2,'hex')) ON CONFLICT DO NOTHING RETURNING singleton)",
        {hex(seed), hex(key)});
    session.commit();
    permit(row.size() == 1);
    salt = std::move(seed);
    verifier = std::move(key);
    temporaryDigest.clear();
    sessionDigest.clear();
}

bool validAdmin(const string &header) {
    std::lock_guard lock(adminLock);
    if (!temporaryDigest.empty() || verifier.empty())
        return false;
    if (!header.starts_with("Basic ") || header.size() > 360)
        return false;

    // Basic auth repeats on every dashboard request. After a successful KDF,
    // compare a process-local fingerprint instead of hashing on every refresh.
    auto fingerprint = hash(header);
    if (!accepted.empty())
        return same(accepted, fingerprint);
    auto encoded = header.substr(6);
    if (encoded.empty() || encoded.size() % 4)
        return false;
    string plain(encoded.size(), '\0');
    int n = EVP_DecodeBlock(reinterpret_cast<unsigned char *>(plain.data()),
                            reinterpret_cast<const unsigned char *>(encoded.data()), encoded.size());
    if (n <= 0)
        return false;
    n -= encoded.ends_with("==") ? 2 : encoded.ends_with("=") ? 1 : 0;
    if (n < 6 || !plain.starts_with("admin:"))
        return false;
    auto password = plain.substr(6, n - 6);
    if (!admin_authorized(header, password) || !same(derive(password, salt), verifier))
        return false;
    accepted = std::move(fingerprint);
    return true;
}
} // namespace qc
