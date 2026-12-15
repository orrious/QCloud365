#include "access.hpp"
#include "http.hpp"
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <chrono>
#include <cmath>
#include <semaphore>

namespace qc {
namespace py = pybind11;
string exchange(uintptr_t,const string&,const string&,const string&,bool);

namespace {
struct Busy : std::runtime_error { using runtime_error::runtime_error; };
struct Paused : std::runtime_error { using runtime_error::runtime_error; };
struct RequestError : std::runtime_error { using runtime_error::runtime_error; };

// Keep a single budget for native requests, remaining Python operations and
// WebSocket authorization. Only the wait releases the GIL around the free list.
// The connection factory and reset can themselves release it during I/O.
class Pool {
    std::counting_semaphore<256> available{0};
    std::chrono::duration<double> timeout;
    std::vector<py::object> idle;
    py::object connect;

public:
    Pool(int size,double seconds,py::object factory) : timeout(seconds),connect(std::move(factory)) {
        require(size>=1 && size<=256,"ONEQGIS_POOL_SIZE must be between 1 and 256");
        require(std::isfinite(seconds) && seconds>=0 && seconds<=3600,"Invalid pool timeout");
        idle.reserve(size);
        available.release(size);
    }

    py::object acquire() {
        {
            py::gil_scoped_release release;
            if (!available.try_acquire_for(timeout)) throw Busy("Request capacity reached");
        }
        try {
            if (!idle.empty()) {
                auto db = std::move(idle.back());
                idle.pop_back();
                if (!db.attr("closed").cast<int>()) return db;
            }
            return connect();
        } catch (...) {
            available.release();
            throw;
        }
    }

    void put(py::object db) noexcept {
        try {
            if (!db.attr("closed").cast<int>()) {
                db.attr("reset")();
                idle.push_back(std::move(db));
            }
        } catch (...) {
            // Never return an unclean session or mask a transaction error.
            try { db.attr("close")(); } catch (...) {}
        }
        available.release();
    }
};

class Lease {
    std::shared_ptr<Pool> pool;
    py::object db;
public:
    explicit Lease(std::shared_ptr<Pool> owner) : pool(std::move(owner)) {}
    Lease(const Lease&) = delete;
    ~Lease() { release(); }
    py::object acquire() {
        require(!db,"Connection already checked out");
        db = pool->acquire();
        return db;
    }
    void release() {
        if (db) pool->put(std::move(db));
    }
};

constexpr auto settings = "SET LOCAL statement_timeout = '10s'; SET LOCAL lock_timeout = '3s'";

void authorize(uintptr_t connection, const Route& route, const Strings& headers, Device& user) {
    if (!route.management && route.endpoint!="ready" && route.endpoint!="download")
        user = authenticate(connection,headers);
    if (route.guarded) {
        Transaction db(connection);
        if (db("SELECT enabled FROM oneqgis.project FOR SHARE").at()!="t")
            throw Paused("Synchronization paused");
    }
}

// These endpoints run entirely on an idle, exclusively leased PGconn.
// Do not mix psycopg2 cursor operations with the explicit libpq transaction.
string direct(PGconn* conn, const Route& route, const Strings& schemas, const Strings& headers,
              const string& payload, Device& user, int& status) {
    if (PQtransactionStatus(conn)!=PQTRANS_IDLE) throw DatabaseError(nullptr);
    auto pointer = reinterpret_cast<uintptr_t>(conn);
    try {
        Rows begin(PQexec(conn,(string("BEGIN; ")+settings).c_str()));
        authorize(pointer,route,headers,user);
        const auto& [device,actor,editable] = user;
        string reply;
        if (route.endpoint=="ready") {
            Transaction db(pointer);
            if (!db("SELECT 1 FROM oneqgis.project LIMIT 1").size()) status = 503;
            reply = "{}";
        } else if (route.endpoint=="layer_sync") {
            reply = exchange(pointer,resolve(pointer,schemas,device,route.ref),payload,actor,editable);
        } else {
            OptionalText layer;
            if (route.endpoint=="layer_tickets") {
                resolve(pointer,schemas,device,route.ref);
                layer = route.ref;
            }
            reply = Json{{"path",ticket(pointer,device,layer,std::nullopt)}}.dump();
        }
        if (PQtransactionStatus(conn)!=PQTRANS_INTRANS) throw DatabaseError(nullptr);
        Rows commit(PQexec(conn,"COMMIT"));
        return reply;
    } catch (...) {
        if (PQtransactionStatus(conn)!=PQTRANS_IDLE) PQclear(PQexec(conn,"ROLLBACK"));
        throw;
    }
}

void identity(py::object app,const Device& user) {
    const auto& [device,actor,editable] = user;
    if (!device) return;
    app.attr("device") = device;
    app.attr("actor") = actor;
    app.attr("editable") = editable;
    auto fields = app.attr("context").cast<py::dict>();
    fields["device"] = device;
    fields["actor"] = actor;
    fields["auth"] = "bearer";
}

py::object execute(std::shared_ptr<Pool> pool,py::object app,const Strings& schemas,const Strings& headers) {
    auto route = app.attr("route").cast<Route>();
    const auto& op = route.endpoint;
    Lease lease(std::move(pool));
    auto db = lease.acquire();
    auto pointer = db.attr("pgconn_ptr").cast<uintptr_t>();
    Device user{};
    try {
        if (op=="ready" || op=="layer_sync" || op=="layer_tickets" || op=="demo_ticket") {
            auto payload = app.attr("payload").cast<string>();
            int status = 200;
            string reply;
            {
                py::gil_scoped_release release;
                reply = direct(reinterpret_cast<PGconn*>(pointer),route,schemas,headers,payload,user,status);
            }
            identity(app,user);
            app.attr("status") = status;
            return py::bytes(reply);
        }

        // Let the driver open transactions used by Python callbacks so that
        // cursor state and the borrowed libpq handle always agree.
        auto cursor = db.attr("cursor")();
        try {
            cursor.attr("execute")(settings);
            {
                py::gil_scoped_release release;
                authorize(pointer,route,headers,user);
            }
            identity(app,user);
            string callback = route.management ? "on_management" : "on_"+op;
            auto result = app.attr(callback.c_str())(cursor);
            cursor.attr("close")();
            if (PQtransactionStatus(reinterpret_cast<PGconn*>(pointer))!=PQTRANS_INTRANS)
                throw DatabaseError(nullptr);
            db.attr("commit")();
            return result;
        } catch (...) {
            try { db.attr("rollback")(); } catch (...) { db.attr("close")(); }
            throw;
        }
    } catch (const DatabaseError& error) {
        identity(app,user);
        throw RequestError(error.state);
    } catch (...) {
        identity(app,user);
        throw;
    }
}
}

void bind_pool(py::module_& module) {
    py::register_exception<Busy>(module,"Busy",py::module_::import("psycopg2").attr("OperationalError").ptr());
    py::register_exception<Paused>(module,"Paused");
    py::register_exception<RequestError>(module,"RequestError");
    py::class_<Lease>(module,"Lease")
        .def("__enter__",&Lease::acquire)
        .def("__exit__",[](Lease& lease,py::args){lease.release();});
    py::class_<Pool,std::shared_ptr<Pool>>(module,"Pool")
        .def(py::init<int,double,py::object>())
        .def("borrow",[](std::shared_ptr<Pool> pool){return std::make_unique<Lease>(std::move(pool));})
        .def("execute",&execute);
}
}
