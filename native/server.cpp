#include "channel.hpp"
#include "access.hpp"
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <arpa/inet.h>
#include <poll.h>
#include <unistd.h>
#include <atomic>
#include <list>
#include <thread>

namespace qc {
namespace py = pybind11;
namespace {
struct Descriptor {
    int fd;
    ~Descriptor() { if (fd>=0) close(fd); }
};

class Server {
    Descriptor listener{socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC|SOCK_NONBLOCK,0)};
    std::unique_ptr<SSL_CTX,decltype(&SSL_CTX_free)> context{nullptr,SSL_CTX_free};
    string host, origin, password;
    bool proxy;
    Strings plugins;
    py::object factory, audit;
    std::atomic<bool> stopped{false};
    struct Worker {
        std::atomic<bool> done{false};
        std::weak_ptr<Channel> channel;
        std::jthread thread;
    };
    std::list<Worker> workers;

    void dispatch(const std::shared_ptr<Channel>& channel, const Request& req) {
        auto match = route(req.method,req.target,plugins);
        // TLS clients can send the body in a separate record, even for a
        // ticket request or a request that will fail authentication. Consume
        // the bounded record before replying so close cannot reset the peer.
        require(req.length<=(match.body==Route::Body::settings ? 2048u : 65536u),"Upload too large");
        string payload = channel->read(req.length,true);
        py::gil_scoped_acquire lock;
        py::list fields;
        for (const auto& [key,value] : req.fields) {
            auto text = py::reinterpret_steal<py::str>(PyUnicode_DecodeLatin1(value.data(),value.size(),nullptr));
            fields.append(py::make_tuple(key,text));
        }
        auto app = factory(channel,req.method,req.target,fields,match);
        auto reject = [&](int status) { app.attr("send")(status,py::dict()); };
        if (req.values("Host")!=Strings{host} ||
            (proxy && req.values("X-Forwarded-Proto")!=Strings{"https"})) return reject(403);
        if (req.method!="GET" && req.method!="POST") return reject(405);
        const auto& op = match.endpoint;
        if (match.management) {
            auto auth = req.values("Authorization");
            if (auth.size()!=1 || !admin_authorized(auth.front(),password)) return reject(401);
            app.attr("admin_authenticated")();
        }
        if (op=="client_events" || op=="dashboard_events" || op=="archive" || op=="timeline_page") {
            app.attr(("on_"+op).c_str())();
            return;
        }
        try {
            require(payload.size()==req.length,"Incomplete request body");
            match.body_size(req.values("Content-Length"),false,req.values("Origin"),
                                          req.values("X-oneQGIS"),origin);
        } catch (const std::invalid_argument& error) {
            py::dict body;
            body["error"] = error.what();
            app.attr("send")(400,body);
            return;
        }
        app.attr("payload") = py::bytes(payload);
        // Only names produced by the native route allowlist can select a
        // callback. The transaction adapter commits before sending a reply.
        string callback = match.management ? "management" : op;
        app.attr("transaction")(app.attr(("on_"+callback).c_str()));
    }

    void handle(const std::shared_ptr<Channel>& channel) {
        try {
            auto request = channel->start(context.get());
            dispatch(channel,request);
        } catch (const Disconnected&) {
            return;
        } catch (const std::invalid_argument&) {
            try { channel->respond(400,Route{},"json","{}"); } catch (const Disconnected&) {}
            py::gil_scoped_acquire lock;
            audit("http.protocol_error",py::arg("warning")=true);
        } catch (py::error_already_set& error) {
            py::gil_scoped_acquire lock;
            bool disconnected = error.matches(PyExc_OSError);
            error.restore();
            PyErr_Clear();
            if (!disconnected) audit("request.error",py::arg("warning")=true);
        }
    }

    void serve() {
        while (!stopped) {
            workers.remove_if([](const Worker& worker){return worker.done.load();});
            pollfd item{listener.fd,POLLIN,0};
            int ready = poll(&item,1,200);
            if (ready<0 && errno==EINTR) continue;
            if (ready<0) throw std::system_error(errno,std::generic_category());
            if (ready>0 && !stopped) {
                int fd = accept4(listener.fd,nullptr,nullptr,SOCK_CLOEXEC|SOCK_NONBLOCK);
                if (fd<0) {
                    if (errno==EAGAIN || errno==EINTR || errno==ECONNABORTED) continue;
                    throw std::system_error(errno,std::generic_category());
                }
                auto channel = std::make_shared<Channel>(fd);
                if (workers.size()>=256) continue;
                auto& worker = workers.emplace_back();
                worker.channel = channel;
                worker.thread = std::jthread([this,channel,&worker] {
                    try { handle(channel); }
                    catch (...) {
                        py::gil_scoped_acquire lock;
                        try { audit("request.error",py::arg("warning")=true); } catch (...) {}
                    }
                    worker.done = true;
                });
            }
            py::gil_scoped_acquire lock;
            if (PyErr_CheckSignals()!=0) throw py::error_already_set();
        }
    }

