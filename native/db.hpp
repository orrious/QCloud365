#pragma once
#include <libpq-fe.h>
#include <nlohmann/json.hpp>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace qc {
using Json = nlohmann::json;
using std::string;
using Strings = std::vector<string>;

inline void require(bool valid, const char* message) {
    if (!valid) throw std::invalid_argument(message);
}

struct Forbidden : std::runtime_error { using runtime_error::runtime_error; };
struct Reused : std::runtime_error { using runtime_error::runtime_error; };
struct DatabaseError : std::runtime_error {
    string state;
    explicit DatabaseError(const char* code)
        : runtime_error("Database unavailable"), state(code ? code : "") {}
    bool constraint() const { return state.starts_with("22") || state.starts_with("23"); }
};

class Rows {
    std::unique_ptr<PGresult, decltype(&PQclear)> result;
public:
    explicit Rows(PGresult* p) : result(p, PQclear) {
        if (!p || (PQresultStatus(p) != PGRES_TUPLES_OK && PQresultStatus(p) != PGRES_COMMAND_OK))
            throw DatabaseError(p ? PQresultErrorField(p, PG_DIAG_SQLSTATE) : nullptr);
    }
    int size() const { return PQntuples(result.get()); }
    bool is_null(int row, int col) const {
        require(row>=0 && row<size() && col>=0 && col<PQnfields(result.get()), "Missing database result");
        return PQgetisnull(result.get(),row,col);
    }
    string at(int row = 0, int col = 0) const {
        require(row < size() && col < PQnfields(result.get()), "Missing database result");
        return PQgetisnull(result.get(), row, col) ? "null" : PQgetvalue(result.get(), row, col);
    }
};

// Borrow the request's exclusive libpq connection for the duration of one
// call. The caller owns BEGIN, authorization, commit, rollback and pool reset.
struct Transaction {
    PGconn* conn;
    explicit Transaction(uintptr_t pointer) : conn(reinterpret_cast<PGconn*>(pointer)) {
        if (!conn || PQtransactionStatus(conn) != PQTRANS_INTRANS ||
            !PQparameterStatus(conn, "client_encoding") ||
            string(PQparameterStatus(conn, "client_encoding")) != "UTF8")
            throw DatabaseError(nullptr);
    }
    Rows operator()(const string& query, const Strings& args = {}) const {
        std::vector<const char*> values;
        for (const auto& arg : args) {
            require(arg.find('\0') == string::npos, "Invalid parameter");
            values.push_back(arg.c_str());
        }
        return Rows(PQexecParams(conn, query.c_str(), values.size(), nullptr, values.data(),
                                 nullptr, nullptr, 0));
    }
    string quote(const string& identifier) const {
        std::unique_ptr<char, decltype(&PQfreemem)> result(
            PQescapeIdentifier(conn, identifier.data(), identifier.size()), PQfreemem);
        if (!result) throw DatabaseError(nullptr);
        return result.get();
    }
};

inline string join(const Strings& items) {
    string result;
    for (const auto& item : items) {
        if (!result.empty()) result += ',';
        result += item;
    }
    return result;
}
}
