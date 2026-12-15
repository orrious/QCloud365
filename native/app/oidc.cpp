#include "oidc.hpp"
#include <curl/curl.h>
#include <openssl/core_names.h>
#include <openssl/param_build.h>
#include <openssl/rand.h>
#include <ctime>

namespace qc {
namespace {
const string issuer = env("ONEQGIS_OIDC_ISSUER"), client = env("ONEQGIS_OIDC_CLIENT_ID"),
             rolesFile = env("ONEQGIS_OIDC_ROLES_FILE"), secretFile = env("ONEQGIS_OIDC_SECRET_FILE");
const string scope = env("ONEQGIS_OIDC_SCOPE", "openid");
const string groupsClaim = env("ONEQGIS_OIDC_GROUPS_CLAIM", "groups");

void verify(bool ok) {
    if (!ok)
        throw Unauthorized("Invalid sign-in");
}
string encode64(const string &value, bool url = true) {
    string result(4 * ((value.size() + 2) / 3) + 1, '\0');
    auto n = EVP_EncodeBlock(reinterpret_cast<unsigned char *>(result.data()),
                             reinterpret_cast<const unsigned char *>(value.data()), value.size());
    verify(n > 0);
    result.resize(n);
    if (!url)
        return result;
    while (result.ends_with('='))
        result.pop_back();
    return replace(replace(result, "+", "-"), "/", "_");
}
string decode64(string value) {
    verify(!value.empty() && value.size() % 4 != 1 &&
           value.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_") == string::npos);
    value = replace(replace(value, "-", "+"), "_", "/");
    int pad = (4 - value.size() % 4) % 4;
    value.append(pad, '=');
    string result(value.size(), '\0');
    auto n = EVP_DecodeBlock(reinterpret_cast<unsigned char *>(result.data()),
                             reinterpret_cast<const unsigned char *>(value.data()), value.size());
    verify(n > pad);
    result.resize(n - pad);
    return result;
}
string randomValue() {
    string bytes(32, '\0');
    require(RAND_bytes(reinterpret_cast<unsigned char *>(bytes.data()), bytes.size()) == 1,
            "Random source unavailable");
    return encode64(bytes);
}
string escape(const string &value) {
    std::unique_ptr<char, decltype(&curl_free)> escaped(
        curl_easy_escape(nullptr, value.data(), static_cast<int>(value.size())), curl_free);
    if (!escaped)
        throw Busy{};
    return escaped.get();
}
void https(const string &url) {
    require(url.starts_with("https://") && url.size() < 2048 &&
                url.find_first_of("#@\\ \r\n\t") == string::npos && url.find('\0') == string::npos,
            "Invalid provider endpoint");
}
size_t collect(char *data, size_t len, size_t count, void *dest) {
    auto &body = *static_cast<string *>(dest);
    if (body.size() + len * count > 512 * 1024)
        return 0;
    body.append(data, len * count);
    return len * count;
}
Json provider(const string &url, const string &post = "", const string &basic = "") {
    https(url);
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> handle(curl_easy_init(), curl_easy_cleanup);
    auto c = handle.get();
    if (!c)
        throw Busy{};
    string body;
    curl_easy_setopt(c, CURLOPT_URL, url.c_str());
    curl_easy_setopt(c, CURLOPT_PROTOCOLS_STR, "https");
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT_MS, 2000L);
    curl_easy_setopt(c, CURLOPT_TIMEOUT_MS, 5000L);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, collect);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &body);
    auto ca = env("ONEQGIS_OIDC_CA_FILE");
    if (!ca.empty())
        curl_easy_setopt(c, CURLOPT_CAINFO, ca.c_str());
    if (!post.empty())
        curl_easy_setopt(c, CURLOPT_POSTFIELDS, post.c_str());
    if (!basic.empty()) {
        curl_easy_setopt(c, CURLOPT_HTTPAUTH, CURLAUTH_BASIC);
        curl_easy_setopt(c, CURLOPT_USERPWD, basic.c_str());
    }
    long status = 0;
    if (curl_easy_perform(c) != CURLE_OK || curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status) != CURLE_OK)
        throw Busy{};
    if (status >= 500 || status == 429)
        throw Busy{};
    verify(status == 200);
    return Json::parse(body);
}
Json discovery() {
    auto doc = provider(issuer + (issuer.ends_with('/') ? "" : "/") + ".well-known/openid-configuration");
    verify(doc.at("issuer") == issuer);
    for (auto key : {"authorization_endpoint", "token_endpoint", "jwks_uri"})
        https(str(doc, key));
    return doc;
}

