#include "channel.hpp"
#include <boost/beast/http.hpp>
#include <openssl/err.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

namespace qc {
namespace http = boost::beast::http;
using namespace std::chrono;

Strings Request::values(const string& name) const {
    Strings result;
    for (const auto& [key,value] : fields)
        if (boost::beast::iequals(key,name)) result.push_back(value);
    return result;
}

Channel::~Channel() {
    if (tls) SSL_shutdown(tls.get());
    close(fd);
}

void Channel::wait(bool writing, Clock::time_point deadline) {
    pollfd item{fd,short(writing ? POLLOUT : POLLIN),0};
    for (;;) {
        auto left = ceil<milliseconds>(deadline-Clock::now()).count();
        if (left<=0) throw Disconnected("Connection timeout");
        int ready = poll(&item,1,int(left));
        if (ready>0) return;
        if (!ready || errno!=EINTR) throw Disconnected("Connection closed");
    }
}

string Channel::receive(size_t size, Clock::time_point deadline) {
    string chunk(size,'\0');
    for (;;) {
        ERR_clear_error();
        int n = tls ? SSL_read(tls.get(),chunk.data(),int(size)) : recv(fd,chunk.data(),size,0);
        if (n>0) {
            chunk.resize(n);
            return chunk;
        }
        if (tls) {
            int error = SSL_get_error(tls.get(),n);
            if (error==SSL_ERROR_ZERO_RETURN) return {};
            if (error!=SSL_ERROR_WANT_READ && error!=SSL_ERROR_WANT_WRITE)
                throw Disconnected("TLS read failed");
            wait(error==SSL_ERROR_WANT_WRITE,deadline);
        } else {
            if (!n) return {};
            if (errno!=EAGAIN && errno!=EINTR) throw Disconnected("Read failed");
            wait(false,deadline);
        }
    }
}

Request Channel::start(SSL_CTX* context) {
    const auto deadline = Clock::now()+seconds(timeout);
    if (context) {
        tls.reset(SSL_new(context));
        if (!tls || !SSL_set_fd(tls.get(),fd)) throw Disconnected("TLS setup failed");
        for (;;) {
            ERR_clear_error();
            int n = SSL_accept(tls.get());
            if (n==1) break;
            int error = SSL_get_error(tls.get(),n);
            if (error!=SSL_ERROR_WANT_READ && error!=SSL_ERROR_WANT_WRITE)
                throw Disconnected("TLS handshake failed");
            wait(error==SSL_ERROR_WANT_WRITE,deadline);
        }
    }
    http::request_parser<http::empty_body> parser;
    parser.header_limit(32768);
    // This parser only reads headers. Route-specific limits are enforced
    // before reading the body, including the authenticated project upload.
    parser.body_limit(importBodyLimit);
    while (!parser.is_header_done()) {
        auto chunk = receive(8192,deadline);
        if (chunk.empty()) throw Disconnected("Closed before request");
        buffered += chunk;
        boost::system::error_code ec;
        auto used = parser.put(boost::asio::buffer(buffered),ec);
        require(!ec || ec==http::error::need_more,"Malformed request");
        buffered.erase(0,used);
    }
    const auto& req = parser.get();
    Request result{string(req.method_string()),string(req.target()),{}};
    require(result.target.starts_with("/") && result.target.find_first_not_of(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~:/?#[]@!$&'()*+,;=%")==string::npos,
        "Invalid request target");
    for (const auto& field : req) {
        require(result.fields.size()<100,"Too many headers");
        result.fields.emplace_back(string(field.name_string()),string(field.value()));
    }
    require(result.values("Content-Length").size()<=1 && result.values("Transfer-Encoding").empty(),
            "Invalid request framing");
    result.length = parser.content_length().value_or(0);
    return result;
}

string Channel::read(size_t size, bool exact) {
    const auto deadline = Clock::now()+seconds(timeout);
    string result = buffered.substr(0,size);
    buffered.erase(0,result.size());
    if(exact && size>65536) result.reserve(size);
    while (result.size()<size && (exact || result.empty())) {
        auto chunk = receive(std::min<size_t>(size-result.size(),65536),deadline);
        if (chunk.empty()) break;
        result += chunk;
    }
    return result;
}

void Channel::write(std::string_view data) {
    const auto deadline = Clock::now()+seconds(timeout);
    while (!data.empty()) {
        ERR_clear_error();
        int n = tls ? SSL_write(tls.get(),data.data(),int(std::min<size_t>(data.size(),INT_MAX)))
                    : send(fd,data.data(),data.size(),MSG_NOSIGNAL);
        if (n>0) {
            data.remove_prefix(n);
        } else if (tls) {
            int error = SSL_get_error(tls.get(),n);
            if (error!=SSL_ERROR_WANT_READ && error!=SSL_ERROR_WANT_WRITE)
                throw Disconnected("TLS write failed");
            wait(error==SSL_ERROR_WANT_WRITE,deadline);
        } else {
            if (errno!=EAGAIN && errno!=EINTR) throw Disconnected("Write failed");
            wait(true,deadline);
        }
    }
}

void Channel::respond(int status, const Route& route, const string& type, std::string_view data) {
    string head = "HTTP/1.1 "+std::to_string(status)+" "+string(http::obsolete_reason(http::status(status)))+
                  "\r\nConnection: close\r\n";
    for (const auto& [key,value] : route.headers(status,type,data.size()))
        head += key+": "+value+"\r\n";
    write(head+"\r\n");
    write(data);
}
}
