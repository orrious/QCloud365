#pragma once
#include "http.hpp"
#include <openssl/ssl.h>
#include <chrono>

namespace qc {
struct Disconnected : std::runtime_error { using runtime_error::runtime_error; };
struct Request {
    string method, target;
    std::vector<std::pair<string,string>> fields;
    size_t length = 0;
    Strings values(const string& name) const;
};

// One owner per accepted connection. Bytes read past the header must survive
// the transition to a request body or the first WebSocket frame.
class Channel {
    using Clock = std::chrono::steady_clock;
    int fd;
    std::unique_ptr<SSL,decltype(&SSL_free)> tls{nullptr,SSL_free};
    string buffered;
    int timeout = 15;
    void wait(bool writing, Clock::time_point deadline);
    string receive(size_t size, Clock::time_point deadline);
public:
    explicit Channel(int socket) : fd(socket) {}
    ~Channel();
    int fileno() const { return fd; }
    void settimeout(int seconds) { timeout = seconds; }
    bool pending() const { return !buffered.empty() || (tls && SSL_pending(tls.get())); }
    Request start(SSL_CTX* context);
    string read(size_t size, bool exact);
    void write(std::string_view data);
    void respond(int status, const Route& route, const string& type, std::string_view data);
};
}