// OIDC Core requires support for RS256. Only keys from the configured issuer's
// discovery document are trusted. Never follow a URL from the token itself.
void verifySignature(const Json &jwk, const string &message, const string &signature) {
    auto bn = [](const string &v) {
        auto raw = decode64(v);
        verify(raw.size() <= 1024);
        return std::unique_ptr<BIGNUM, decltype(&BN_free)>(
            BN_bin2bn(reinterpret_cast<const unsigned char *>(raw.data()), raw.size(), nullptr), BN_free);
    };
    auto n = bn(str(jwk, "n")), e = bn(str(jwk, "e"));
    std::unique_ptr<OSSL_PARAM_BLD, decltype(&OSSL_PARAM_BLD_free)> builder(
        OSSL_PARAM_BLD_new(), OSSL_PARAM_BLD_free);
    verify(n && e && BN_num_bits(n.get()) >= 2048 && builder &&
           OSSL_PARAM_BLD_push_BN(builder.get(), OSSL_PKEY_PARAM_RSA_N, n.get()) &&
           OSSL_PARAM_BLD_push_BN(builder.get(), OSSL_PKEY_PARAM_RSA_E, e.get()));
    std::unique_ptr<OSSL_PARAM, decltype(&OSSL_PARAM_free)> params(
        OSSL_PARAM_BLD_to_param(builder.get()), OSSL_PARAM_free);
    std::unique_ptr<EVP_PKEY_CTX, decltype(&EVP_PKEY_CTX_free)> ctx(
        EVP_PKEY_CTX_new_from_name(nullptr, "RSA", nullptr), EVP_PKEY_CTX_free);
    EVP_PKEY *raw = nullptr;
    verify(params && ctx && EVP_PKEY_fromdata_init(ctx.get()) == 1 &&
           EVP_PKEY_fromdata(ctx.get(), &raw, EVP_PKEY_PUBLIC_KEY, params.get()) == 1);
    std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)> key(raw, EVP_PKEY_free);
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> md(EVP_MD_CTX_new(), EVP_MD_CTX_free);
    verify(md && EVP_DigestVerifyInit(md.get(), nullptr, EVP_sha256(), nullptr, key.get()) == 1 &&
           EVP_DigestVerify(md.get(), reinterpret_cast<const unsigned char *>(signature.data()), signature.size(),
                            reinterpret_cast<const unsigned char *>(message.data()), message.size()) == 1);
}
Json claims(const Json &doc, const string &jwt, const string &nonce, bool refreshing=false) {
    auto first = jwt.find('.'), last = jwt.rfind('.');
    verify(first < last && jwt.size() < 65536);
    auto header = Json::parse(decode64(jwt.substr(0, first)));
    verify(header.at("alg") == "RS256" && !header.contains("crit"));
    Json key;
    auto jwks = provider(str(doc, "jwks_uri"));
    for (auto &jwk : jwks.at("keys")) {
        if (jwk.value("use", "sig") != "sig" || jwk.value("alg", "RS256") != "RS256" ||
            jwk.value("kty", "") != "RSA" ||
            (header.contains("kid") && str(header, "kid") != jwk.value("kid", "")))
            continue;
        verify(key.is_null());
        key = jwk;
    }
    verify(!key.is_null());
    verifySignature(key, jwt.substr(0, last), decode64(jwt.substr(last + 1)));
    auto c = Json::parse(decode64(jwt.substr(first + 1, last - first - 1)));
    auto aud = c.at("aud");
    auto now = std::time(nullptr);
    verify(c.at("iss") == issuer && ((refreshing && !c.contains("nonce")) || c.at("nonce") == nonce) && !str(c, "sub").empty() &&
           str(c, "sub").size() <= 255 && c.at("exp").is_number_integer() &&
           c.at("exp") > now && c.at("iat").is_number_integer() && c.at("iat") <= now + 60 &&
           c.at("iat") >= now - 600 && (!c.contains("nbf") ||
           (c.at("nbf").is_number_integer() && c.at("nbf") <= now)) &&
           (aud == client || (aud.is_array() && includes(aud.get<Strings>(), client) &&
                             (aud.size() == 1 || c.contains("azp")))) &&
           c.value("azp", client) == client);
    return c;
}

