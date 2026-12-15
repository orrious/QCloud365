#include <boost/asio.hpp>
#include <boost/beast/core.hpp>
#include <boost/beast/http.hpp>
#include <iostream>
#include <nlohmann/json.hpp>
#include <utility>

namespace http = boost::beast::http;
using tcp = boost::asio::ip::tcp;
using Json = nlohmann::json;

Json convert(const Json &request) {
    const auto &source = request.at("source");
    if (request.at("api") != 1)
        throw std::invalid_argument("api");
    if (request.at("entry") == "snapshot" && request.at("trigger") == "timeline") {
        const auto &snapshot = source.at("data");
        Json counts = Json::object();
        for (const auto &layer : snapshot.at("layers"))
            counts[layer.at("id").get<std::string>()] = layer.at("features").size();
        return {{"at", snapshot.at("at")}, {"counts", counts}};
    }
    if (request.at("entry") != "export" || source.at("format") != "survey-points")
        throw std::invalid_argument("request");
    auto features = Json::array();
    for (const auto &row : source.at("data")) {
        if (row.at("deleted") == true)
            continue;
        const auto &v = row.at("value");
        features.push_back(
            {{"type", "Feature"},
             {"id", row.at("id")},
             {"properties", {{"owner", v.at(0)}, {"status", v.at(1)}, {"revision", row.at("revision")}}},
             {"geometry", {{"type", "Point"}, {"coordinates", {v.at(2), v.at(3)}}}}});
    }
    return {{"type", "FeatureCollection"}, {"features", features}};
}
int main() {
    boost::asio::io_context io;
    tcp::acceptor listener(io, {tcp::v4(), 8080});
    for (;;) {
        auto client = listener.accept();
        timeval timeout{10, 0};
        for (int option : {SO_RCVTIMEO, SO_SNDTIMEO})
            setsockopt(client.native_handle(), SOL_SOCKET, option, &timeout, sizeof timeout);
        http::response<http::string_body> reply{http::status::bad_request, 11};
        reply.set(http::field::content_type, "application/json");
        reply.keep_alive(false);
        try {
            boost::beast::flat_buffer buffer;
            http::request_parser<http::string_body> parser;
            parser.body_limit(1048576);
            http::read(client, buffer, parser);
            auto &req = parser.get();
            if (req.method() == http::verb::post && req.target() == "/v1/run") {
                reply.body() = Json{{"data", convert(Json::parse(req.body()))}}.dump();
                reply.result(http::status::ok);
            }
        } catch (const std::exception &) {
            std::cerr << "Rejected plugin request\n";
        }
        reply.prepare_payload();
        boost::system::error_code ec;
        http::write(client, reply, ec);
    }
}
