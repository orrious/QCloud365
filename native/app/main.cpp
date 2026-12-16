#include "app.hpp"
#include "oidc.hpp"
#include "offline.hpp"
#include "maps.hpp"
#include "database.hpp"
#include <arpa/inet.h>
#include <csignal>
#include <curl/curl.h>
#include <list>
#include <poll.h>
#include <unistd.h>

namespace qc {
namespace {
const Strings archives = {"oneQGIS-QGIS.zip", "oneQGIS-QField.zip", "oneqgis_server.zip"};
std::atomic<uint64_t> counter{0};
volatile sig_atomic_t stopping = 0;
void stop(int) {
    stopping = 1;
}
string page(const string &path) {
    return replace(replace(file(path),"/* THEME */",file("web/theme.css")),
                   "<!-- BRAND -->",file("web/brand.svg"));
}
struct RequestContext {
    Route route;
    Json audit, change = Json::object();
    string event;
    User user;
    Reply reply;
    MapRequest map;
    void management(Transaction db, const string &payload) {
        auto ptr = reinterpret_cast<uintptr_t>(db.conn);
        auto &op = route.endpoint;
        if (op == "home") {
            reply.type = "html";
            reply.data = page("web/index.html");
            return;
        }
        if (op == "admin_project_sources") {
            auto body=Json::parse(payload);
            reply.json(projectSources(sourceDatabase(db,body.value("database","")),body));
            return;
        }
        if (op == "admin_project_import") {
            auto split=payload.find('\n');
            require(split<2048 && payload.size()>split+1,"Provide project metadata and a QGIS file.");
            auto metadata=Json::parse(payload.begin(),payload.begin()+split);
            require(metadata.value("action","")=="import" && !metadata.contains("source"),"Invalid file import.");
            manageProject(db,metadata,std::string_view(payload).substr(split+1));
            change={{"schema",metadata.at("schema")},{"project",metadata.at("name")}};
            event="project.import";
            reply.json({{"imported",true}});
            return;
        }
        if (op == "admin_projects" || op == "admin_users") {
            bool users = op == "admin_users";
            if (!payload.empty()) {
                auto body = Json::parse(payload);
                if (users) change = manageUser(db,body);
                else {
                    manageProject(db,body);
                    change = {{"schema",body.at("schema")},{"project",body.at("name")}};
                }
                event = string(users ? "user." : "project.") + str(body,"action");
            }
            reply.json(users ? userInventory(db) : projectInventory(db));
            return;
        }
        if (op == "plugin_result") {
            reply.data =
                db("SELECT latest FROM oneqgis.extension WHERE installed AND key=$1 AND latest IS NOT NULL",
                   {route.ref})
                    .at();
            return;
        }
        require(op != "unknown", "Unknown route");
        if (!payload.empty()) {
            auto body = Json::parse(payload);
            if (op == "admin_devices") {
                permit(!oidcEnabled() || body.at("action") == "revoke");
                if (body.at("action")=="issue") registerLocalUser(db,str(body,"actor"));
                auto result = Json::parse(manage(ptr, payload));
                if (result.contains("token")) {
                    auto ids = body.value("layers", Strings{});
                    grant(ptr, schemas, result.at("id"), ids);
                    event = "credential.issued";
                    change = {{"target_actor", body.at("actor")},
                              {"target_device", result.at("id")},
                              {"editable", body.at("editable")},
                              {"grants", ids}};
                } else {
                    event = "credential.revoked";
                    change = {{"target_device", body.at("id")}};
                }
                reply.json(result);
                return;
            }
            if (op == "admin_layers") {
                auto database=body.value("database",string(PQdb(db.conn)));
                bool external=database!=PQdb(db.conn);
                if(body.at("action")=="schemas") {
                    reply.json(sourceSchemas(sourceDatabase(db,database)));
                    return;
                }
                if (body.at("action")=="browse") {
                    auto report=browseLayers(sourceDatabase(db,database),str(body,"schema"),external);
                    if(external) {
                        auto links=db("SELECT definition->>'sourceOid' FROM oneqgis.layer WHERE relation IS NULL "
                                      "AND definition->>'database'=$1",{database});
                        Set registered;
                        for(int i=0;i<links.size();++i) registered.insert(links.at(i));
                        for(auto& item:report["tables"])
                            if(registered.contains(str(item,"oid"))) item["reason"]="Already linked";
                    }
                    reply.json(report);
                    return;
                }
                if (body.at("action")=="add") {
                    if(external) {
                        auto result=registerSource(db,body);
                        change=result;
                        change["schema"]=body.at("schema");
                        event="layers.linked";
                        reply.json(result);
                        return;
                    }
                    approveLayers(db,body);
                    event="layers.approved";
                    change={{"schema",body.at("schema")},{"automatic",body.at("automatic")},{"tables",body.at("tables")}};
                } else {
                    require(body == Json{{"action", "scan"}}, "Invalid scan");
                    event="layers.scanned";
                }
                auto skipped=scan(db);
                auto sources=layerSchemas(db,schemas);
                auto layers=Json::parse(catalog(ptr, schemas, std::nullopt));
                std::set<std::pair<string,string>> live;
                for(auto& layer:layers) if(!layer.contains("database")) live.emplace(str(layer,"schema"),str(layer,"table"));
                for(auto& s:sources["schemas"]) {
                    bool automatic=s.at("automatic");
                    if(!automatic && s.at("selected")==0) continue;
                    auto name=str(s,"name");
                    auto report=browseLayers(db,name);
                    for(auto& item:report.at("tables")) {
                        if(!automatic && !item.at("selected").get<bool>()) continue;
                        if(live.contains({name,str(item,"table")})) continue;
                        auto reason=str(item,"reason");
                        if(reason=="Already tracked") reason="Tracking definition or triggers changed";
                        if(!reason.empty()) skipped.push_back(name+"."+str(item,"table")+" · "+reason);
                    }
                }
                reply.json({{"layers",layers},{"sources",sources},{"skipped",skipped},
                            {"rowSecuredLayers", rowSecuredLayers(db, schemas)}});
                return;
            }
            if (op == "admin_plugins") {
                auto items = pluginControl(db, body);
                event = "plugin." + str(body, "action");
                change["plugin"] = body.at("key");
                reply.json({{"plugins", items}});
                return;
            }
            require(op == "admin_settings" && body.at("enabled").is_boolean(), "Invalid settings");
            update_settings(ptr, trim(str(body, "name")), body.at("enabled"));
            event = "settings.updated";
            change["enabled"] = body.at("enabled");
        } else if (op == "admin_plugins") {
            reply.json({{"plugins", pluginCatalog(db)}});
            return;
        }
        auto data = Json::parse(dashboard(ptr, schemas));
        data["layerSources"]=layerSchemas(db,schemas);
        data["databases"]=databaseChoices(db);
        auto linked=db("SELECT id,definition->>'database',definition->>'schema',definition->>'table' "
                       "FROM oneqgis.layer WHERE relation IS NULL");
        Set visible;
        for(auto &item:data.at("layers")) visible.insert(str(item,"id"));
        Strings unavailable;
        for(int i=0;i<linked.size();++i)
            if(!visible.contains(linked.at(i))) unavailable.push_back(linked.at(i,1)+"."+linked.at(i,2)+"."+linked.at(i,3));
        data["unavailableLinks"]=unavailable;
        data["plugins"] = pluginCatalog(db);
        data["connected"] = connected();
        data["oidc"] = oidcEnabled();
        data["maps"] = !qgisServerUrl.empty();
        data["catalog"] = projectInventory(db);
        data["users"] = userInventory(db);
        reply.json(data);
    }
    void execute(Session &session, const Request &request, const string &payload) {
        auto db = session.db();
        auto ptr = session.ptr;
        auto &op = route.endpoint;
        auto &ref = route.ref;
        if (route.management) {
            management(db, payload);
            return;
        }
        if (op == "ready") {
            if (!db("SELECT 1 FROM oneqgis.settings LIMIT 1").size())
                reply.status = 503;
            return;
        }
        if (op == "download") {
            auto [device, layer, id, editable] = redeem(ptr, ref);
            audit.update({{"device", device}, {"auth", "ticket"}});
            checkIdentity(db, device);
            permit(!oidcEnabled() || id || layer);
            if (oidcEnabled()) allowCopy(id ? id->substr(0,id->find('/')) : "");
            if (id)
                reply.binary(projectCopy(db, {device, "", editable}, *id, false));
            else if (layer)
                reply.binary(
                    generate(db, describe(Json::parse(resolve(ptr, schemas, device, *layer)), editable)));
            else
                reply.binary(augment(unhex(db("SELECT encode(package,'hex') FROM oneqgis.project WHERE fixture").at())));
            return;
        }
        auto &[device, actor, editable] = user;
        auto auth = request.values("Authorization");
        // Browsers may also send cached Basic credentials from the admin dashboard.
        // Those credentials never confer map access.
        bool browser = auth.empty() || (auth.size() == 1 && auth.front().starts_with("Basic "));
        if (oidcEnabled() && browser && (op == "map_image" || op == "auth_logout")) {
            if (op == "auth_logout") {
                permit(request.values("Origin") == Strings{origin} &&
                       request.values("X-oneQGIS") == Strings{"signin"});
                route.sessionCookie = "; Max-Age=0";
            }
            auth = {"Bearer " + browserToken(request)};
        }
        std::tie(device, actor, editable) = authenticate(ptr, auth);
        audit.update({{"device", device}, {"auth", oidcEnabled() ? "oidc" : "bearer"}, {"actor", actor}});
        if (op == "auth_logout") {
            permit(oidcEnabled());
            db("UPDATE oneqgis.device SET revoked=true WHERE id=$1", {to_string(device)});
            event = "session.revoked";
            return;
        }
        checkIdentity(db, device);
        if (op.starts_with("demo_") && (oidcEnabled() || !db("SELECT 1 FROM oneqgis.project WHERE fixture").size())) {
            if (op == "demo_projects") {
                reply.json(Json::array());
                return;
            }
            throw Forbidden("Demo disabled");
        }
        if (route.guarded && db("SELECT enabled FROM oneqgis.settings FOR SHARE").at() != "t")
            throw Paused{};
        if (op == "auth_browser") {
            permit(oidcEnabled() && !qgisServerUrl.empty() && request.values("Origin") == Strings{origin} &&
                   request.values("X-oneQGIS") == Strings{"signin"});
            route.sessionCookie = auth.front().substr(7);
        } else if (op == "map_wms" || op == "map_image") {
            audit["project"] = ref;
            map.prepare(db, user, route, request, reply);
        } else if (op == "access") {
            permit(oidcEnabled());
            reply.json(accessStatus(db,user,Json::parse(payload)));
        } else if (op == "layer_review") {
            permit(oidcEnabled() && uuid(ref));
            auto body=Json::parse(payload);
            auto spec=reviewLayer(db,user,ref,str(body,"proof"));
            body.erase("proof");
            reply.data=holdOffline(reinterpret_cast<uintptr_t>(layerDatabase(db,spec).conn),spec.dump(),body.dump(),actor);
            event="offline.submitted";
        } else if (op == "projects") {
            Json items = Json::array();
            Strings ids;
            for (auto &p : projects(db, user)) {
                ids.push_back(p.meta.at("id"));
                items.push_back(p.meta);
            }
            auto held = Json::parse(pending(ptr, ids, actor));
            for (auto &id : ids)
                if (!held.contains(id))
                    held[id] = Json::array();
            reply.json({{"projects", items}, {"pending", held}});
        } else if (op == "project_copy") {
            if (oidcEnabled()) allowCopy(ref.substr(0,ref.find('/')));
            reply.binary(projectCopy(db, user, ref, false));
        } else if (op == "project_tickets")
            reply.json({{"path", projectCopy(db, user, ref, true)}});
        else if (op == "project_timeline" || op == "project_resolve") {
            auto body = Json::parse(payload);
            require(body.is_object(), "Expected object");
            timeline(db, user, route, body, reply);
        } else if (op == "project_sync" || op == "project_publish") {
            auto body = Json::parse(payload);
            require(body.is_object(), "Expected object");
            auto p = project(db, user, ref, op == "project_publish" || !body.contains("known"));
            reply.json(op == "project_sync" ? design(db, user, p, body) : publish(db, user, p, body));
        } else if (op == "layers") {
            auto items = Json::parse(catalog(ptr, schemas, device));
            for (auto &s : items)
                s = describe(s, editable);
            reply.json({{"layers", items}});
        } else if (op == "layer_sync") {
            auto spec=resolve(ptr,schemas,device,ref);
            auto source=layerDatabase(db,Json::parse(spec));
            reply.data = exchange(reinterpret_cast<uintptr_t>(source.conn),spec,payload,actor,editable);
        }
        else if (op == "layer_copy") {
            if (oidcEnabled()) allowCopy("");
            reply.binary(generate(db, describe(Json::parse(resolve(ptr, schemas, device, ref)), editable)));
        } else if (op == "layer_tickets") {
            resolve(ptr, schemas, device, ref);
            reply.json({{"path", ticket(ptr, device, ref, std::nullopt)}});
        } else if (op == "demo_ticket")
            reply.json({{"path", ticket(ptr, device, std::nullopt, std::nullopt)}});
        else if (op == "demo_copy")
            reply.binary(augment(unhex(db("SELECT encode(package,'hex') FROM oneqgis.project WHERE fixture").at())));
        else if (op == "demo_projects")
            reply.json(Json::array(
                {Json{{"name", db("SELECT name FROM oneqgis.settings").at()}, {"path", "/oneQGIS.zip"}}}));
        else if (op == "demo_sync" || op == "demo_exchange")
            reply.json(demo(db, user, Json::parse(payload), op == "demo_exchange"));
#ifdef ONEQGIS_REPLAY
        else if (request.target == "/test/start-idle")
            std::ofstream(env("REPLAY_DIR") + "/idle");
#endif
        else
            throw std::invalid_argument("Unknown route");
    }
    void run(Channel &channel, const Request &req, const string &payload) {
        permit(req.values("Host") == Strings{host} &&
               (!proxy || req.values("X-Forwarded-Proto") == Strings{"https"}));
        if (req.method != "GET" && req.method != "POST") {
            reply.status = 405;
            return;
        }
        auto &op = route.endpoint;
        if (op == "setup_login" || op == "database_setup" || op == "admin_setup") {
            require(payload.size() == req.length, "Incomplete request body");
            route.body_size(req.values("Content-Length"), false, req.values("Origin"),
                            req.values("X-oneQGIS"), origin);
            audit.update({{"actor", "admin"}, {"auth", "setup"}});
            if (op == "setup_login") {
                route.setupCookie = loginSetup(Json::parse(payload));
                log("admin.setup_login", audit);
            } else if (op == "database_setup") {
                permit(databaseSetup && hasPendingAdmin() && setupSignedIn(req));
                auto result = databaseWizard(req, Json::parse(payload), audit);
                if (!result.value("adminSetup", true)) route.setupCookie = setupCookie("");
                reply.json(result);
            } else {
                route.setupCookie = finishAdminSetup(req, payload);
                if (databaseSetup) reply.json({{"databaseSetup", true}});
                log("admin.password_changed", audit);
            }
            return;
        }
        if (op == "home" && (databaseSetup || needsAdminSetup())) {
            reply.type = "html";
            const bool resume = hasPendingAdmin();
            if (!setupSignedIn(req))
                reply.data = replace(page("web/welcome.html"), "/* RESUME */false", resume ? "true" : "false");
            else
                reply.data = page(resume ? "web/database.html" : "web/setup.html");
            return;
        }
        if (databaseSetup) {
            if (op == "ready") reply.json({{"setup","database"}});
            else error(503, "Complete setup first.");
            return;
        }
        if (route.management) {
            if (op!="admin_project_import") authorizeAdmin(req);
            if (op == "home")
                log("admin.authenticated", audit);
        }
        if (op == "map_method") {
            error(405);
            return;
        }
        if (op.starts_with("map_")) {
            if (qgisServerUrl.empty() || !uuid(route.ref)) {
                error(404);
                return;
            }
            if (op == "map_page") {
                reply.type = "html";
                reply.data = replace(page("web/map.html"), "/* OIDC */", oidcEnabled() ? "true" : "false");
                return;
            }
        }
        if (op == "signin") {
            permit(oidcEnabled());
            reply.type = "html";
            reply.data = page("web/signin.html");
            return;
        }
        if (op == "timeline_page") {
            reply.type = "html";
            reply.data = replace(page("web/timeline.html"), "/* HISTORY */", file("qfield/History.js"));
            reply.data = replace(reply.data, "/* MAPS */", qgisServerUrl.empty() ? "false" : "true");
            if (oidcEnabled())
                reply.data = replace(reply.data, "id=\"oidc\" hidden", "id=\"oidc\"");
            return;
        }
        if (op == "archive") {
            reply.binary(archive(route.ref));
            return;
        }
        require(payload.size() == req.length, "Incomplete request body");
        route.body_size(req.values("Content-Length"), false, req.values("Origin"), req.values("X-oneQGIS"),
                        origin);
        if (op == "auth_refresh") {
            audit["auth"] = "oidc";
            reply.json(refreshSignIn(str(Json::parse(payload), "refresh")));
            return;
        }
        if (op == "auth_start" || op == "auth_complete" || op == "auth_exchange") {
            audit["auth"] = "oidc";
            if (op == "auth_exchange")
                reply.json(exchangeSignIn(str(Json::parse(payload), "code")));
            else {
                permit(req.values("Origin") == Strings{origin} &&
                       req.values("X-oneQGIS") == Strings{"signin"});
                reply.json(op == "auth_start" ? beginSignIn() : completeSignIn(Json::parse(payload)));
            }
            return;
        }
        if (op == "client_events") {
            events(channel, req, audit);
            reply.status = 0;
            return;
        }
        if (op == "dashboard_events") {
            dashboardEvents(channel);
            reply.status = 0;
            return;
        }
        {
            Session session;
            // Visibility checks and all subsequent journal reads share one MVCC snapshot.
            if ((oidcEnabled() && !route.management) || op == "map_image" || op == "map_wms")
                session.db()("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ");
            execute(session, req, payload);
            session.commit();
        }
        if (op == "map_image" || op == "map_wms")
            map.render(route.ref, reply);
        if (!event.empty()) {
            change.update(audit);
            log(event, change);
        }
        if (reply.after)
            reply.json(reply.after());
        if (op == "layer_sync" || op == "project_sync" || op == "demo_exchange") {
            if (reply.data.starts_with("{\"ack\":"))
                audit["held"] = Json::parse(reply.data).at("held");
        }
#ifdef ONEQGIS_REPLAY
        string dir = env("REPLAY_DIR");
        if (fs::exists(dir + "/idle") && (req.target.ends_with("/sync") || req.target == "/v2/projects"))
            std::ofstream(dir + "/requests", std::ios::app) << req.target << "\n";
        if ((user.actor == "office" || user.actor == "field") && reply.data.starts_with("{\"ack\":")) {
            string path = dir + "/" + user.actor;
            static std::mutex replayLock;
            std::lock_guard guard(replayLock);
            if (!fs::exists(path)) {
                std::ofstream(path) << reply.data;
                reply.data = "{}";
                reply.status = 503;
            } else if (Json::parse(file(path)) == Json::parse(reply.data))
                std::ofstream(path + ".recovered");
        }
#endif
    }
    void error(int status, string message = "") {
        reply.status = status;
        reply.type = "json";
        reply.data = message.empty() ? "{}" : Json{{"error", message}}.dump();
    }
    void setupDenied(const string &reason, const string &message) {
        audit["reason"] = reason;
        reply.status = 403;
        reply.json({{"reason", reason}, {"error", message}, {"request_id", audit.at("request_id")}});
    }
    void authorizeAdmin(const Request &req) {
        auto auth = req.values("Authorization");
        if (auth.size() != 1 || !validAdmin(auth.front()))
            throw Unauthorized("invalid");
        audit.update({{"actor", "admin"}, {"auth", "basic"}});
    }
    void handle(Channel &channel, SSL_CTX *tls) {
        audit = {{"request_id", to_string(++counter)}, {"route", "unknown"}};
        try {
            auto req = channel.start(tls);
            route = qc::route(req.method, req.target, archives);
            audit["method"] = req.method;
            audit["route"] = route.label;
            require(req.length <= route.bodyLimit(), "Upload too large");
            if (route.endpoint=="admin_project_import") {
                permit(!databaseSetup && req.values("Host")==Strings{host} &&
                       (!proxy || req.values("X-Forwarded-Proto")==Strings{"https"}));
                route.body_size(req.values("Content-Length"),false,req.values("Origin"),req.values("X-oneQGIS"),origin);
                authorizeAdmin(req);
                channel.settimeout(90);
            }
            auto body = channel.read(req.length, true);
            run(channel, req, body);
        } catch (const Disconnected &) {
            return;
        } catch (const Unauthorized &e) {
            string why = e.what();
            audit["reason"] = why == "expired" || why == "revoked" ? why : "invalid";
            error(401);
        } catch (const Forbidden &) {
            if (route.endpoint != "database_setup") error(403);
            else if (!audit.contains("auth"))
                setupDenied("request_origin", "The request did not match the configured host or HTTPS proxy. Check PUBLIC_URL, Host and X-Forwarded-Proto.");
            else if (!databaseSetup || !hasPendingAdmin())
                setupDenied("setup_unavailable", "Database setup is unavailable. Reload the home page to continue.");
            else
                setupDenied("setup_session", "Your oneQGIS setup session expired or is no longer valid. Sign in again with your local admin password.");
        } catch (const Paused &) {
            error(503, "Synchronization paused");
        } catch (const Busy &) {
            error(503, "Request capacity reached. Retry shortly.");
        } catch (const Conflict &) {
            error(409, "The change is stale or violates a constraint. Review the latest values.");
        } catch (const Reused &) {
            error(409, "Change ID already in use");
        } catch (const DatabaseError &e) {
            audit["sqlstate"] = e.state;
            if (e.state == "42501" && route.endpoint == "database_setup")
                setupDenied("postgres_permission", "PostgreSQL denied access while " +
                            audit.value("setup_step", "configuring the database") +
                            " (SQLSTATE 42501). Check the PostgreSQL log for the denied operation.");
            else if (e.state == "42501")
                error(403);
            else if (e.constraint())
                error(400, "Invalid feature data");
            else {
                log("database.error", audit, true);
                error(503, "Database unavailable");
            }
        } catch (const Json::exception &) {
            error(400, "Invalid JSON or exchange fields");
        } catch (const std::invalid_argument &e) {
            error(400, e.what());
        } catch (...) {
            error(500, "Internal server error");
        }
        if (reply.status) {
            audit["status"] = reply.status;
            log(reply.status == 401   ? "auth.failed"
                : reply.status == 403 ? "access.denied"
                                      : "http.request",
                audit, reply.status >= 400);
            channel.respond(reply.status, route, reply.type, reply.data);
        }
    }
};
struct Descriptor {
    int fd;
    ~Descriptor() {
        if (fd >= 0)
            close(fd);
    }
};

class Server {
    Descriptor listener{socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0)};
    std::unique_ptr<SSL_CTX, decltype(&SSL_CTX_free)> context{nullptr, SSL_CTX_free};
    std::atomic<bool> stopped{false};
    struct Worker {
        std::atomic<bool> done{false};
        std::weak_ptr<Channel> channel;
        std::jthread thread;
    };
    std::list<Worker> workers;

