#include "provision.hpp"
#include <arpa/inet.h>
#include <curl/curl.h>
#include <fcntl.h>
#include <openssl/ssl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace qc {
namespace {
// PostgreSQL 18, self-managed clusters. Plans contain only inspected public
// metadata and hashes. Never serialize a request body or a database password.
const string inspection=R"(SELECT version(), current_user, system_user, pg_postmaster_start_time();
SELECT system_identifier FROM pg_control_system();
SELECT name,setting,source,sourcefile,sourceline,pending_restart FROM pg_settings
 WHERE name IN ('data_directory','hba_file','config_file','ssl','ssl_ca_file',
                'ssl_cert_file','ssl_key_file','allow_alter_system');
SELECT sourcefile,sourceline,name,setting,applied,error FROM pg_file_settings
 WHERE name IN ('hba_file','ssl_ca_file') OR error IS NOT NULL;
SELECT rule_number,file_name,line_number,type,database,user_name,address,auth_method,error
 FROM pg_hba_file_rules ORDER BY rule_number NULLS LAST;)";
const string proof=R"(SHOW hba_file;
SHOW ssl_ca_file;
SELECT pg_postmaster_start_time(),system_identifier FROM pg_control_system();
SELECT name,setting,pending_restart FROM pg_settings WHERE name IN ('hba_file','ssl_ca_file');
SELECT rule_number,file_name,auth_method,error FROM pg_hba_file_rules ORDER BY rule_number NULLS LAST;)";
const string identity=R"(SELECT current_user,session_user,system_user,ssl,client_dn FROM pg_stat_ssl WHERE pid=pg_backend_pid())";

string literal(const string &v) { return "'"+replace(v,"'","''")+"'"; }
string ident(const string &v) { return "\""+replace(v,"\"","\"\"")+"\""; }
string checkedPath(string path) {
    require(path.size()<950 && std::regex_match(path,std::regex("/[A-Za-z0-9_ ./:+-]+")) &&
            fs::path(path).lexically_normal().string()==path && !path.ends_with("/"),
            "Use an absolute PostgreSQL server path without traversal, quotes or special characters.");
    return path;
}
bool safeName(const string &name) {
    static const Set reserved={"all","sameuser","samerole","samegroup","replication","postgres","public",
                               "current_user","session_user","current_role","user","none"};
    string lower=name;
    std::transform(lower.begin(),lower.end(),lower.begin(),::tolower);
    return std::regex_match(name,std::regex("[A-Za-z_][A-Za-z0-9_-]{0,62}")) &&
           !lower.starts_with("pg_") && !reserved.contains(lower);
}
string network(const string &cidr) {
    auto slash=cidr.find('/');
    unsigned char addr[16]{};
    int bits=cidr.find(':')==string::npos ? 32 : 128;
    require(cidr.size()<55 && slash!=string::npos &&
            std::regex_match(cidr,std::regex("[a-fA-F0-9:.]+/[0-9]{1,3}")) &&
            inet_pton(bits==32 ? AF_INET : AF_INET6,cidr.substr(0,slash).c_str(),addr)==1,
            "Enter an IPv4 or IPv6 source network in CIDR notation.");
    int prefix=std::stoi(cidr.substr(slash+1));
    require(prefix>0 && prefix<=bits,"Choose a specific source network.");
    for(int i=prefix;i<bits;++i)
        require(!(addr[i/8]&(128>>(i%8))),"Use the network address for the chosen CIDR prefix.");
    return cidr.substr(0,slash)+"/"+to_string(prefix);
}
string fingerprint(PGconn *c) {
    auto ssl=static_cast<SSL *>(PQgetssl(c));
    auto cert=ssl ? SSL_get0_peer_certificate(ssl) : nullptr;
    unsigned char bytes[EVP_MAX_MD_SIZE]; unsigned len=0;
    require(cert && X509_digest(cert,EVP_sha256(),bytes,&len)==1,"Cannot verify the PostgreSQL server certificate.");
    return hex({reinterpret_cast<char *>(bytes),len});
}