Json mappings;
string configHash;
struct Role {
    string name, oid;
    Json members;
};

// Only a DBA-provisioned role can combine multiple grants. The service
// neither creates a role nor changes LOGIN, passwords or memberships.
string checkRole(Transaction db, const string &name, const Json &members) {
    auto row = db(R"(SELECT r.oid FROM pg_roles r WHERE r.rolname=$1
        AND r.rolname <> session_user AND pg_has_role(session_user,r.oid,'SET')
        AND NOT EXISTS (SELECT FROM pg_roles p WHERE
          (p.rolsuper OR p.rolbypassrls OR p.rolcreaterole OR p.rolcreatedb OR p.rolreplication
            OR p.rolname ~ '^pg_' OR p.rolname=session_user)
          AND pg_has_role(r.oid,p.oid,'MEMBER'))
        AND NOT EXISTS (SELECT FROM jsonb_array_elements_text($2::jsonb) m(name)
          LEFT JOIN pg_roles p ON p.rolname=m.name
          WHERE p.oid IS NULL OR NOT pg_has_role(r.oid,p.oid,'USAGE'))
        AND NOT has_schema_privilege(r.oid,'oneqgis','USAGE'))", {name, members.dump()});
    permit(row.size() == 1);
    return row.at();
}

string realm();
void lockAccount(Transaction,const string &);
Role mappedRole(Transaction db, const Json &identity) {
    Set selected;
    const auto &users = mappings.at("users"), &groups = mappings.at("groups");
    string subject = str(identity, "sub");
    lockAccount(db,subject);
    auto account=db("SELECT role_name,role_id,enabled FROM oneqgis.account WHERE realm=$1 AND subject=$2",
                    {realm(),subject});
    permit(!account.size() || account.at(0,2)=="t");
    if (users.contains(subject))
        selected.insert(users.at(subject).get<string>());
    else if (account.size()) {
        permit(!account.is_null(0,1) &&
               checkRole(db,account.at(),Json::array({account.at()}))==account.at(0,1));
        selected.insert(account.at());
    }
    if (!groups.empty() && identity.contains(groupsClaim))
        for (auto &group : identity.at(groupsClaim).get<Strings>())
            if (groups.contains(group))
                selected.insert(groups.at(group).get<string>());
    permit(!selected.empty());
    string role;
    if (selected.size() == 1)
        role = *selected.begin();
    else {
        for (const auto &entry : mappings.at("combined"))
            if (entry.at("members").get<Set>() == selected)
                role = str(entry, "role");
        permit(!role.empty());
    }
    return {role, checkRole(db, role, selected), selected};
}
// AES-GCM protects the provider token while it is parked between renewals.
// Each wrapping key is random and returned to the client just once.
string wrap(const string &secret, const string &input, bool encrypt) {
    auto key = decode64(secret);
    verify(key.size()==32 && !input.empty() && input.size()<=65536);
    auto data = encrypt ? input : decode64(input);
    verify(encrypt || data.size()>28);
    string iv = encrypt ? decode64(randomValue()).substr(0,12) : data.substr(0,12);
    string tag = encrypt ? string(16,'\0') : data.substr(12,16);
    if (!encrypt)
        data.erase(0,28);
    std::unique_ptr<EVP_CIPHER_CTX,decltype(&EVP_CIPHER_CTX_free)> ctx(
        EVP_CIPHER_CTX_new(),EVP_CIPHER_CTX_free);
    auto bytes = [](string &s) { return reinterpret_cast<unsigned char *>(s.data()); };
    int n=0, extra=0;
    string out(data.size()+16, '\0');
    verify(ctx && EVP_CipherInit_ex(ctx.get(),EVP_aes_256_gcm(),nullptr,bytes(key),bytes(iv),encrypt)==1 &&
           EVP_CipherUpdate(ctx.get(),bytes(out),&n,bytes(data),data.size())==1);
    if (!encrypt)
        verify(EVP_CIPHER_CTX_ctrl(ctx.get(),EVP_CTRL_GCM_SET_TAG,16,tag.data())==1);
    verify(EVP_CipherFinal_ex(ctx.get(),bytes(out)+n,&extra)==1);
    out.resize(n+extra);
    if (!encrypt)
        return out;
    verify(EVP_CIPHER_CTX_ctrl(ctx.get(),EVP_CTRL_GCM_GET_TAG,16,tag.data())==1);
    return encode64(iv+tag+out);
}

