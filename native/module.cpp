#include "http.hpp"
#include "timeline.hpp"
#include "access.hpp"
#include "db.hpp"
#include <pybind11/pybind11.h>
#include "events.hpp"

namespace py = pybind11;
namespace qc {
void bind_server(py::module_&);
string exchange(uintptr_t, const string&, const string&, const string&, bool);
void resolve_group(uintptr_t,const string&,const string&,const string&);

PYBIND11_MODULE(_oneqgis, module) {
    bind_events(module);
    bind_server(module);
    py::class_<Route>(module,"Route")
        .def_readonly("endpoint",&Route::endpoint)
        .def_readonly("ref",&Route::ref)
        .def_readonly("label",&Route::label)
        .def_readonly("management",&Route::management)
        .def_readonly("guarded",&Route::guarded)
        .def("body_size",&Route::body_size)
        .def("headers",&Route::headers);
    module.def("route",&route);
    py::register_exception<Unauthorized>(module,"Unauthorized");
    using Release = py::call_guard<py::gil_scoped_release>;
    module.def("dashboard",&dashboard,Release());
    module.def("update_settings",&update_settings,py::arg("conn"),py::arg("name"),
               py::arg("enabled").noconvert(),Release());
    module.def("authenticate",&authenticate,Release());
    module.def("manage",&manage,Release());
    module.def("package_name",&package_name);
    module.def("ticket",&ticket,Release());
    module.def("redeem",&redeem,Release());
    module.def("catalog",&catalog,Release());
    module.def("resolve",&resolve,Release());
    module.def("grant",&grant,Release());
    module.def("register_layers",&register_layers,Release());
    py::register_exception<Reused>(module,"Reused");
    py::register_exception<Forbidden>(module,"Forbidden");
    py::register_exception_translator([](std::exception_ptr ptr) {
        try {
            if (ptr) std::rethrow_exception(ptr);
        } catch (const Json::exception&) {
            PyErr_SetString(PyExc_ValueError,"Invalid JSON or exchange fields");
        } catch (const DatabaseError& error) {
            PyErr_SetString(PyExc_RuntimeError,error.state.c_str());
        }
    });
    module.def("exchange", [](uintptr_t conn, const Strings& schemas, int64_t device,
                              const string& layer, const string& payload,
                              const string& actor, bool editable) {
        string reply;
        {
            py::gil_scoped_release unlocked;
            reply = exchange(conn,resolve(conn,schemas,device,layer),payload,actor,editable);
        }
        return py::bytes(reply);
    });
    module.def("pending",&pending,Release());
    module.def("history",&history,Release());
    module.def("preview",&preview,Release());
    module.def("proposals",&proposals,Release());
    module.def("feature_state",&feature_state,Release());
    module.def("begin_review",&begin_review,Release());
    module.def("finish_edit",&finish_edit,Release());
    module.def("finish_decision",&finish_decision,Release());
    module.def("resolve_group",&resolve_group,py::call_guard<py::gil_scoped_release>());
}
}