struct Server {
    Connection conn;
    explicit Server(const SetupConnection &open):conn(open()) {
        query("SET search_path=pg_catalog");
        require(query("SELECT current_setting('server_version_num')::int BETWEEN 180000 AND 189999 "
                      "AND NOT pg_is_in_recovery() AND NOT current_setting('transaction_read_only')::bool "
                      "AND current_setting('allow_alter_system')::bool AND rolsuper "
                      "FROM pg_roles WHERE rolname=current_user").at()=="t",
                "Staged HBA requires a writable, self-managed PostgreSQL 18 cluster with ALTER SYSTEM enabled and a setup superuser.");
        require(query("SELECT pg_try_advisory_lock(186970,365)").at()=="t","Another installer is preparing this cluster.");
    }
    Rows query(const string &q, const Strings &args={}) {
        std::vector<const char *> values;
        for(auto &v:args) values.push_back(v.c_str());
        return Rows(PQexecParams(conn.get(),q.c_str(),values.size(),nullptr,values.data(),nullptr,nullptr,0));
    }
    string digest(const string &path) {
        return query("SELECT coalesce(encode(sha256(pg_read_binary_file($1,0,16777217,true)),'hex'),'')",{path}).at();
    }
    Json snapshot(const string &pendingHba="",const string &restoreHba="") {
        auto meta=query("SELECT system_identifier, extract(epoch FROM pg_postmaster_start_time()), "
                        "current_setting('data_directory'),current_setting('hba_file'),current_setting('ssl_ca_file'),"
                        "current_setting('ssl_cert_file'),current_setting('config_file'),host(inet_client_addr()), "
                        "current_setting('ssl_key_file') FROM pg_control_system()");
        auto data=checkedPath(meta.at(0,2)), hba=checkedPath(meta.at(0,3));
        Json s={{"cluster",meta.at()},{"started",meta.at(0,1)},{"data",data},{"hba",hba},{"ca",meta.at(0,4)},
                {"cert",meta.at(0,5)},{"config",checkedPath(meta.at(0,6))},{"peer",meta.at(0,7)},
                {"serverKey",meta.at(0,8)},{"tls",fingerprint(conn.get())}};
        // PostgreSQL 18 normalizes hba_file to an absolute path with source
        // "override" even for the default. Check startup arguments in place.
        // Never fetch postmaster.opts contents into the app or support logs.
        require(query("SELECT coalesce(pg_read_file('postmaster.opts',0,1048576,true) "
                      "!~* '(hba[-_]file|ssl[-_]ca[-_]file)[[:space:]]*=',false)").at()=="t" &&
                !query("SELECT 1 FROM pg_settings WHERE name IN ('ssl_ca_file','hba_file') "
                       "AND source NOT IN ('default','configuration file','override')").size(),
                "An external startup override controls the HBA or client CA. Resolve it with the DBA first.");
        // An absolute HBA change reports an unapplied setting until restart.
        // Allow only our reviewed override in the auto file. The caller also
        // checks the pending flag, the active path and the exact override.
        require(!query("SELECT 1 FROM pg_file_settings WHERE error IS NOT NULL AND NOT coalesce("
                       "name='hba_file' AND sourcefile=$1 AND setting IN ($2,$3) AND setting<>'' AND NOT applied,false)",
                       {data+"/postgresql.auto.conf",pendingHba,restoreHba}).size() &&
                !query("SELECT 1 FROM pg_hba_file_rules WHERE error IS NOT NULL").size(),
                "Resolve PostgreSQL configuration errors before using staged HBA.");
        s["pending"]=query("SELECT pending_restart FROM pg_settings WHERE name='hba_file'").at()=="t";
        require(!query("SELECT 1 FROM pg_settings WHERE name='ssl_ca_file' AND pending_restart").size(),
                "Resolve the pending client CA setting before continuing.");
        s["prior"]=Json::object();
        auto entries=query("SELECT name,setting FROM pg_file_settings WHERE sourcefile=$1 "
                           "AND name IN ('hba_file','ssl_ca_file') ORDER BY seqno",{data+"/postgresql.auto.conf"});
        for(int i=0;i<entries.size();++i) s["prior"][entries.at(i,0)]=entries.at(i,1);
        s["sources"]=Json::object();
        auto sources=query("SELECT name,source,sourcefile,sourceline FROM pg_settings WHERE name IN ('hba_file','ssl_ca_file')");
        for(int i=0;i<sources.size();++i)
            s["sources"][sources.at(i,0)]={sources.at(i,1),sources.at(i,2),sources.at(i,3)};
        s["otherSettings"]=query("SELECT encode(sha256(convert_to(coalesce(jsonb_agg(jsonb_build_array(sourcefile,name,setting) "
            "ORDER BY seqno)::text,''),'UTF8')),'hex') FROM pg_file_settings WHERE name NOT IN ('hba_file','ssl_ca_file')").at();
        return s;
    }
    string rulesHash(const string &hba) {
        return query("SELECT encode(sha256(convert_to(coalesce(jsonb_agg(to_jsonb(r)-'rule_number' ORDER BY rule_number)::text,''),"
                     "'UTF8')),'hex') FROM pg_hba_file_rules r WHERE file_name=$1",{hba}).at();
    }
};