Json tokenRequest(const Json &doc, string form) {
    string basic;
    if (secretFile.empty())
        form += "&client_id=" + escape(client);
    else
        basic = escape(client) + ":" + escape(trim(file(secretFile)));
    return provider(str(doc, "token_endpoint"), form, basic);
}
string author(const Json &identity) {
    return "oidc:" + hash(Json::array({issuer, str(identity, "sub")}).dump());
}

void rotate(Transaction db, const string &id, const string &providerToken, Json &reply) {
    verify(!providerToken.empty() && providerToken.size()<=32768);
    auto secret = randomValue();
    auto row = db(R"(UPDATE oneqgis.renewal r SET key_hash=$2,sealed=$3,busy_until=NULL
        FROM oneqgis.device d WHERE d.id=r.session_id AND d.id=$1 AND NOT d.revoked
        AND r.deadline>clock_timestamp()
        RETURNING floor(extract(epoch FROM d.expires_at-clock_timestamp()))::int)",
        {id,hash("renew:"+secret),wrap(secret,providerToken,true)});
    verify(row.size()==1);
    int remaining = std::stoi(row.at());
    verify(remaining>0);
    reply["refresh"] = secret;
    reply["refresh_in"] = std::max(1, remaining - std::min(60, std::max(2,remaining/4)));
}
} // namespace

bool oidcEnabled() { return !issuer.empty(); }

namespace {
string realm() {
    return oidcEnabled() ? hash(Json::array({issuer,client}).dump()) : "local";
}
string userActor(const string &subject) {
    return oidcEnabled() ? author({{"sub",subject}}) : subject;
}
void lockAccount(Transaction db, const string &subject) {
    db("SELECT pg_advisory_xact_lock(365,hashtext($1))",{userActor(subject)});
}
bool fileUser(const string &subject) {
    return oidcEnabled() && mappings.at("users").contains(subject);
}
} // namespace

