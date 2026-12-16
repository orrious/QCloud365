#include "provision.hpp"
#include <openssl/pem.h>
#include <openssl/rand.h>
#include <openssl/x509v3.h>
#include <unistd.h>

namespace qc {
string credentialBase(const Json &config) {
    return databaseFile + "." + hash(Json::array({config.at("host"),config.at("port"),
        config.at("database"),config.at("user"),config.at("auth")}).dump()).substr(0,32);
}

string randomSecret() {
    string bytes(32, '\0');
    if (RAND_bytes(reinterpret_cast<unsigned char *>(bytes.data()), bytes.size()) != 1)
        throw std::runtime_error("Random generator unavailable");
    return hex(bytes);
}

namespace {
using Key = std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)>;
using Cert = std::unique_ptr<X509, decltype(&X509_free)>;
void ok(bool success) {
    if (!success) throw std::runtime_error("Client credential generation failed");
}

Cert issue(const string &cn, EVP_PKEY *key, X509 *issuer, EVP_PKEY *signer) {
    Cert cert(X509_new(), X509_free);
    ok(cert && X509_set_version(cert.get(), 2) && X509_set_pubkey(cert.get(),key));
    std::unique_ptr<BIGNUM, decltype(&BN_free)> serial(BN_new(), BN_free);
    ok(serial && BN_rand(serial.get(), 128, BN_RAND_TOP_ONE, BN_RAND_BOTTOM_ANY) &&
       BN_to_ASN1_INTEGER(serial.get(), X509_get_serialNumber(cert.get())));
    auto subject = X509_get_subject_name(cert.get());
    ok(X509_NAME_add_entry_by_txt(subject, "CN", MBSTRING_ASC,
        reinterpret_cast<const unsigned char *>(cn.c_str()), -1, -1, 0));
    ok(X509_set_issuer_name(cert.get(),issuer ? X509_get_subject_name(issuer) : subject));
    ok(X509_gmtime_adj(X509_getm_notBefore(cert.get()), -300) &&
       X509_gmtime_adj(X509_getm_notAfter(cert.get()), (issuer ? 365L : 3650L)*86400));
    auto extension = [&](int id, const char *value) {
        std::unique_ptr<X509_EXTENSION, decltype(&X509_EXTENSION_free)> ext(
            X509V3_EXT_conf_nid(nullptr, nullptr, id, value), X509_EXTENSION_free);
        ok(ext && X509_add_ext(cert.get(),ext.get(),-1));
    };
    extension(NID_basic_constraints,issuer ? "critical,CA:FALSE" : "critical,CA:TRUE,pathlen:0");
    extension(NID_key_usage,issuer ? "critical,digitalSignature" : "critical,keyCertSign,cRLSign");
    if (issuer) extension(NID_ext_key_usage,"clientAuth");
    ok(X509_sign(cert.get(),signer,EVP_sha256()) > 0);
    return cert;
}

string pem(X509 *cert, EVP_PKEY *key = nullptr) {
    std::unique_ptr<BIO, decltype(&BIO_free)> bio(BIO_new(BIO_s_mem()),BIO_free);
    ok(bio && (cert ? PEM_write_bio_X509(bio.get(),cert) :
        PEM_write_bio_PrivateKey(bio.get(),key,nullptr,nullptr,0,nullptr,nullptr)));
    char *p = nullptr;
    auto size = BIO_get_mem_data(bio.get(),&p);
    ok(size > 0);
    return string(p,size);
}

} // namespace

// Publish a complete private bundle once. Retries and app restarts reuse the
// same identity. Neither the issuer key nor the client key goes to PostgreSQL.
void generate(const string &base, const string &role, const string &cluster) {
    Key caKey(EVP_EC_gen("prime256v1"),EVP_PKEY_free);
    Key clientKey(EVP_EC_gen("prime256v1"),EVP_PKEY_free);
    ok(caKey && clientKey);
    auto ca = issue("oneQGIS client CA " + randomSecret().substr(0,16),caKey.get(),nullptr,caKey.get());
    auto client = issue(role,clientKey.get(),ca.get(),caKey.get());
    string temp = base + ".tmp.XXXXXX";
    ok(mkdtemp(temp.data()) != nullptr);
    try {
        savePrivateBytes(temp+"/ca.crt",pem(ca.get()));
        savePrivateBytes(temp+"/ca.key",pem(nullptr,caKey.get()));
        savePrivateBytes(temp+"/client.crt",pem(client.get()));
        savePrivateBytes(temp+"/client.key",pem(nullptr,clientKey.get()));
        savePrivateBytes(temp+"/cluster",cluster);
        fs::rename(temp,base);
    } catch (...) {
        fs::remove_all(temp);
        throw;
    }
}