void checkpoint(const string &path, Json &plan, int step, const string &phase) {
    plan["step"]=step;
    plan["phase"]=phase;
    auto tmp=path+"."+randomSecret();
    savePrivateBytes(tmp,plan.dump());
    fs::rename(tmp,path);
    int fd=open(fs::path(path).parent_path().c_str(),O_RDONLY|O_DIRECTORY);
    if(fd<0) throw std::runtime_error("Plan volume unavailable");
    bool synced=fsync(fd)==0;
    close(fd);
    require(synced,"Cannot persist the recovery checkpoint.");
    log("database.hba_checkpoint",{{"stage",step},{"phase",phase}});
}
string setting(const string &name,const string &value) {
    return "ALTER SYSTEM SET "+name+" = "+literal(checkedPath(value))+";";
}
string undo(const Json &plan) {
    string sql;
    auto &prior=plan.at("original").at("prior");
    for(string name:{"hba_file","ssl_ca_file"}) {
        if(prior.contains(name)) sql+="ALTER SYSTEM SET "+name+" = "+literal(str(prior,name.c_str()))+";\n";
        else sql+="ALTER SYSTEM RESET "+name+";\n";
    }
    return "-- After confirming this is the staged role, disable its login before reverting.\nALTER ROLE "+
           ident(str(plan,"role"))+" NOLOGIN;\n"+sql+"SELECT pg_reload_conf();";
}
string restartCommand(const Json &plan) {
    auto platform=str(plan,"platform"), instance=plan.value("instance","");
    if(platform=="docker") return "docker restart "+instance;
    if(platform=="systemd") return "sudo systemctl restart "+instance;
    return "Ask the DBA to restart the identified cluster through the approved control interface.";
}
string recovery(const Json &p) {
    const auto &o=p.at("original");
    return "oneQGIS PostgreSQL recovery\nCluster "+str(o,"cluster")+"  Start time (epoch) "+str(o,"started")+
        "\nData directory "+str(o,"data")+"\nConfiguration "+str(o,"config")+"\nStartup overrides "+str(o,"data")+
        "/postgresql.auto.conf\nOriginal HBA "+str(o,"hba")+"\nSHA-256 "+str(o,"hbaHash")+
        "\nConfig SHA-256 "+str(o,"configHash")+"\nStartup overrides SHA-256 "+str(o,"autoHash")+
        "\nOriginal client CA ["+str(o,"ca")+"]\nOriginal sources "+o.at("sources").dump()+
        "\nOriginal overrides "+o.at("prior").dump()+"\nServer TLS SHA-256 "+str(o,"tls")+
        "\nProtected backup "+str(p,"backup")+"\nIndependent recovery access "+str(p,"platform")+" "+p.value("instance","")+
        "\nStaged files "+p.value("paths",Json::object()).dump()+
        "\n\nIf SQL is available, review current overrides and restore only this switch in separate statements.\n"+undo(p)+
        "\nCheck pending_restart. If the wrapper was active, schedule a restart. All clients will disconnect.\n"+
        restartCommand(p)+"\n\nIf SQL is unavailable, stop automated restarts, retain the first error and verify cluster identity. "
        "Use the independent DBA console. With PostgreSQL stopped, back up the failed configuration. "
        "Restore only the two recorded postgresql.auto.conf entries from the protected backup. Remove a key only if originally absent. "
        "Preserve unrelated edits, permissions, owner and security labels. Ensure the original HBA and TLS files are readable. "
        "Start normally and verify the effective settings, original rule order, fresh setup and representative application logins. "
        "Keep referenced files. Never drop roles, databases or data during recovery.\n"+proof;
}


Json initial(Server &s,Json o,const Json &body,const Json &runtime) {
    auto name=str(runtime,"database"), role=str(runtime,"user");
    require(safeName(role) && safeName(name),"Choose unambiguous, non-reserved database and role names.");
    auto hba=str(o,"hba");
    require(o.at("ca")=="" && !o.at("pending").get<bool>() &&
            !s.query("SELECT 1 FROM pg_file_settings WHERE (name='ssl_ca_file' AND setting<>'') OR "
                     "(name='hba_file' AND setting<>$1)",{hba}).size(),
            "Existing client CA, conflicting overrides or a pending HBA restart. Ask the DBA to review the configuration.");
    require(!s.query("SELECT 1 FROM pg_hba_file_rules WHERE file_name<>$1",{hba}).size() &&
            s.query("SELECT pg_read_file($1) !~ $2 AND (pg_stat_file($1)).size<16777216",
                    {hba,"(?im)^[[:blank:]]*include"}).at()=="t",
            "The original HBA contains includes or is too large. Use a DBA-managed configuration.");
    require(!s.query("SELECT 1 FROM pg_roles WHERE rolname=$1",{role}).size(),"Choose an unused dedicated runtime role.");
    auto platform=body.value("platform",""), instance=body.value("instance","");
    require(platform=="docker" || platform=="systemd" || platform=="dba",
            "Choose a self-managed platform. Hosted services with restricted server files cannot use staged HBA.");
    if(platform=="dba") instance="";
    else require(std::regex_match(instance,std::regex("[a-zA-Z0-9][a-zA-Z0-9_.@-]{0,126}")),
                 "Enter the exact instance or unit name without shell characters.");
    auto backup=checkedPath(body.value("backup",""));
    auto peer=str(o,"peer");
    string cidr=body.value("cidr","");
    if(cidr.empty()) cidr=peer+(peer.find(':')==string::npos?"/32":"/128");
    cidr=network(cidr);
    require(s.query("SELECT $1::inet <<= $2::cidr",{peer,cidr}).at()=="t","The CIDR must include the address PostgreSQL sees.");
    o["hbaHash"]=s.digest(hba);
    o["rulesHash"]=s.rulesHash(hba);
    o["configHash"]=s.digest(str(o,"config"));
    o["autoHash"]=s.digest(str(o,"data")+"/postgresql.auto.conf");
    auto directory=str(o,"data");
    if(body.value("usePki",false))
        directory=checkedPath(fs::path(checkedPath(str(o,"cert"))).parent_path().string());
    auto db=s.query("SELECT oid FROM pg_database WHERE datname=$1",{name});
    Json p={{"original",o},{"database",name},{"role",role},{"platform",platform},{"instance",instance},
            {"cidr",cidr},{"backup",backup},{"caDir",directory},{"dbOid",db.size()?db.at():""},
            {"maintenance",body.at("maintenance")},{"step",1},{"phase","review"}};
    p["id"]=hash(p.dump()).substr(0,32);
    return p;
}