    void serve() {
        while (!stopped && !stopping) {
            workers.remove_if([](const Worker &worker) { return worker.done.load(); });
            pollfd item{listener.fd, POLLIN, 0};
            int ready = poll(&item, 1, 200);
            if (ready < 0 && errno == EINTR)
                continue;
            if (ready < 0)
                throw std::system_error(errno, std::generic_category());
            if (ready > 0 && !stopped) {
                int fd = accept4(listener.fd, nullptr, nullptr, SOCK_CLOEXEC | SOCK_NONBLOCK);
                if (fd < 0) {
                    if (errno == EAGAIN || errno == EINTR || errno == ECONNABORTED)
                        continue;
                    throw std::system_error(errno, std::generic_category());
                }
                auto channel = std::make_shared<Channel>(fd);
                if (workers.size() >= 256)
                    continue;
                auto &worker = workers.emplace_back();
                worker.channel = channel;
                worker.thread = std::jthread([this, channel, &worker] {
                    try {
                        RequestContext{}.handle(*channel, context.get());
                    } catch (const Disconnected &) {
                    } catch (...) {
                        log("request.error", {}, true);
                    }
                    worker.done = true;
                });
            }
        }
    }
    void drain() {
        stopped = true;
        for (auto &worker : workers)
            if (auto active = worker.channel.lock())
                ::shutdown(active->fileno(), SHUT_RDWR);
        workers.clear();
        close(std::exchange(listener.fd, -1));
    }