// A setup can resume after files were moved, changed or expired. Verify the
// saved identity before publishing public material or reloading PostgreSQL.
void validateBundle(const string &base, const string &role) {
    auto certificate = [&](const char *name) {
        std::unique_ptr<BIO,decltype(&BIO_free)> bio(BIO_new_file((base+name).c_str(),"r"),BIO_free);
        return Cert(bio ? PEM_read_bio_X509(bio.get(),nullptr,nullptr,nullptr) : nullptr,X509_free);
    };
    auto ca=certificate("/ca.crt"), client=certificate("/client.crt");
    std::unique_ptr<BIO,decltype(&BIO_free)> bio(BIO_new_file((base+"/client.key").c_str(),"r"),BIO_free);
    auto noPassword=[](char *,int,int,void *) { return 0; };
    Key key(bio ? PEM_read_bio_PrivateKey(bio.get(),nullptr,noPassword,nullptr) : nullptr,EVP_PKEY_free);
    char cn[65]={};
    require(ca && client && key && X509_check_ca(ca.get())>0 &&
            trim(file(base+"/ca.crt"))==trim(pem(ca.get())) &&
            X509_NAME_entry_count(X509_get_subject_name(client.get()))==1 &&
            X509_check_issued(ca.get(),client.get())==X509_V_OK &&
            X509_check_purpose(client.get(), X509_PURPOSE_SSL_CLIENT, 0)==1 &&
            X509_cmp_current_time(X509_get0_notBefore(ca.get()))<0 &&
            X509_cmp_current_time(X509_get0_notAfter(ca.get()))>0 &&
            X509_verify(client.get(),X509_get0_pubkey(ca.get()))==1 &&
            X509_check_private_key(client.get(),key.get())==1 &&
            X509_NAME_get_text_by_NID(X509_get_subject_name(client.get()),NID_commonName,cn,sizeof cn)==int(role.size()) &&
            role==cn && X509_cmp_current_time(X509_get0_notBefore(client.get()))<0 &&
            X509_cmp_current_time(X509_get0_notAfter(client.get()))>0,
            "The generated client identity is invalid or expired. Check the configuration volume.");
}

static string command(const string &hba, const string &include, const string &suffix) {
    // All substitutions are restricted to a safe path alphabet or generated hex.
    return "docker exec -i -u postgres postgis sh -se <<'ONEQGIS_HBA'\n"
        "file='" + hba + "'\n"
        "line=\"include " + include + "\"\n"
        "backup=\"$file.before-" + suffix + "\"\n"
        "test -f \"$file\" && test ! -L \"$file\" || exit 1\n"
        "if [ \"$(head -n 1 \"$file\")\" = \"$line\" ]; then exit 0; fi\n"
        "umask 077\n"
        "if [ ! -e \"$backup\" ]; then (set -C; cat \"$file\" > \"$backup\"); fi\n"
        "cmp -s \"$file\" \"$backup\" || { echo 'Backup differs. Review pg_hba.conf.'; exit 1; }\n"
        "tmp=$(mktemp \"$file.XXXXXX\")\n"
        "trap 'rm -f \"$tmp\"' EXIT\n"
        "cp -p \"$file\" \"$tmp\"\n"
        "{ printf '%s\\n' \"$line\"; cat \"$backup\"; } > \"$tmp\"\n"
        "cmp -s \"$file\" \"$backup\"\n"
        "mv \"$tmp\" \"$file\"\n"
        "echo \"Backup saved at $backup. Return to oneQGIS to verify and reload.\"\n"
        "ONEQGIS_HBA";
}

// Only fixed, fingerprinted names in PGDATA. Never overwrite a different file,
// even on retry after a failed setup. PostgreSQL file writes are not transactional.
void publish(Transaction db, const string &name, const string &contents) {
    if (db("SELECT pg_catalog.pg_stat_file($1,true) IS NULL",{name}).at()=="t") {
        auto id = db("SELECT pg_catalog.lo_from_bytea(0,convert_to($1,'UTF8'))",{contents}).at();
        db("SELECT pg_catalog.lo_export($1::oid,$2)",{id,name});
        db("SELECT pg_catalog.lo_unlink($1::oid)",{id});
    }
    require(db("SELECT pg_catalog.pg_read_file($1,0,65536)=$2",{name,contents}).at()=="t",
            "The staged PostgreSQL file has changed. Have your DBA review it.");
}

