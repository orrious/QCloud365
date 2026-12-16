#include "app.hpp"
#include "oidc.hpp"
#include "maps.hpp"
#include <openssl/rand.h>
#include <poll.h>
#include <sys/eventfd.h>
#include <unistd.h>
#include <wslay/wslay.h>
namespace qc {
namespace {
using Clock = std::chrono::steady_clock;
struct Client;
std::mutex guard;
std::set<Client *> clients;
void broadcast(const string &);
struct Client {
    int fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    Set topics, pending;
    string projectId, projectTopic, version, name;
    User user;
    bool admin = false;
    Client() {
        if (fd < 0)
            throw Busy{};
    }
    ~Client() {
        bool notify;
        {
            std::lock_guard lock(guard);
            notify = clients.erase(this) && !admin;
            close(fd);
        }
        if (notify)
            broadcast("admin");
    }
    Set take() {
        std::lock_guard lock(guard);
        uint64_t n;
        while (read(fd, &n, sizeof n) < 0 && errno == EINTR) {
        }
        return std::exchange(pending, {});
    }
    void refresh(Transaction db) {
        auto p = project(db, user, projectId);
        std::lock_guard lock(guard);
        version = p.meta.at("version");
        name = p.meta.at("name");
        projectTopic = p.topic;
        topics = {"disconnect", "settings", "device:" + to_string(user.device),
                  "catalog",    p.topic,    "review:" + projectId};
        for (auto &s : p.meta.at("layers"))
            topics.insert("layer:" + str(s, "id"));
    }
    void recheck() {
        if (!oidcEnabled() || admin)
            return;
        Session s;
        auto db = s.db();
        auto id = to_string(user.device);
        permit(db("SELECT 1 FROM oneqgis.device WHERE id=$1 AND NOT revoked "
                  "AND expires_at>clock_timestamp()", {id}).size());
        checkIdentity(db, user.device);
        if (!projectId.empty())
            project(db, user, projectId);
        else
            for (auto &topic : topics)
                if (topic.starts_with("layer:"))
                    resolve(s.ptr, schemas, user.device, topic.substr(6));
        s.commit();
    }
    Clock::time_point authorize(const Json &auth) {
        Session session;
        auto db = session.db();
        permit(auth.is_object() && auth.size() == 2 && auth.contains("token") &&
               auth.at("token").is_string());
        std::tie(user.device, user.actor, user.editable) =
            authenticate(session.ptr, {"Bearer " + str(auth, "token")});
        checkIdentity(db, user.device);
        auto now = Clock::now();
        auto lifetime =
            std::stoll(db("SELECT floor(1000*extract(epoch from expires_at-clock_timestamp()))::bigint FROM "
                          "oneqgis.device WHERE id=$1",
                          {to_string(user.device)})
                           .at());
        topics = {"disconnect", "settings", "device:" + to_string(user.device)};
        if (oidcEnabled()) topics.insert("catalog");
        if (auth.contains("project")) {
            projectId = str(auth, "project");
            refresh(db);
        } else if (auth.contains("layer")) {
            auto s = Json::parse(resolve(session.ptr, schemas, user.device, str(auth, "layer")));
            name = s.value("database",string(PQdb(db.conn)))+"."+str(s, "schema") + "." + str(s, "table");
            topics.insert("layer:" + str(s, "id"));
        } else {
            permit(!oidcEnabled() && auth.contains("demo") && auth.at("demo") == true);
            permit(db("SELECT 1 FROM oneqgis.project WHERE fixture").size());
            name = db("SELECT name FROM oneqgis.settings").at();
            topics.insert("demo");
        }
        {
            std::lock_guard lock(guard);
            clients.insert(this);
        }
        session.commit();
        broadcast("admin");
        return now + std::chrono::milliseconds(lifetime);
    }
};
void broadcast(const string &topic) {
    std::lock_guard lock(guard);
    for (auto *s : clients)
        if (s->admin || s->topics.contains(topic)) {
            const bool wake = s->pending.empty();
            s->pending.insert(s->admin && topic != "disconnect" ? "refresh" : topic);
            if (wake) {
                uint64_t n = 1;
                while (write(s->fd, &n, sizeof n) < 0 && errno == EINTR) {
                }
            }
        }
}
// Each PostgreSQL LISTEN is database-local. Forward only notifications for
// layers actually registered from this database, never admin/session topics.
void watchSource(std::stop_token stop,string name,Set topics) {
    while(running && !stop.stop_requested()) {
        try {
            auto c=sourceConnection(name);
            sql(c.get(),"LISTEN oneqgis");
            // Catch up writes during a disconnect or the initial subscription.
            for(auto &topic:topics) broadcast(topic);
            while(running && !stop.stop_requested()) {
                pollfd item{PQsocket(c.get()),POLLIN,0};
                int n=poll(&item,1,500);
                if(!n || (n<0 && errno==EINTR)) continue;
                if(n<0 || !PQconsumeInput(c.get())) throw DatabaseError(nullptr);
                Set messages;
                while(auto msg=PQnotifies(c.get())) {
                    if(topics.contains(msg->extra)) messages.insert(msg->extra);
                    if(string(msg->extra)=="ddl") messages.insert("catalog");
                    PQfreemem(msg);
                }
                for(auto &topic:messages) broadcast(topic);
            }
        } catch(...) {
            log("source.listener_reconnect",{{"database",name}},true);
            for(int i=0;i<20 && running && !stop.stop_requested();++i) std::this_thread::sleep_for(250ms);
        }
    }
}
void listenLoop() {
    while (running) {
        try {
            auto c = connect();
            sql(c.get(), "LISTEN oneqgis");
            std::map<string,Set> linked;
            std::map<string,std::jthread> watchers;
            auto refresh=[&] {
                Rows rows(PQexec(c.get(),"SELECT definition->>'database',id FROM oneqgis.layer WHERE relation IS NULL"));
                std::map<string,Set> next;
                for(int i=0;i<rows.size();++i) next[rows.at(i)].insert("layer:"+rows.at(i,1));
                std::erase_if(watchers,[&](auto &pair){
                    return !next.contains(pair.first) || next.at(pair.first)!=linked.at(pair.first);
                });
                for(auto &[name,topics]:next)
                    if(!watchers.contains(name)) watchers.try_emplace(name,watchSource,name,topics);
                linked=std::move(next);
            };
            {
                Session s;
                scan(s.db());
                s.commit();
            }
            refresh();
            listening = true;
            wakePlugins();
            while (running) {
                pollfd item{PQsocket(c.get()), POLLIN, 0};
                int n = poll(&item, 1, 1000);
                if (!n || (n < 0 && errno == EINTR))
                    continue;
                if (n < 0 || !PQconsumeInput(c.get()))
                    throw DatabaseError(nullptr);
                Set messages;
                while (auto msg = PQnotifies(c.get())) {
                    messages.insert(msg->extra);
                    PQfreemem(msg);
                }
                if (messages.contains("ddl")) {
                    Session s;
                    scan(s.db());
                    s.commit();
                    messages.insert("catalog");
                }
                if(messages.contains("catalog")) refresh();
                for (auto &topic : messages) {
                    if (topic == "jobs" || topic == "settings")
                        wakePlugins();
                    broadcast(topic);
                }
            }
        } catch (...) {
            listening = false;
            broadcast("disconnect");
            log("listener.reconnect", {}, true);
            std::this_thread::sleep_for(2s);
        }
    }
}
struct Frames {
    Channel &channel;
    wslay_event_context_ptr ctx = nullptr;
    string input, message, ping;
    bool received = false, invalid = false;
    static ssize_t recv(wslay_event_context_ptr c, uint8_t *buffer, size_t len, int, void *data) {
        auto &s = *static_cast<Frames *>(data);
        if (s.input.empty()) {
            wslay_event_set_error(c, WSLAY_ERR_WOULDBLOCK);
            return -1;
        }
        size_t count = std::min(len, s.input.size());
        memcpy(buffer, s.input.data(), count);
        s.input.erase(0, count);
        return count;
    }
    static ssize_t send(wslay_event_context_ptr c, const uint8_t *buffer, size_t len, int, void *data) {
        try {
            static_cast<Frames *>(data)->channel.write({reinterpret_cast<const char *>(buffer), len});
            return len;
        } catch (...) {
            wslay_event_set_error(c, WSLAY_ERR_CALLBACK_FAILURE);
            return -1;
        }
    }
    static void receive(wslay_event_context_ptr, const wslay_event_on_msg_recv_arg *a, void *data) {
        auto &s = *static_cast<Frames *>(data);
        string value(reinterpret_cast<const char *>(a->msg), a->msg_length);
        if (a->opcode == WSLAY_TEXT_FRAME && !s.received) {
            s.message = value;
            s.received = true;
        } else if (a->opcode == WSLAY_PONG && value == s.ping)
            s.ping.clear();
        else if (a->opcode != WSLAY_PING && a->opcode != WSLAY_CONNECTION_CLOSE)
            s.invalid = true;
    }
    explicit Frames(Channel &c) : channel(c) {
        wslay_event_callbacks callbacks{recv, send, nullptr, nullptr, nullptr, nullptr, receive};
        require(!wslay_event_context_server_init(&ctx, &callbacks, this), "WebSocket initialization failed");
        wslay_event_config_set_max_recv_msg_length(ctx, 1024);
    }
    ~Frames() { wslay_event_context_free(ctx); }
    bool read() {
        input = channel.read(4096, false);
        return !input.empty() && !wslay_event_recv(ctx) && !wslay_event_send(ctx) && !invalid &&
               !wslay_event_get_close_received(ctx) && wslay_event_want_read(ctx);
    }
    void frame(const string &msg, uint8_t op = WSLAY_TEXT_FRAME) {
        wslay_event_msg m{op, reinterpret_cast<const uint8_t *>(msg.data()), msg.size()};
        if (wslay_event_queue_msg(ctx, &m) || wslay_event_send(ctx))
            throw Disconnected("Write failed");
    }
    void deny() {
        wslay_event_queue_close(ctx, 1008, nullptr, 0);
        wslay_event_send(ctx);
    }
};
void stream(Frames &ws, Client &s, Clock::time_point expires) {
    auto heartbeat = Clock::now() + 8s, flush = Clock::time_point::max();
    Set delayed;
    ws.frame(R"({"type":"ready"})");
    while (running && listening) {
        auto now = Clock::now();
        if (now >= expires)
            break;
        if (now >= heartbeat) {
            if (!ws.ping.empty())
                break;
            ws.ping.resize(8);
            if (RAND_bytes(reinterpret_cast<unsigned char *>(ws.ping.data()), 8) != 1)
                break;
            ws.frame(ws.ping, WSLAY_PING);
            heartbeat = now + 8s;
        }
        pollfd fds[] = {{ws.channel.fileno(), POLLIN, 0}, {s.fd, POLLIN, 0}};
        auto ms =
            std::chrono::ceil<std::chrono::milliseconds>(std::min({flush, heartbeat, expires}) - now).count();
        bool buffered = ws.channel.pending();
        if (poll(fds, 2, buffered ? 0 : std::max(0, int(ms))) < 0) {
            if (errno == EINTR)
                continue;
            break;
        }
        if (Clock::now() >= expires)
            break;
        if ((buffered || fds[0].revents) && !ws.read())
            break;
        if (fds[1].revents) {
            auto topics = s.take();
            if (topics.contains("disconnect") || topics.contains("device:" + to_string(s.user.device)))
                break;
            if (oidcEnabled() && topics.contains("catalog"))
                ws.frame(R"({"type":"access"})");
            bool changed = topics.contains("review:" + s.projectId);
            if (!s.projectId.empty() && (topics.contains("catalog") || topics.contains(s.projectTopic))) {
                auto before = s.version;
                Session session;
                checkIdentity(session.db(), s.user.device);
                s.refresh(session.db());
                session.commit();
                changed |= s.version != before;
            }
            if (changed)
                s.recheck();
            if (changed)
                ws.frame(Json{{"type", "projects"}, {"project", s.projectId}}.dump());
            for (auto &t : topics) {
                if (t == "demo" || t == "settings")
                    ws.frame(Json{{"type", t}}.dump());
                if (t.starts_with("layer:")) {
                    if (delayed.empty())
                        flush = Clock::now() + std::chrono::milliseconds(750 + (s.fd * 137) % 501);
                    delayed.insert(t);
                }
            }
        }
        if (Clock::now() >= flush) {
            s.recheck();
            for (auto &topic : delayed)
                if (s.topics.contains(topic))
                    ws.frame(Json{{"type", "layer"}, {"layer", topic.substr(6)}}.dump());
            delayed.clear();
            flush = Clock::time_point::max();
        }
    }
}
} // namespace
static std::thread listenerThread, workerThread;
void stopEvents() {
    running = false;
    listening = false;
    wakePlugins();
    broadcast("disconnect");
    if (listenerThread.joinable())
        listenerThread.join();
    if (workerThread.joinable())
        workerThread.join();
}
void startEvents() {
    listenerThread = std::thread(listenLoop);
    workerThread = std::thread(pluginLoop);
    for (int i = 0; i < 200 && !listening; i++)
        std::this_thread::sleep_for(50ms);
    require(listening, "LISTEN failed");
}
Json connected() {
    std::lock_guard lock(guard);
    Json result = Json::array();
    for (auto *c : clients)
        if (!c->admin) {
            Strings layers;
            for (auto &t : c->topics)
                if (t.starts_with("layer:"))
                    layers.push_back(t.substr(6));
            result.push_back({{"device", c->user.device},
                              {"actor", c->user.actor},
                              {"project", c->projectId.empty() ? Json(nullptr) : Json(c->projectId)},
                              {"name", c->name},
                              {"layers", layers}});
        }
    return result;
}
void dashboardEvents(Channel &channel) {
    Client s;
    s.admin = true;
    {
        std::lock_guard lock(guard);
        clients.insert(&s);
    }
    channel.write("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: "
                  "no-store\r\nX-Accel-Buffering: no\r\nConnection: close\r\n\r\ndata: refresh\n\n");
    while (running) {
        pollfd f{s.fd, POLLIN, 0};
        int n = poll(&f, 1, 8000);
        if (n < 0 || s.take().contains("disconnect"))
            break;
        channel.write(n ? "data: refresh\n\n" : ": keepalive\n\n");
    }
}
void events(Channel &channel, const Request &req, Json &audit) {
    auto keys = req.values("Sec-WebSocket-Key"), origins = req.values("Origin"),
         upgrade = req.values("Upgrade");
    permit(origins.empty() || origins == Strings{origin} || origins == Strings{""});
    require(listening && keys.size() == 1 && keys[0].size() == 24 && upgrade.size() == 1 &&
                !strcasecmp(upgrade[0].c_str(), "websocket") &&
                req.values("Sec-WebSocket-Version") == Strings{"13"},
            "Invalid WebSocket upgrade");
    auto raw = unhex(hash(keys.front() + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11", EVP_sha1()));
    unsigned char accept[32]{};
    EVP_EncodeBlock(accept, reinterpret_cast<const unsigned char *>(raw.data()), raw.size());
    channel.write("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: "
                  "Upgrade\r\nSec-WebSocket-Accept: " +
                  string(reinterpret_cast<char *>(accept)) + "\r\n\r\n");
    channel.settimeout(8);
    try {
        Frames ws(channel);
        Client client;
        while (!ws.received)
            if (!ws.read())
                return;
        Clock::time_point expires;
        try {
            auto auth = Json::parse(ws.message);
            if (oidcEnabled() && !qgisServerUrl.empty() && origins == Strings{origin} &&
                auth.is_object() && auth.size() == 1 && auth.contains("project"))
                auth["token"] = browserToken(req);
            expires = client.authorize(auth);
        } catch (const Unauthorized &) {
            log("auth.failed", audit, true);
            ws.deny();
            return;
        } catch (...) {
            log("access.denied", audit, true);
            ws.deny();
            return;
        }
        audit.update({{"actor", client.user.actor}, {"device", client.user.device}, {"auth", "bearer"}});
        log("session.opened", audit);
        try {
            stream(ws, client, expires);
        } catch (...) {
        }
        audit["reason"] = Clock::now() >= expires ? "expired" : "disconnected";
        log("session.closed", audit);
    } catch (...) {
    }
}
} // namespace qc
