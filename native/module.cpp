#include "access.hpp"
#include "db.hpp"
#include <pybind11/pybind11.h>
#include "events.hpp"

namespace py = pybind11;
namespace qc {
string exchange(uintptr_t, const string&, const string&, const string&, bool);
void resolve_change(uintptr_t,const string&,const string&,int,const string&);

PYBIND11_MODULE(_oneqgis, module) {
    bind_events(module);
    py::register_exception<Unauthorized>(module,"Unauthorized");
    using Release = py::call_guard<py::gil_scoped_release>;
    module.def("admin_authorized",&admin_authorized);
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
    module.def("exchange", [](uintptr_t conn, const string& spec, const string& payload,
                              const string& actor, bool editable) {
        string reply;
        {
            py::gil_scoped_release unlocked;
            reply = exchange(conn,spec,payload,actor,editable);
        }
        return py::bytes(reply);
    });
    module.def("resolve_change",&resolve_change,py::call_guard<py::gil_scoped_release>());
}
}