Json managedCertificate(PGconn *server, const Json &runtime, bool exists, bool apply, Strings &issues) {
    string role = str(runtime,"user"), name = str(runtime,"database"), base = credentialBase(runtime);
    static const std::regex identifier("[a-zA-Z_][a-zA-Z0-9_-]{0,62}");
    if (!std::regex_match(name,identifier) || !std::regex_match(role,identifier) || role.starts_with("pg_"))
        issues.push_back("For generated certificates use simple database and login names with letters, digits, underscores or hyphens.");
    if (!issues.empty()) return {};
    sql(server, "BEGIN; SET LOCAL search_path=pg_catalog");
    Transaction db(reinterpret_cast<uintptr_t>(server));
    auto meta = db("SELECT current_setting('data_directory'), current_setting('hba_file'), "
                   "current_setting('ssl_ca_file'), system_identifier FROM pg_control_system()");
    string data = meta.at(), hba = meta.at(0,1), active = meta.at(0,2), cluster = meta.at(0,3);
    static const std::regex path("/[A-Za-z0-9_./-]+");
    if (!std::regex_match(data,path) || !std::regex_match(hba,path))
        issues.push_back("Use mounted certificates for this server's custom PostgreSQL paths.");
    const bool staged = fs::exists(base);
    if (staged && file(base+"/cluster")!=cluster)
        issues.push_back("This setup belongs to a different PostgreSQL cluster.");
    if (exists && !staged)
        issues.push_back("Choose a new login for generated certificates or use a mounted certificate for the existing role.");
    string ca = staged ? file(base+"/ca.crt") : "";
    if (exists && staged && db("SELECT coalesce(shobj_description(oid,'pg_authid'),'')=$2 FROM pg_roles WHERE rolname=$1",
                               {role,"oneQGIS "+hash(ca)}).at()!="t")
        issues.push_back("A different login now uses this name. Choose a new login.");
    string prefix = "oneqgis-" + hash(ca).substr(0,32);
    if ((!active.empty() && (!staged || active!=prefix+".crt")) ||
        db("SELECT 1 FROM pg_file_settings WHERE name='ssl_ca_file' AND applied AND setting<>'' AND setting<>$1",
           {staged ? prefix+".crt" : ""}).size())
        issues.push_back("PostgreSQL already has a client CA. Use a mounted certificate from that CA or choose password authentication.");
    if (db("SELECT 1 FROM pg_hba_file_rules WHERE error IS NOT NULL").size() ||
        db("SELECT 1 FROM pg_file_settings WHERE error IS NOT NULL").size())
        issues.push_back("Resolve pending PostgreSQL configuration errors before provisioning certificates.");
    if (!apply || !issues.empty()) {
        sql(server,"COMMIT");
        return {};
    }
    if (!staged) {
        generate(base,role,cluster);
        ca = file(base+"/ca.crt");
        prefix = "oneqgis-"+hash(ca).substr(0,32);
    }
    validateBundle(base,role);
    const string include = data+"/"+prefix+".conf";
    const string rules = "local all \"" + role + "\" reject\n"
                         "hostssl \"" + name + "\" \"" + role + "\" all cert\n"
                         "host all \"" + role + "\" all reject\n";
    publish(db,prefix+".crt",ca);
    publish(db,prefix+".conf",rules);
    auto ready = db("SELECT count(*)=3 AND min(rule_number)=1 AND max(rule_number)=3 "
                    "FROM pg_hba_file_rules WHERE file_name=$1 AND error IS NULL",{include}).at()=="t";
    sql(server,"COMMIT");
    if (!ready) {
        log("database.certificate_staged",{{"role",role}});
        return {{"command",command(hba,include,prefix)}, {"backup",hba+".before-"+prefix}};
    }
    // Only point to the staged CA once the administrator has installed the
    // include. Refuse other client trust settings instead of merging them.
    auto before = Rows(PQexec(server,"SELECT pg_conf_load_time()")).at();
    if (active.empty()) sql(server,"ALTER SYSTEM SET ssl_ca_file = '"+prefix+".crt'");
    try {
        require(Rows(PQexec(server,"SELECT pg_reload_conf()")).at()=="t", "PostgreSQL rejected the reload request.");
        for(int attempt=0; attempt<40; ++attempt) {
            std::this_thread::sleep_for(50ms);
            auto loaded=Rows(PQexec(server,"SELECT pg_conf_load_time(),current_setting('ssl_ca_file')"));
            if (loaded.at()!=before && loaded.at(0,1)==prefix+".crt") return {};
        }
        throw std::invalid_argument("PostgreSQL did not load the client CA. Check the server log and HBA backup.");
    } catch (...) {
        if (active.empty()) {
            sql(server,"ALTER SYSTEM RESET ssl_ca_file");
            sql(server,"SELECT pg_reload_conf()");
        }
        throw;
    }
}
} // namespace qc