void sameCluster(Server &s,const Json &p,const Json &now,bool recoveryMode=false) {
    auto &o=p.at("original");
    for(auto key:{"cluster","data","config","cert","serverKey","tls"})
        require(o.at(key)==now.at(key),"Cluster identity, server certificate or configuration path changed. Stop and review the recovery sheet.");
    if(recoveryMode) return;
    require(o.at("otherSettings")==now.at("otherSettings") &&
            s.digest(str(o,"config"))==str(o,"configHash") &&
            s.digest(str(o,"hba"))==str(o,"hbaHash") && s.rulesHash(str(o,"hba"))==str(o,"rulesHash"),
            "Original HBA, rule ordering or other server settings changed. Review the plan with the DBA.");
    require(s.query("SELECT $1::inet <<= $2::cidr",{str(now,"peer"),str(p,"cidr")}).at()=="t",
            "The new connection is outside the reviewed CIDR. Recheck the PostgreSQL network.");
    if(p.at("step").get<int>()<=3)
        require(o.at("prior")==now.at("prior") && o.at("sources")==now.at("sources") &&
                o.at("started")==now.at("started") && o.at("ca")==now.at("ca") && o.at("hba")==now.at("hba") &&
                o.at("autoHash")==s.digest(str(o,"data")+"/postgresql.auto.conf") && now.at("pending")==false,
                "Configuration or restart time changed. Inspect the cluster again.");
}
bool managerReady(const Json &p) {
    struct stat info{};
    auto path=env("ONEQGIS_RECOVERY_SOCKET");
    return env("ONEQGIS_RECOVERY_CLUSTER")==str(p.at("original"),"cluster") && path.starts_with("/") &&
           stat(path.c_str(),&info)==0 && S_ISSOCK(info.st_mode);
}
// A separately deployed supervisor authenticates the local peer and enforces
// cluster scope and idempotency. Never expose arbitrary commands or Docker APIs.
void manage(const Json &p,const string &operation) {
    require(managerReady(p),"No authorized management socket is configured for this cluster.");
    auto payload=Json{{"operation",operation},{"cluster",p.at("original").at("cluster")},
                      {"plan",p.at("id")},{"started",p.at("original").at("started")},
                      {"paths",p.at("paths")},{"originalHba",p.at("original").at("hba")}}.dump();
    auto socket=env("ONEQGIS_RECOVERY_SOCKET");
    std::unique_ptr<CURL,decltype(&curl_easy_cleanup)> c(curl_easy_init(),curl_easy_cleanup);
    require(bool(c),"Management connection unavailable.");
    curl_easy_setopt(c.get(),CURLOPT_UNIX_SOCKET_PATH,socket.c_str());
    curl_easy_setopt(c.get(),CURLOPT_URL,"http://localhost/v1/postgresql");
    curl_easy_setopt(c.get(),CURLOPT_PROXY,"");
    curl_easy_setopt(c.get(),CURLOPT_TIMEOUT,5L);
    curl_easy_setopt(c.get(),CURLOPT_POSTFIELDS,payload.c_str());
    curl_easy_setopt(c.get(),CURLOPT_WRITEFUNCTION,+[](char *,size_t size,size_t count,void *) { return size*count; });
    std::unique_ptr<curl_slist,decltype(&curl_slist_free_all)> headers(
        curl_slist_append(nullptr,"Content-Type: application/json"),curl_slist_free_all);
    curl_easy_setopt(c.get(),CURLOPT_HTTPHEADER,headers.get());
    auto result=curl_easy_perform(c.get());
    long status=0;
    curl_easy_getinfo(c.get(),CURLINFO_RESPONSE_CODE,&status);
    require(result==CURLE_OK && status==202,"Management action unconfirmed. Check the supervisor before retrying.");
}

Files stagedFiles(const Json &p,const string &base) {
    auto &paths=p.at("paths");
    string role=ident(str(p,"role")), name=ident(str(p,"database"));
    return {{str(paths,"ca"),file(base+"/ca.crt")},
            {str(paths,"rules"),"local all "+role+" reject\nhostssl "+name+" "+role+" "+str(p,"cidr")+
                " cert\nhost all "+role+" all reject\n"},
            {str(paths,"wrapper"),"include "+ident(str(paths,"rules"))+"\ninclude "+ident(str(p.at("original"),"hba"))+"\n"}};
}
string roleSQL(const Json &p) {
    auto role=ident(str(p,"role"));
    string sql;
    if(p.at("dbOid")=="") sql+="CREATE DATABASE "+ident(str(p,"database"))+";\n";
    return sql+"BEGIN;\nCREATE ROLE "+role+" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD NULL;\n"
        "COMMENT ON ROLE "+role+" IS "+literal("oneQGIS staged "+str(p,"id"))+";\nCOMMIT;";
}