Json userInventory(Transaction db) {
    Json users=Json::object();
    if (oidcEnabled()) {
        for (auto &[subject,role]:mappings.at("users").items())
            users[subject]={{"subject",subject},{"label",subject},{"role",role},
                            {"enabled",true},{"revision",""},{"source","file"}};
    }
    auto rows=db("SELECT subject,label,role_name,enabled,xmin::text FROM oneqgis.account WHERE realm=$1",{realm()});
    for (int i=0;i<rows.size();++i) {
        auto subject=rows.at(i);
        bool fixed=fileUser(subject);
        users[subject]={{"subject",subject},{"label",rows.at(i,1)},{"enabled",rows.at(i,3)=="t"},
                        {"revision",rows.at(i,4)},{"source",fixed?"file":"dashboard"},
                        {"role",fixed?mappings.at("users").at(subject).get<string>():rows.at(i,2)}};
    }
    Json roles=Json::object(), result=Json::array();
    if (oidcEnabled()) {
        auto r=db(R"(SELECT r.rolname,r.rolcanlogin,
            (SELECT rolcreaterole FROM pg_roles WHERE rolname=current_user)
            AND EXISTS (SELECT FROM pg_auth_members WHERE roleid=r.oid AND member=current_user::regrole AND admin_option)
            FROM pg_roles r JOIN jsonb_each($1::jsonb) u ON u.value->>'role'=r.rolname)",{users.dump()});
        for (int i=0;i<r.size();++i)
            roles[r.at(i)]={{"login",r.at(i,1)=="t"},{"canChangeLogin",r.at(i,2)=="t"}};
    }
    for (auto &u:users) {
        u["actor"]=userActor(str(u,"subject"));
        if (roles.contains(str(u,"role"))) u.update(roles.at(str(u,"role")));
        result.push_back(u);
    }
    return result;
}

void registerLocalUser(Transaction db,const string &subject) {
    require(std::regex_match(subject,std::regex("[a-zA-Z0-9_@.-]{1,80}")),"Invalid user ID");
    lockAccount(db,subject);
    db("INSERT INTO oneqgis.account(realm,subject,label) VALUES('local',$1,$1) ON CONFLICT DO NOTHING",{subject});
    permit(db("SELECT enabled FROM oneqgis.account WHERE realm='local' AND subject=$1",{subject}).at()=="t");
}

