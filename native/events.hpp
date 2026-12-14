#pragma once
#include <poll.h>
#include <sys/eventfd.h>
#include <unistd.h>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <optional>
#include <random>
#include <set>
#include <system_error>
#include <pybind11/stl.h>

namespace qc {
namespace py = pybind11;
using Topics = std::set<std::string>;

// One eventfd per authenticated stream. State transitions run under the GIL.
// Only poll releases it. Notifications cannot accumulate unbounded wake bytes.
class Stream {
    int fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    Topics pending, delayed;
    std::optional<double> deadline;
    static double now() {
        timespec ts{};
        clock_gettime(CLOCK_MONOTONIC, &ts);
        return ts.tv_sec + ts.tv_nsec * 1e-9;
    }
public:
    Stream() {
        if (fd<0) throw std::system_error(errno,std::generic_category());
    }
    Stream(const Stream&) = delete;
    Stream& operator=(const Stream&) = delete;
    ~Stream() { close(); }
    void close() {
        if (fd>=0) ::close(fd);
        fd = -1;
    }
    std::optional<double> flush_at() const { return deadline; }
    void push(const std::string& topic) {
        bool layer = topic.starts_with("layer:");
        if (layer) {
            delayed.insert(topic);
            if (deadline) return;
            static thread_local std::mt19937 rng(std::random_device{}());
            deadline = now() + std::uniform_real_distribution<>(0.75,1.25)(rng);
        }
        if (pending.empty()) {
            while (eventfd_write(fd,1)<0)
                if (errno!=EINTR) throw std::system_error(errno,std::generic_category());
        }
        pending.insert(layer ? "batch" : topic);
    }
    Topics take() {
        eventfd_t count;
        while (eventfd_read(fd,&count)<0)
            if (errno!=EINTR) throw std::system_error(errno,std::generic_category());
        return std::exchange(pending,{});
    }
    std::vector<std::string> due(double when, const Topics& authorized) {
        std::vector<std::string> ready;
        if (!deadline || *deadline>when) return ready;
        deadline.reset();
        std::set_intersection(delayed.begin(),delayed.end(),authorized.begin(),authorized.end(),
                              std::back_inserter(ready));
        delayed.clear();
        return ready;
    }
    void run(int socket, double lifetime, py::object peer) {
        const double expires = now()+lifetime;
        double heartbeat = now()+8;
        peer.attr("send_hint")("ready");
        while (peer.attr("listening")().cast<bool>()) {
            double start = now();
            if (start>=expires) return;
            if (start>=heartbeat) {
                if (!peer.attr("heartbeat")().cast<bool>()) return;
                heartbeat = start+8;
            }
            double wake = std::min({expires,heartbeat,deadline.value_or(heartbeat)});
            pollfd fds[] = {{socket,POLLIN,0},{fd,POLLIN,0}};
            bool buffered = peer.attr("buffered")().cast<bool>();
            int rc;
            {
                py::gil_scoped_release unlocked;
                rc = poll(fds,2,buffered ? 0 : std::max(0,int(std::ceil((wake-start)*1000))));
                if (rc<0 && errno!=EINTR) throw std::system_error(errno,std::generic_category());
            }
            if (rc<0) continue;
            if (now()>=expires || !peer.attr("listening")().cast<bool>()) return;
            if ((buffered || fds[0].revents) && !peer.attr("receive")().cast<bool>()) return;
            if (fds[1].revents && !peer.attr("dispatch")(take()).cast<bool>()) return;
            if (deadline && now()>=*deadline) {
                for (auto& topic : due(now(),peer.attr("topics").cast<Topics>()))
                    peer.attr("send_hint")("layer",topic.substr(6));
            }
        }
    }
};

inline void bind_events(py::module_& module) {
    py::class_<Stream>(module,"Stream")
        .def(py::init<>())
        .def_property_readonly("flush_at",&Stream::flush_at)
        .def("close",&Stream::close)
        .def("push",&Stream::push)
        .def("take",&Stream::take)
        .def("due",&Stream::due)
        .def("run",&Stream::run);
}
}