  public:
    Server(const string &address, unsigned short port) {
        auto cert = env("TLS_CERT");
        if (!cert.empty()) {
            auto key = env("TLS_KEY");
            context.reset(SSL_CTX_new(TLS_server_method()));
            require(context && SSL_CTX_set_min_proto_version(context.get(), TLS1_2_VERSION) &&
                        SSL_CTX_use_certificate_chain_file(context.get(), cert.c_str()) == 1 &&
                        SSL_CTX_use_PrivateKey_file(context.get(), key.c_str(), SSL_FILETYPE_PEM) == 1 &&
                        SSL_CTX_check_private_key(context.get()) == 1,
                    "Invalid TLS configuration");
        }
        sockaddr_in bind_to{};
        bind_to.sin_family = AF_INET;
        bind_to.sin_port = htons(port);
        require(inet_pton(AF_INET, address.c_str(), &bind_to.sin_addr) == 1, "Invalid listen address");
        int yes = 1;
        if (listener.fd < 0 || setsockopt(listener.fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes)) ||
            ::bind(listener.fd, reinterpret_cast<sockaddr *>(&bind_to), sizeof(bind_to)) ||
            listen(listener.fd, 128))
            throw std::system_error(errno, std::generic_category());
    }
    int port() {
        sockaddr_in addr{};
        socklen_t len = sizeof(addr);
        require(!getsockname(listener.fd, reinterpret_cast<sockaddr *>(&addr), &len), "Socket error");
        return ntohs(addr.sin_port);
    }
    void run() {
        try {
            serve();
        } catch (...) {
            drain();
            throw;
        }
        drain();
    }
};
void config() {
    auto size = env("ONEQGIS_POOL_SIZE", "12");
    require(std::regex_match(size, std::regex("[0-9]{1,3}")) && std::stoi(size) > 0 && std::stoi(size) <= 256,
            "Invalid pool size");
    origin = env("PUBLIC_URL", local);
    if (origin.ends_with('/'))
        origin.pop_back();
    require(origin == local ||
                std::regex_match(origin, std::regex(R"(https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?)")),
            "Invalid origin");
    if (origin.ends_with(":443"))
        origin.resize(origin.size() - 4);
    for (auto &c : origin)
        c = std::tolower((unsigned char)c);
    host = origin.substr(origin.find("//") + 2);
    auto colon = host.find(':');
    if (colon != string::npos) {
        int port = std::stoi(host.substr(colon + 1));
        require(port > 0 && port <= 65535, "Invalid port");
    }
    bool tls = !env("TLS_CERT").empty();
    require(tls == !env("TLS_KEY").empty() && (!tls || origin != local), "Invalid TLS configuration");
    proxy = !tls && origin != local;
}
int health() {
    bool tls = !env("TLS_CERT").empty();
    auto hostname = host.substr(0, host.find(':'));
    string url = (tls ? "https://" + hostname : "http://127.0.0.1") + ":8765/ready";
    auto c = curl_easy_init();
    if (!c)
        return 1;
    auto headers = curl_slist_append(nullptr, ("Host: " + host).c_str());
    if (proxy)
        headers = curl_slist_append(headers, "X-Forwarded-Proto: https");
    auto address = curl_slist_append(nullptr, (hostname + ":8765:127.0.0.1").c_str());
    curl_easy_setopt(c, CURLOPT_RESOLVE, address);
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(c, CURLOPT_PROXY, "");
    curl_easy_setopt(c, CURLOPT_URL, url.c_str());
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 2L);
    if (tls)
        curl_easy_setopt(c, CURLOPT_CAINFO, getenv("TLS_CERT"));
    long status = 0;
    auto rc = curl_easy_perform(c);
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status);
    curl_easy_cleanup(c);
    curl_slist_free_all(headers);
    curl_slist_free_all(address);
    return rc != CURLE_OK || status != 200;
}
} // namespace
} // namespace qc
#ifdef ONEQGIS_REPLAY
#include "../../tests/native_checks.hpp"
#endif
int main(int argc, char **argv) {
    using namespace qc;
    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    try {
        curl_global_init(CURL_GLOBAL_DEFAULT);
        config();
        configureIdentity();
        configureQgisServerPlugin();
#ifdef ONEQGIS_REPLAY
        if (argc == 2 && string(argv[1]) == "--unit")
            return unit();
        if (argc == 2 && string(argv[1]) == "--listen-test") {
            Server sample("127.0.0.1", 0);
            std::cout << sample.port() << std::endl;
            sample.run();
            return 0;
        }
        if (argc == 2 && string(argv[1]) == "--database-test")
            return databaseTest();
#endif
        if (argc == 2 && string(argv[1]) == "--packages") {
            fs::create_directories("dist");
            for (auto &name : archives) {
                std::ofstream stream("dist/" + name, std::ios::binary);
                stream << archive(name);
                require(bool(stream), "Installer write failed");
            }
            return 0;
        }
        if (argc == 2 && string(argv[1]) == "--health")
            return health();
        configureDatabase();
        if (!databaseSetup) {
            install();
            if (argc == 2 && string(argv[1]) == "--install") return 0;
            startAdmin();
            startEvents();
        } else if (argc == 2 && string(argv[1]) == "--install") return 1;
#ifdef ONEQGIS_REPLAY
        Server server("127.0.0.1", proxy ? 8766 : 8765);
#else
        Server server("0.0.0.0", 8765);
#endif
        log("server.ready");
        server.run();
        stopEvents();
        return 0;
    } catch (const DatabaseError &e) {
        log("startup.database_error", {{"sqlstate", e.state}}, true);
    } catch (...) {
        log("startup.failed", {}, true);
    }
    stopEvents();
    return 1;
}