void checkRole(Server &s,const Json &p,bool allowLogin) {
    auto r=s.query("SELECT oid,rolcanlogin FROM pg_authid a WHERE rolname=$1 AND rolpassword IS NULL "
                   "AND shobj_description(oid,'pg_authid')=$2 AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls OR rolreplication) "
                   "AND NOT EXISTS(SELECT FROM pg_auth_members WHERE member=a.oid OR roleid=a.oid)",
                   {str(p,"role"),"oneQGIS staged "+str(p,"id")});
    require(r.size() && (allowLogin || r.at(0,1)=="f") && (!p.contains("roleOid") || p.at("roleOid")==r.at()),
            "Expected the dedicated passwordless staged role. Check its identity, privileges and login state.");
    auto d=s.query("SELECT oid FROM pg_database WHERE datname=$1",{str(p,"database")});
    require(d.size() && (p.at("dbOid")=="" || p.at("dbOid")==d.at()),"The reviewed database is missing or changed.");
}

string stageSQL(const Files &files) {
    string result="-- psql on the reviewed cluster. Public material only.\n\\set ON_ERROR_STOP on\nBEGIN;\nSELECT pg_advisory_xact_lock(186970,365);\n";
    for(auto &[path,contents]:files) {
        result+="-- SHA-256 "+hash(contents)+"\nDO $stage$\nDECLARE f text := "+literal(path)+"; obj oid;\nBEGIN\n"
            " IF pg_stat_file(f,true) IS NULL THEN\n  obj := lo_from_bytea(0,decode('"+hex(contents)+"','hex'));\n"
            "  PERFORM lo_export(obj,f);\n  PERFORM lo_unlink(obj);\n END IF;\n"
            " IF encode(sha256(pg_read_binary_file(f)),'hex') <> '"+hash(contents)+"' THEN RAISE EXCEPTION 'File mismatch'; END IF;\n"
            "END $stage$;\n";
    }
    return result+"COMMIT;";
}
void checkFiles(Server &s,const Json &p,const string &base) {
    validateBundle(base,str(p,"role"));
    for(auto &[path,contents]:stagedFiles(p,base))
        require(hash(contents)==str(p.at("hashes"),path.c_str()) && s.digest(path)==hash(contents),
                "A staged file is missing or changed. Do not restart PostgreSQL.");
}
void verifyStartup(Server &s,const Json &p,const Json &now) {
    auto &paths=p.at("paths");
    require(now.at("started")!=p.at("restartFrom") && now.at("hba")==paths.at("wrapper") &&
            now.at("ca")==paths.at("ca") && now.at("pending")==false,
            "The intended restart is not verified. Check the cluster start time, active paths and pending restart flags.");
    auto rules=s.query("SELECT count(*)=3 AND min(rule_number)=1 AND max(rule_number)=3 AND "
        "array_agg(auth_method ORDER BY rule_number)=ARRAY['reject','cert','reject'] "
        "FROM pg_hba_file_rules WHERE file_name=$1",{str(paths,"rules")});
    require(rules.at()=="t" && !s.query("SELECT 1 FROM pg_hba_file_rules WHERE file_name NOT IN ($1,$2)",
            {str(paths,"rules"),str(p.at("original"),"hba")}).size(),
            "PostgreSQL did not load the expected three leading rules and original HBA.");
}