Json manageUser(Transaction db,const Json &body) {
    auto action=str(body,"action"), subject=str(body,"subject");
    require(!subject.empty() && subject==trim(subject) && subject.size()<=255 &&
            !std::regex_search(subject,std::regex("[[:cntrl:]]")),"Invalid user ID");
    if (!oidcEnabled())
        require(std::regex_match(subject,std::regex("[a-zA-Z0-9_@.-]{1,80}")),"Invalid local user ID");
    lockAccount(db,subject);
    auto actor=userActor(subject);
    auto row=db("SELECT role_name,enabled,xmin::text FROM oneqgis.account WHERE realm=$1 AND subject=$2 FOR UPDATE",
                {realm(),subject});
    bool fixed=fileUser(subject);
    bool exists=fixed || row.size();
    check(action=="create" ? !exists : exists && str(body,"revision")== (row.size()?row.at(0,2):""));
    string previous=fixed ? mappings.at("users").at(subject).get<string>() : row.size()?row.at():"";
    Json audit={{"target_actor",actor},{"previous_role",previous}};
    bool revoke=false;
    if (action=="delete") {
        permit(!fixed);
        db("DELETE FROM oneqgis.account WHERE realm=$1 AND subject=$2",{realm(),subject});
        revoke=true;
    } else if (action=="login") {
        permit(oidcEnabled() && !previous.empty());
        auto oid=checkRole(db,previous,Json::array({previous}));
        auto login=body.at("login").get<bool>();
        permit(db(R"(SELECT 1 FROM pg_roles WHERE rolname=current_user AND rolcreaterole AND EXISTS
            (SELECT FROM pg_auth_members WHERE roleid=$1 AND member=current_user::regrole AND admin_option))",{oid}).size());
        check(db("SELECT rolcanlogin FROM pg_roles WHERE oid=$1",{oid}).at()!= (login?"t":"f"));
        db("ALTER ROLE "+db.quote(previous)+(login?" LOGIN":" NOLOGIN"));
        audit["login"]=login;
    } else {
        require(action=="create" || action=="edit","Unknown user action");
        auto label=trim(str(body,"label")), role=trim(str(body,"role"));
        bool enabled=body.at("enabled").get<bool>();
        require(!label.empty() && label.size()<=160,"Enter a display name");
        permit(!fixed || role==previous);
        string oid;
        if (oidcEnabled()) {
            require(!role.empty(),"Enter an approved PostgreSQL role");
            if (enabled || role!=previous) oid=checkRole(db,role,Json::array({role}));
        } else require(role.empty(),"Local users use device grants");
        db(R"(INSERT INTO oneqgis.account(realm,subject,label,role_name,role_id,enabled)
            VALUES($1,$2,$3,$4,nullif($5,'')::oid,$6)
            ON CONFLICT(realm,subject) DO UPDATE SET label=excluded.label,role_name=excluded.role_name,
                role_id=excluded.role_id,enabled=excluded.enabled)",{realm(),subject,label,fixed?"":role,fixed?"":oid,enabled?"true":"false"});
        revoke=!enabled || role!=previous;
        audit["role"]=role;
        audit["enabled"]=enabled;
    }
    if (revoke)
        db("UPDATE oneqgis.device SET revoked=true WHERE actor=$1 AND NOT revoked",{actor});
    db("SELECT pg_notify('oneqgis','admin')");
    return audit;
}

void configureIdentity() {
    if (issuer.empty() && client.empty() && rolesFile.empty() && secretFile.empty())
        return;
    https(issuer);
    require(!client.empty() && !rolesFile.empty() && issuer.find('?') == string::npos &&
            (" " + scope + " ").find(" openid ") != string::npos, "Incomplete OIDC configuration");
    if (!secretFile.empty())
        require(!trim(file(secretFile)).empty(), "Empty OIDC client secret");
    mappings = Json::parse(file(rolesFile));
    require(mappings.is_object(), "Invalid identity mapping");
    for (auto key : {"users", "groups"}) {
        if (!mappings.contains(key))
            mappings[key] = Json::object();
        require(mappings.at(key).is_object(), "Invalid role map");
        for (auto &value : mappings.at(key))
            require(value.is_string() && !value.get<string>().empty(), "Invalid mapped role");
    }
    if (!mappings.contains("combined"))
        mappings["combined"] = Json::array();
    require(mappings.at("combined").is_array(), "Invalid combined roles");
    std::set<Set> seen;
    for (auto &entry : mappings.at("combined"))
        require(!str(entry, "role").empty() && seen.insert(entry.at("members").get<Set>()).second,
                "Invalid or duplicate combined role");
    configHash = hash(Json::array({issuer, client, scope, groupsClaim, mappings, origin}).dump());
}

void checkIdentity(Transaction db, int64_t session) {
    auto row = db(R"(SELECT config_hash,role_name,role_id,membership,pending_until IS NULL
        FROM oneqgis.identity_session WHERE session_id=$1)", {to_string(session)});
    if (!oidcEnabled()) {
        verify(!row.size());
        return;
    }
    verify(row.size() && row.at() == configHash && row.at(0,4) == "t");
    auto role = row.at(0,1);
    permit(checkRole(db, role, Json::parse(row.at(0,3))) == row.at(0,2));
    db("SELECT set_config('oneqgis.mapped_role',$1,true)", {role});
}

Json beginSignIn() {
    permit(oidcEnabled());
    auto doc = discovery();
    auto state = randomValue(), verifier = randomValue(), nonce = randomValue();
    string challenge = encode64(unhex(hash(verifier)));
    auto url = str(doc, "authorization_endpoint");
    url += (url.find('?') != string::npos ? "&" : "?") + string("response_type=code&client_id=") + escape(client) +
           "&redirect_uri=" + escape(origin + "/signin") + "&scope=" + escape(scope) +
           "&state=" + state + "&nonce=" + nonce + "&code_challenge_method=S256&code_challenge=" + challenge;
    if ((" " + scope + " ").find(" offline_access ") != string::npos)
        url += "&prompt=consent";
    Session session;
    auto db = session.db();
    db("DELETE FROM oneqgis.signin WHERE expires_at<=now()");
    db("INSERT INTO oneqgis.signin(state_hash,challenge,nonce,config_hash) VALUES($1,$2,$3,$4)",
       {hash(state), challenge, nonce, configHash});
    session.commit();
    return {{"url", url}, {"state", state}, {"verifier", verifier}};
}

Json completeSignIn(const Json &body) {
    permit(oidcEnabled());
    string state = str(body,"state"), verifier = str(body,"verifier"), code = str(body,"code");
    verify(state.size()==43 && verifier.size()==43 && !code.empty() && code.size()<=4096 &&
           body.value("iss", issuer) == issuer);
    string nonce;
    {
        Session s;
        auto row = s.db()(R"(DELETE FROM oneqgis.signin WHERE state_hash=$1 AND challenge=$2
            AND config_hash=$3 AND expires_at>clock_timestamp() RETURNING nonce)",
            {hash(state), encode64(unhex(hash(verifier))), configHash});
        verify(row.size() == 1);
        nonce = row.at();
        s.commit(); // Consume before network I/O. Concurrent callbacks cannot both succeed.
    }
    auto doc = discovery();
    auto form = "grant_type=authorization_code&redirect_uri=" + escape(origin + "/signin") +
                "&code=" + escape(code) + "&code_verifier=" + escape(verifier);
    auto tokens = tokenRequest(doc,form);
    auto identity = claims(doc, str(tokens,"id_token"), nonce);
    auto actor = author(identity);
    auto handoff = randomValue();
    Session s;
    auto db = s.db();
    auto role = mappedRole(db, identity);
    db("DELETE FROM oneqgis.device WHERE id IN (SELECT session_id FROM oneqgis.identity_session "
       "WHERE pending_until<=now())");
    auto id = db(R"(INSERT INTO oneqgis.device(digest,actor,editable,expires_at)
        VALUES(decode($1,'hex'),$2,true,least(now()+interval '1 hour',to_timestamp($3::double precision)))
        RETURNING id)", {hash(handoff), actor, identity.at("exp").dump()}).at();
    db(R"(INSERT INTO oneqgis.identity_session(session_id,config_hash,role_name,role_id,membership,pending_until)
          VALUES ($1,$2,$3,$4,$5,now()+interval '90 seconds'))",
        {id, configHash, role.name, role.oid, role.members.dump()});
    db("DELETE FROM oneqgis.renewal WHERE deadline<=now()");
    if (tokens.contains("refresh_token")) {
        auto token = str(tokens,"refresh_token");
        verify(!token.empty() && token.size()<=32768);
        db("INSERT INTO oneqgis.renewal(session_id,key_hash,sealed,nonce) VALUES($1,$2,$3,$4)",
           {id,hash("pending:"+handoff),wrap(handoff,token,true),nonce});
    }
    s.commit();
    log("oidc.authenticated", {{"actor",actor},{"role",role.name},{"session",id}});
    return {{"code", "oq1." + handoff}, {"actor",actor}};
}

