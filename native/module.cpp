#include "db.hpp"
#include <pybind11/pybind11.h>
#include "events.hpp"

namespace py = pybind11;
namespace qc {
string exchange(uintptr_t, const string&, const string&, const string&, bool);
void resolve_change(uintptr_t,const string&,const string&,int,const string&);

PYBIND11_MODULE(_qc365, module) {
    bind_events(module);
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