void mountIdentity(const string &base,const string &role,const string &cluster) {
    const auto path=fs::path(env("PGSSLCERT","/run/oneqgis/postgis/client.crt"));
    auto tmp=base+".import."+randomSecret();
    require(mkdir(tmp.c_str(),0700)==0,"The private configuration volume is unavailable.");
    try {
        savePrivateBytes(tmp+"/client.crt",file(path.string()));
        savePrivateBytes(tmp+"/client.key",file(env("PGSSLKEY","/run/oneqgis/postgis/client.key")));
        savePrivateBytes(tmp+"/ca.crt",file((path.parent_path()/"client-ca.crt").string()));
        savePrivateBytes(tmp+"/cluster",cluster);
        validateBundle(tmp,role);
        fs::rename(tmp,base);
    } catch (...) {
        fs::remove_all(tmp);
        throw;
    }
}
Json view(const Json &p,const string &base,bool recovering=false) {
    int n=recovering?7:p.at("step").get<int>();
    const auto &o=p.at("original");
    string title,commands,detail,blocked;
    auto role=str(p,"role");
    if(n==1) {
        title="Inspect the cluster";
        commands=inspection;
        detail="Read-only inspection complete. Confirm the cluster, protected backup, exclusive file access, independent recovery access and maintenance window. A restart disconnects every client.";
    } else if(n==2) {
        title="Prepare a dedicated identity";
        commands="Local certificate instructions\nUse a dedicated CA and a one-year TLS client certificate with CN="+role+
            ". Mount client-ca.crt, client.crt and client.key in the configured PostgreSQL client directory. Keep the signing key offline. Restrict the client key to the app user.\n\nSQL with the setup login\n"+roleSQL(p);
        detail="Automatic setup generates the CA and client keys locally. The new database commits separately. The dedicated role stays disabled until the new rules are active.";
    } else if(n==3) {
        validateBundle(base,role);
        title="Stage the public CA, rules and wrapper";
        commands=stageSQL(stagedFiles(p,base));
        detail="Only use controlled persistent directories. The original HBA stays intact. File writes survive SQL rollback.";
    } else if(n==4) {
        title="Change the cluster startup settings";
        commands=setting("ssl_ca_file",str(p.at("paths"),"ca"))+"\n"+setting("hba_file",str(p.at("paths"),"wrapper"))+"\nSELECT pg_reload_conf();";
        detail="Download the recovery sheet first. Run each SQL statement separately. Reload can activate other pending edits. PostgreSQL cannot prevalidate an inactive HBA. A startup failure requires independent recovery.";
    } else if(n==5) {
        title="Restart PostgreSQL";
        commands=restartCommand(p);
        detail="Host or provider action. Restart only during the approved outage. All clients disconnect. Wait for PostgreSQL to return, then check again.";
        if(!managerReady(p) || p.at("phase")=="restart_requested")
            blocked="A restart needs an independently authorized supervisor. SQL can only verify the result. Never retry an unconfirmed restart automatically.";
    } else if(n==6) {
        title="Verify authentication and finish";
        commands=proof+"\nALTER ROLE "+ident(role)+" LOGIN;\nGRANT CONNECT ON DATABASE "+ident(str(p,"database"))+
            " TO "+ident(role)+";\n-- Fresh runtime connection with verify-full and certificate authentication\n"+identity+";\nLISTEN oneqgis;";
        detail="Verify two fresh certificate connections and a listener. Finish installs PostGIS, notifications and oneQGIS schemas. The setup login and server certificate are checked. Other customer accounts and negative login cases remain untested here. Test representative clients independently.";
    } else {
        title="Recover the original configuration";
        detail=p.at("phase")=="restore_restart_required" ?
            "Startup overrides restored. Arrange a controlled restart, then verify recovery. This disconnects all clients." :
            "Review the original overrides and current files before restoring. If SQL is unavailable use the independent recovery instructions. A restart may be required.";
        commands=recovery(p);
        if(!p.contains("paths")) blocked="No startup changes have been staged.";
    }
    Json result={{"step",n},{"title",title},{"detail",detail},{"commands",commands},{"blocked",blocked},
        {"token",hash(p.dump()+(recovering?"restore":"next"))},{"sheet",recovery(p)},
        {"manager",managerReady(p)},{"phase",p.at("phase")},
        {"summary","Cluster "+str(o,"cluster")+" · "+str(p,"database")+" · "+role+" · "+str(p,"cidr")+
            (p.at("dbOid")==""?"\nCreate the database":"\nUse the reviewed database")+
            "\nPublic CA directory "+str(p,"caDir")+
            "\nServer sees "+str(o,"peer")+"\nOriginal HBA "+str(o,"hba")+"\nOriginal client CA [empty]\nBackup "+str(p,"backup")+
            "\nRestart via "+str(p,"platform")+" "+p.value("instance","")+"\nDowntime lasts until PostgreSQL restarts and clients reconnect."}};
    if(p.contains("paths")) for(auto &[key,value]:p.at("paths").items())
        result["summary"]=str(result,"summary")+"\n"+key+" "+value.get<string>()+"\nSHA-256 "+str(p.at("hashes"),value.get<string>().c_str());
    return {{"staged",result}};
}

void checkOverrides(const Json &p,const Json &now) {
    const auto &before=p.at("original").at("prior"), &after=now.at("prior");
    for(string key:{"hba_file","ssl_ca_file"}) {
        auto desired=p.at("paths").at(key=="hba_file"?"wrapper":"ca");
        require((before.contains(key)==after.contains(key) && (!before.contains(key)||before.at(key)==after.at(key))) ||
                (after.contains(key) && after.at(key)==desired),
                "An administrator changed a startup override. Stop and compare the recovery sheet.");
    }
    require((now.at("ca")=="" || now.at("ca")==p.at("paths").at("ca")) &&
            (now.at("hba")==p.at("original").at("hba") || now.at("hba")==p.at("paths").at("wrapper")),
            "An unexpected client CA or HBA is active.");
}
void probe(const SetupConnection &open,const Json &o) {
    auto fresh=open();
    require(fingerprint(fresh.get())==str(o,"tls") &&
            Rows(PQexec(fresh.get(),"SELECT system_identifier FROM pg_control_system()")).at()==str(o,"cluster"),
            "The new administrative connection reached an unexpected server.");
}
void waitReload(Server &s,const string &previous) {
    require(s.query("SELECT pg_reload_conf()").at()=="t","Reload request rejected.");
    for(int n=0;n<40;++n) {
        std::this_thread::sleep_for(50ms);
        if(s.query("SELECT pg_conf_load_time()").at()!=previous) return;
    }
    throw std::invalid_argument("PostgreSQL has not confirmed the reload. Review the recovery sheet.");
}
} // namespace