Json exchangeSignIn(const string &code) {
    permit(oidcEnabled());
    verify(code.starts_with("oq1.") && code.size()==47);
    auto token = randomValue();
    Session s;
    auto db = s.db();
    auto row = db(R"(UPDATE oneqgis.device d SET digest=decode($2,'hex')
        FROM oneqgis.identity_session i WHERE d.id=i.session_id AND d.digest=decode($1,'hex')
        AND NOT d.revoked AND d.expires_at>clock_timestamp() AND i.pending_until>clock_timestamp()
        RETURNING d.id,d.actor,d.expires_at)", {hash(code.substr(4)), hash(token)});
    verify(row.size()==1);
    db("UPDATE oneqgis.identity_session SET pending_until=NULL WHERE session_id=$1", {row.at()});
    checkIdentity(db, std::stoll(row.at()));
    Json reply={{"actor",row.at(0,1)}, {"expires",row.at(0,2)}, {"token",token}};
    auto pending = db("SELECT sealed FROM oneqgis.renewal WHERE session_id=$1",{row.at()});
    if (pending.size())
        rotate(db,row.at(),wrap(code.substr(4),pending.at(),false),reply);
    reply["remaining"]=std::max(0,std::stoi(db("SELECT floor(extract(epoch FROM expires_at-clock_timestamp()))::int FROM oneqgis.device WHERE id=$1",{row.at()}).at()));
    s.commit();
    log("session.issued", {{"actor",row.at(0,1)},{"session",row.at()}});
    return reply;
}

