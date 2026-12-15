#include "app.hpp"
namespace qc {
namespace {
void valid(const Json &v) {
    if (v.is_null())
        return;
    require(v.is_array() && v.size() == 4 && v[0].is_string() && v[1].is_string() && v[2].is_number() &&
                v[3].is_number() && std::abs(v[2].get<double>()) <= 180 && std::abs(v[3].get<double>()) <= 90,
            "Invalid point");
}
Json patch(Json v, const Json &fields) {
    require(!v.is_null() && fields.is_object() && !fields.empty(), "Invalid patch");
    for (auto &[k, x] : fields.items()) {
        if (k == "owner")
            v[0] = x;
        else if (k == "status")
            v[1] = x;
        else if (k == "geometry" && x.is_array() && x.size() == 2) {
            v[2] = x[0];
            v[3] = x[1];
        } else
            throw std::invalid_argument("Invalid field");
    }
    valid(v);
    return v;
}
void revision(const Json &r) {
    require(r.is_number_integer() && r >= 0 && r <= INT_MAX, "Invalid revision");
}
struct Stage {
    string key, id;
    Json remote, local, value;
    int base = 0, rev = 0;
    Strings conflicts;
    void merge(const Json &observed) {
        value = remote;
        if (local == observed || local == remote)
            return;
        if (remote == observed) {
            value = local;
            return;
        }
        if (local.is_null() || remote.is_null() || observed.is_null()) {
            conflicts.push_back("deletion");
            return;
        }
        for (int i = 0; i < 3; ++i) {
            auto equal = [&](const Json &a, const Json &b) {
                return a[i] == b[i] && (i != 2 || a[3] == b[3]);
            };
            if (equal(local, observed))
                continue;
            if (!equal(remote, observed) && !equal(remote, local))
                conflicts.push_back(i == 0 ? "owner" : i == 1 ? "status" : "geometry");
            else {
                value[i] = local[i];
                if (i == 2)
                    value[3] = local[3];
            }
        }
    }
};
} // namespace
void validateDemo(const Json &body, const Strings &clients) {
    require(includes(clients, str(body, "client")), "invalid client");
    require(body.at("points").size() == 2, "expected two slots");
    for (string k : {"1", "2"}) {
        const auto &e = body.at("points").at(k);
        revision(e.at("rev"));
        valid(e.at("v"));
    }
}
#ifdef ONEQGIS_REPLAY
Json mergeTest(const Json &data) {
    Stage stage;
    stage.local = data.at(1);
    stage.remote = data.at(2);
    stage.merge(data.at(0));
    return Json::array({stage.value, stage.conflicts});
}
#endif
Json demo(Transaction db, const User &user, const Json &body, bool modern, const Strings &clients) {
    string client = str(body, "client");
    require(includes(clients, client), "invalid client");
    if (modern && !body.contains("edits")) {
        const auto &known = body.at("known");
        require(body.size() == 3 && known.is_object(), "Invalid pull");
        for (auto &rev : known)
            revision(rev);
        revision(body.at("conflict"));
        return Json::parse(db(R"(SELECT json_build_object('points',coalesce((SELECT json_object_agg(uid,
            json_build_object('rev',rev,'v',value,'ephemeral_id',ephemeral_id::text)) FROM
            (SELECT DISTINCT ON(uid) * FROM oneqgis.history ORDER BY uid,rev DESC) h
            WHERE rev>coalesce(($1::jsonb->>uid)::int,0)),'{}'),'conflicts',coalesce((SELECT json_agg(
            json_build_object('id',id,'uid',uid,'fields',fields,'ephemeral_id',ephemeral_id::text) ORDER BY id)
            FROM oneqgis.conflicts WHERE id>$2),'[]')))",
                              {known.dump(), body.at("conflict").dump()})
                               .at());
    }
    Set ids, keys;
    Json edits = Json::array();
    if (modern) {
        permit(user.editable);
        edits = body.at("edits");
        require(body.size() == 2 && edits.is_array() && edits.size() && edits.size() <= 64, "Invalid edits");
        for (auto &e : edits) {
            auto id = str(e, "id");
            require(e.size() == 5 + e.count("expected") && uuid(id) && ids.insert(id).second &&
                        keys.insert(str(e, "uid")).second,
                    "Invalid edit");
        }
        if (auto prior = replay(db, ids, user.actor, body.dump()))
            return Json::parse(*prior);
        for (auto &key : keys)
            db("SELECT uid FROM oneqgis.points WHERE uid=$1 FOR UPDATE", {key});
    } else {
        validateDemo(body, clients);
        db("LOCK TABLE oneqgis.points IN SHARE ROW EXCLUSIVE MODE");
        for (string id : {"1", "2"}) {
            auto e = body.at("points").at(id);
            e["uid"] = id;
            edits.push_back(e);
        }
    }
    bool held = false;
    std::vector<Stage> staged;
    for (auto &e : edits) {
        Stage s;
        s.key = e.at("uid");
        revision(e.at("rev"));
        s.base = e.at("rev");
        auto row = db(R"(SELECT b.value,h.value,h.rev FROM oneqgis.history b JOIN oneqgis.history h USING(uid)
            WHERE b.uid=$1 AND b.rev=$2 ORDER BY h.rev DESC LIMIT 1)",
                      {s.key, to_string(s.base)});
        require(row.size(), "Unknown revision");
        auto old = Json::parse(row.at());
        s.remote = Json::parse(row.at(0, 1));
        s.rev = std::stoi(row.at(0, 2));
        if (modern) {
            s.id = e.at("id");
            auto &changes = e.at("changes");
            if (e.at("kind") == "delete")
                require(changes == Json::object(), "Invalid deletion");
            else {
                require(e.at("kind") == "update", "Invalid operation");
                s.local = patch(old, changes);
            }
            if (e.contains("expected")) {
                auto &expected = e.at("expected");
                require(expected.size() == (s.local.is_null() ? 3 : changes.size()),
                        "Invalid observed fields");
                for (auto &[key, _] : changes.items())
                    require(expected.contains(key), "Invalid observed field");
                old = patch(old, expected);
            }
        } else {
            s.local = e.at("v");
            valid(s.local);
            permit(user.editable || s.local == old);
        }
        s.merge(old);
        held |= !s.conflicts.empty();
        staged.push_back(s);
    }
    if (held)
        db("SELECT pg_advisory_xact_lock(365,2)");
    db("SELECT set_config('oneqgis.client',$1,true)", {user.actor});
    Json result;
    result["held"] = held;
    for (auto &s : staged) {
        string number;
        if ((modern && held) || !s.conflicts.empty()) {
            if (s.conflicts.empty())
                s.conflicts.push_back("group");
            auto r = db(R"(INSERT INTO oneqgis.conflicts(uid,base_rev,server_rev,proposal,fields,client,actor)
                SELECT $1,$2::int,$3::int,$4::jsonb,$5::text[],$6,$7 WHERE $8::boolean OR NOT EXISTS(
                SELECT FROM oneqgis.conflicts WHERE uid=$1 AND base_rev=$2 AND server_rev=$3 AND proposal=$4
                AND fields=$5 AND client=$6 AND actor=$7) RETURNING ephemeral_id)",
                        {s.key, to_string(s.base), to_string(s.rev), s.local.dump(),
                         "{" + join(s.conflicts) + "}", client, user.actor, modern ? "true" : "false"});
            if (r.size())
                number = r.at();
        }
        if (!(modern && held) && s.value != s.remote) {
            if (s.value.is_null())
                db("DELETE FROM oneqgis.points WHERE uid=$1", {s.key});
            else {
                require(!s.remote.is_null(), "Feature unavailable");
                db("UPDATE oneqgis.points SET "
                   "owner=$2,status=$3,geom=ST_SetSRID(ST_Point($4::float8,$5::float8),4326) WHERE uid=$1",
                   {s.key, s.value[0], s.value[1], s.value[2].dump(), s.value[3].dump()});
            }
            number = db("SELECT ephemeral_id FROM oneqgis.history WHERE uid=$1 AND rev=$2",
                        {s.key, to_string(++s.rev)})
                         .at();
        }
        if (modern) {
            if (number.empty())
                number = db("SELECT nextval('oneqgis.change_number')").at();
            result["ack"][s.id] = number;
            result["revisions"][s.key] = s.rev;
        } else
            result["points"][s.key] = {{"rev", s.rev}, {"v", s.value}};
    }
    if (modern)
        for (auto &id : ids)
            record(db, id, result["ack"][id], user.actor, body.dump(), result.dump());
    else {
        result.erase("held");
        result["conflicts"] =
            Json::parse(db("SELECT coalesce(json_agg(json_build_object('id',id,'uid',uid,'fields',fields) "
                           "ORDER BY id),'[]') FROM oneqgis.conflicts")
                            .at());
    }
    return result;
}
} // namespace qc