Json restartWizard(const Json &body,const Json &runtime,const SetupConnection &open,Json &audit) {
    auto base=credentialBase(runtime), state=base+".staged.json", action=str(body,"action");
    bool saved=fs::exists(state);
    Json p=saved?Json::parse(file(state)):Json::object();
    bool recovering=action=="recovery" || action=="restore" || action=="recovered" || action=="rescue";
    bool run=action=="perform" || action=="restore", review=action=="check" || action=="recovery";
    require(review || run || action=="verify" || action=="recovered" || action=="rescue","Unknown staged HBA action.");
    if(saved) {
        require(p.at("maintenance")==body.at("maintenance"),"Resume with the reviewed maintenance database.");
        if(review) return view(p,base,recovering || p.at("phase")=="restore_restart_required");
    }
    if(recovering) require(saved && p.contains("paths"),"No staged recovery plan exists for this connection.");
    if(!review) require(body.value("confirmed",false),"Review and authorize this step first.");
    if(saved && !review)
        require(body.value("token","")==hash(p.dump()+(recovering?"restore":"next")),"The plan changed. Check the database again.");
    if(saved && p.at("phase")=="restore_restart_required")
        require(recovering,"Finish restoring the original configuration first.");
    if(action=="rescue") {
        require(p.at("phase")!="rescue_requested" && managerReady(p),"Review the independent recovery plan with the DBA.");
        checkpoint(state,p,p.at("step"),"rescue_requested");
        manage(p,"recover");
        return view(p,base,true);
    }
    audit["setup_step"]="inspecting the PostgreSQL cluster for staged HBA";
    Server s(open);
    string target=p.contains("paths") ? str(p.at("paths"),"wrapper") : "";
    auto now=s.snapshot(target,recovering?str(p.at("original"),"hba"):"");
    if(!saved) {
        p=initial(s,now,body,runtime);
        if(review) return view(p,base);
        require(body.value("token","")==hash(p.dump()+"next"),"The inspected cluster or plan changed. Check again.");
        checkpoint(state,p,2,"inspected");
        return view(p,base);
    }
    auto &o=p.at("original");
    sameCluster(s,p,now,recovering);
    int n=p.at("step");
    if(recovering) {
        audit["setup_step"]="restoring reviewed PostgreSQL startup settings";
        checkOverrides(p,now);
        checkRole(s,p,true);
        if(run) {
            s.query("ALTER ROLE "+ident(str(p,"role"))+" NOLOGIN");
            auto before=s.query("SELECT pg_conf_load_time()").at();
            for(string key:{"hba_file","ssl_ca_file"}) {
                auto &old=o.at("prior");
                checkpoint(state,p,n,"restoring_"+key);
                s.query(old.contains(key)?"ALTER SYSTEM SET "+key+" = "+literal(str(old,key.c_str())):"ALTER SYSTEM RESET "+key);
                checkpoint(state,p,n,"restored_"+key);
            }
            waitReload(s,before);
            now=s.snapshot(str(o,"hba"));
        }
        checkRole(s,p,false);
        require(now.at("prior")==o.at("prior"),"Startup settings do not match the recorded overrides.");
        if(now.at("hba")!=o.at("hba") || now.at("pending")==true) {
            checkpoint(state,p,n,"restore_restart_required");
            return view(p,base,true);
        }
        require(now.at("ca")==o.at("ca") && s.digest(str(o,"hba"))==str(o,"hbaHash") &&
                s.rulesHash(str(o,"hba"))==str(o,"rulesHash"),"The original configuration has not been restored.");
        probe(open,o);
        p["restoredStart"]=now.at("started");
        checkpoint(state,p,n==3 ? 3 : 4,"restored");
        return view(p,base);
    }

    const auto role=str(p,"role"),name=str(p,"database"),cluster=str(o,"cluster");
    if(n==2) {
        audit["setup_step"]="preparing the dedicated client identity";
        if(!fs::exists(base)) {
            if(run) generate(base,role,cluster);
            else mountIdentity(base,role,cluster);
        }
        validateBundle(base,role);
        require(file(base+"/cluster")==cluster,"Client identity belongs to another cluster.");
        if(run) {
            if(p.at("dbOid")=="" && p.at("phase")=="inspected")
                require(!s.query("SELECT 1 FROM pg_database WHERE datname=$1",{name}).size(),
                        "The database appeared after inspection. Reconcile the plan with your DBA.");
            if(p.at("dbOid")=="" && !s.query("SELECT 1 FROM pg_database WHERE datname=$1",{name}).size()) {
                checkpoint(state,p,2,"creating_database");
                s.query("CREATE DATABASE "+ident(name));
                p["createdDatabase"]=true;
                checkpoint(state,p,2,"database_created");
            }
            if(!s.query("SELECT 1 FROM pg_roles WHERE rolname=$1",{role}).size()) {
                auto commands=roleSQL(p);
                sql(s.conn.get(),commands.substr(commands.find("BEGIN;")));
                p["createdRole"]=true;
            }
        }
        checkRole(s,p,false);
        p["roleOid"]=s.query("SELECT oid FROM pg_roles WHERE rolname=$1",{role}).at();
        p["dbOid"]=s.query("SELECT oid FROM pg_database WHERE datname=$1",{name}).at();
        // Keep the issuer key separate from the runtime client bundle.
        if(fs::exists(base+"/ca.key")) {
            auto issuer=base+".issuer";
            if(!fs::exists(issuer)) require(mkdir(issuer.c_str(),0700)==0,"Cannot protect the signing key.");
            require(!fs::exists(issuer+"/ca.key"),"An issuer key already exists. Inspect the private volume.");
            fs::rename(base+"/ca.key",issuer+"/ca.key");
        }
        auto suffix="/oneqgis-"+hash(file(base+"/ca.crt")).substr(0,32);
        p["paths"]={{"ca",checkedPath(str(p,"caDir")+suffix+".crt")},
                    {"rules",checkedPath(str(o,"data")+suffix+"-rules.conf")},
                    {"wrapper",checkedPath(str(o,"data")+suffix+"-hba.conf")}};
        for(auto &[path,contents]:stagedFiles(p,base)) {
            require(path!=str(o,"hba") && s.digest(path).empty(),"Staged path collision. Review with the DBA.");
            p["hashes"][path]=hash(contents);
        }
        checkpoint(state,p,3,"identity_ready");
        return view(p,base);
    }
    checkRole(s,p,n==6);
    if(n==3) {
        audit["setup_step"]="staging the public CA and HBA files";
        if(run) {
            validateBundle(base,role);
            auto files=stagedFiles(p,base);
            for(auto &[path,contents]:files) {
                auto actual=s.digest(path);
                require(hash(contents)==str(p.at("hashes"),path.c_str()) && (actual.empty() || actual==hash(contents)),
                    "Staged file collision or changed credentials. Stop and review the files.");
            }
            sql(s.conn.get(),"BEGIN");
            Transaction db(reinterpret_cast<uintptr_t>(s.conn.get()));
            for(auto &[path,contents]:files) publish(db,path,contents);
            sql(s.conn.get(),"COMMIT");
        }
        checkFiles(s,p,base);
        checkpoint(state,p,4,"staged");
        return view(p,base);
    }
    checkFiles(s,p,base);
    checkOverrides(p,now);
    const auto &paths=p.at("paths");
    if(n==4) {
        audit["setup_step"]="setting the staged CA and HBA startup paths";
        if(p.at("phase")=="staged" && run && now.at("prior")==o.at("prior"))
            require(s.digest(str(o,"data")+"/postgresql.auto.conf")==str(o,"autoHash"),
                    "The startup override file changed since inspection. Review the recovery sheet.");
        require(body.value("recoverySaved",false),"Save the recovery sheet before changing startup settings.");
        require(p.value("restoredStart",str(o,"started"))==str(now,"started"),
                "The cluster restarted outside the plan. Consult the recovery sheet.");
        if(run) {
            auto before=s.query("SELECT pg_conf_load_time()").at();
            for(string key:{"ssl_ca_file","hba_file"}) {
                auto next=str(paths,key=="hba_file"?"wrapper":"ca");
                auto current=s.snapshot(target);
                sameCluster(s,p,current);
                checkOverrides(p,current);
                if(current["prior"].value(key,"")!=next) {
                    checkpoint(state,p,4,"before_"+key);
                    s.query(setting(key,next));
                    checkpoint(state,p,4,"after_"+key);
                }
            }
            waitReload(s,before);
            now=s.snapshot(target);
        }
        require(now.at("pending")==true && now.at("ca")==paths.at("ca") &&
                now.at("prior").value("hba_file","")==str(paths,"wrapper") && now.at("hba")==o.at("hba"),
                "Expected a pending HBA restart and the staged CA. Check the server log and recovery sheet.");
        probe(open,o);
        p["restartFrom"]=now.at("started");
        checkpoint(state,p,5,"pending_restart");
        return view(p,base);
    }
    if(n==5) {
        audit["setup_step"]="verifying the PostgreSQL restart";
        if(run && now.at("started")==p.at("restartFrom")) {
            require(managerReady(p) && p.at("phase")=="pending_restart" && now.at("pending")==true &&
                    now.at("prior").value("hba_file","")==str(paths,"wrapper") && now.at("ca")==paths.at("ca"),
                    "Use the DBA restart procedure and check again.");
            checkpoint(state,p,5,"restart_requested");
            manage(p,"restart");
            return view(p,base);
        }
        verifyStartup(s,p,now);
        probe(open,o);
        checkpoint(state,p,6,"restarted");
        return view(p,base);
    }
    require(n==6,"Unexpected setup phase.");
    audit["setup_step"]="verifying fresh certificate logins and the notification listener";
    verifyStartup(s,p,now);
    if(run) {
        sql(s.conn.get(),"BEGIN; ALTER ROLE "+ident(role)+" LOGIN; GRANT CONNECT ON DATABASE "+ident(name)+" TO "+ident(role)+"; COMMIT");
    }
    checkRole(s,p,true);
    for(int i=0;i<2;++i) {
        auto connection=databaseConnection(runtime);
        Rows peer(PQexec(connection.get(),identity.c_str()));
        require(fingerprint(connection.get())==str(o,"tls") && peer.at()==role && peer.at(0,1)==role &&
                peer.at(0,2)=="cert:CN="+role && peer.at(0,3)=="t" && peer.at(0,4)=="/CN="+role,
                "Fresh runtime connection failed certificate identity verification.");
        if(i) sql(connection.get(),"LISTEN oneqgis");
    }
    checkpoint(state,p,6,"verified");
    return {};
}
} // namespace qc