Json refreshSignIn(const string &secret) {
    permit(oidcEnabled());
    verify(secret.size()==43);
    string id, actor, nonce, sealed;
    auto digest = hash("renew:"+secret);
    {
        // Claim the grant without keeping a database connection during HTTPS.
        // A crashed worker's claim expires. Concurrent requests cannot both rotate.
        Session s;
        auto row = s.db()(R"(UPDATE oneqgis.renewal r SET busy_until=clock_timestamp()+interval '25 seconds'
            FROM oneqgis.device d JOIN oneqgis.identity_session i ON d.id=i.session_id
            WHERE r.session_id=d.id AND r.key_hash=$1 AND i.config_hash=$2
              AND i.pending_until IS NULL AND NOT d.revoked AND r.deadline>clock_timestamp()
              AND (r.busy_until IS NULL OR r.busy_until<clock_timestamp())
            RETURNING d.id,d.actor,r.nonce,r.sealed)", {digest,configHash});
        verify(row.size()==1);
        id=row.at();
        actor=row.at(0,1);
        nonce=row.at(0,2);
        sealed=row.at(0,3);
        s.commit();
    }
    try {
        auto prior = wrap(secret,sealed,false);
        auto doc = discovery();
        auto tokens = tokenRequest(doc,"grant_type=refresh_token&refresh_token="+escape(prior));
        verify(tokens.contains("id_token"));
        auto identity = claims(doc,str(tokens,"id_token"),nonce,true);
        verify(author(identity)==actor);
        auto next = randomValue();
        Session s;
        auto db = s.db();
        auto role = mappedRole(db,identity);
        auto row = db(R"(UPDATE oneqgis.device d SET digest=decode($2,'hex'),
            expires_at=least(r.deadline,now()+interval '1 hour',to_timestamp($3::double precision))
            FROM oneqgis.renewal r WHERE d.id=$1 AND r.session_id=d.id AND NOT d.revoked
              AND r.key_hash=$4 AND r.deadline>clock_timestamp()
            RETURNING d.expires_at)", {id,hash(next),identity.at("exp").dump(),digest});
        verify(row.size()==1);
        db("UPDATE oneqgis.identity_session SET role_name=$2,role_id=$3,membership=$4 WHERE session_id=$1",
           {id,role.name,role.oid,role.members.dump()});
        Json reply={{"actor",actor},{"token",next},{"expires",row.at()}};
        rotate(db,id,tokens.value("refresh_token",prior),reply);
        reply["remaining"]=std::max(0,std::stoi(db("SELECT floor(extract(epoch FROM expires_at-clock_timestamp()))::int FROM oneqgis.device WHERE id=$1",{id}).at()));
        s.commit();
        log("session.refreshed", {{"actor",actor},{"session",id},{"role",role.name}});
        return reply;
    } catch (const Busy &) {
        // Temporary issuer outage. Retain the grant for a bounded client retry.
        throw;
    } catch (...) {
        Session s;
        s.db()(R"(UPDATE oneqgis.device d SET revoked=true FROM oneqgis.renewal r
            WHERE r.session_id=d.id AND d.id=$1 AND r.key_hash=$2)", {id,digest});
        s.commit();
        log("session.refresh_denied", {{"actor",actor},{"session",id}},true);
        throw;
    }
}

} // namespace qc