    void drain() {
        stopped = true;
        for (auto& worker : workers)
            if (auto active = worker.channel.lock()) ::shutdown(active->fileno(),SHUT_RDWR);
        workers.clear();
        close(std::exchange(listener.fd,-1));
    }

public:
    Server(const string& address, unsigned short port, py::object transport, const string& secret,
           Strings archives, py::object handler, py::object logger)
        : host(transport.attr("host").cast<string>()),origin(transport.attr("origin").cast<string>()),
          password(secret),proxy(transport.attr("proxy").cast<bool>()),plugins(std::move(archives)),
          factory(std::move(handler)),audit(std::move(logger)) {
        auto cert = transport.attr("cert").cast<string>();
        if (!cert.empty()) {
            auto key = transport.attr("key").cast<string>();
            context.reset(SSL_CTX_new(TLS_server_method()));
            require(context && SSL_CTX_set_min_proto_version(context.get(),TLS1_2_VERSION) &&
                    SSL_CTX_use_certificate_chain_file(context.get(),cert.c_str())==1 &&
                    SSL_CTX_use_PrivateKey_file(context.get(),key.c_str(),SSL_FILETYPE_PEM)==1 &&
                    SSL_CTX_check_private_key(context.get())==1,"Invalid TLS configuration");
        }
        sockaddr_in bind_to{};
        bind_to.sin_family = AF_INET;
        bind_to.sin_port = htons(port);
        require(inet_pton(AF_INET,address.c_str(),&bind_to.sin_addr)==1,"Invalid listen address");
        int yes = 1;
        if (listener.fd<0 || setsockopt(listener.fd,SOL_SOCKET,SO_REUSEADDR,&yes,sizeof(yes)) ||
            ::bind(listener.fd,reinterpret_cast<sockaddr*>(&bind_to),sizeof(bind_to)) || listen(listener.fd,128))
            throw std::system_error(errno,std::generic_category());
    }
    unsigned short port() const {
        sockaddr_in address{};
        socklen_t size = sizeof(address);
        if (getsockname(listener.fd,reinterpret_cast<sockaddr*>(&address),&size))
            throw std::system_error(errno,std::generic_category());
        return ntohs(address.sin_port);
    }
    void run() {
        py::gil_scoped_release release;
        try { serve(); } catch (...) { drain(); throw; }
        drain();
    }
    void stop() { stopped = true; }
};
}

void bind_server(py::module_& module) {
    py::register_exception<Disconnected>(module,"Disconnected",PyExc_OSError);
    py::class_<Channel,std::shared_ptr<Channel>>(module,"Channel")
        .def("fileno",&Channel::fileno)
        .def("settimeout",&Channel::settimeout)
        .def("pending",&Channel::pending)
        .def("read1",[](Channel& channel,size_t length) {
            string data;
            { py::gil_scoped_release release; data = channel.read(length,false); }
            return py::bytes(data);
        })
        .def("write",[](Channel& channel,py::buffer value) {
            auto buffer = value.request();
            require(buffer.ndim==1 && buffer.itemsize==1 && buffer.strides[0]==1,"Invalid frame");
            std::string_view data(static_cast<char*>(buffer.ptr),buffer.size);
            py::gil_scoped_release release;
            channel.write(data);
        })
        .def("respond",[](Channel& channel,int status,const Route& route,const string& type,py::bytes value) {
            std::string_view data(PyBytes_AS_STRING(value.ptr()),PyBytes_GET_SIZE(value.ptr()));
            py::gil_scoped_release release;
            channel.respond(status,route,type,data);
        });
    py::class_<Server>(module,"Server")
        .def(py::init<const string&,unsigned short,py::object,const string&,Strings,py::object,py::object>())
        .def_property_readonly("port",&Server::port)
        .def("serve_forever",&Server::run)
        .def("shutdown",&Server::stop);
}
}
