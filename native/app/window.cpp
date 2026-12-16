#include "app.hpp"
#include "../visibility.hpp"

namespace qc {
namespace {
// Move the left edge only at committed timestamps. Keep the last state at
// that boundary for every feature and the last applicable project design.
Json trimWindow(const Json &input,size_t limit) {
    if (input.dump().size()<=limit) return input;
    const string start=input.at("start");
    Set boundaries;
    for (auto &d:input.at("designs"))
        if (d.at("at")>start) boundaries.insert(d.at("at"));
    for (auto &s:input.at("layers"))
        for (auto &e:s.at("events"))
            if (e.at("at")>start) boundaries.insert(e.at("at"));
    Strings times(boundaries.begin(),boundaries.end());
    Json best;
    size_t lo=0,hi=times.size();
    while (lo<hi) {
        auto mid=(lo+hi)/2;
        auto &stamp=times[mid];
        Json candidate=input;
        candidate["start"]=stamp;
        auto &designs=candidate["designs"];
        while (designs.size()>1 && designs[1].at("at")<=stamp) designs.erase(designs.begin());
        for (auto &s:candidate["layers"]) {
            auto &rows=s["events"];
            std::map<string,size_t> last;
            for (size_t i=0;i<rows.size();++i)
                if (rows[i].at("at")<=stamp) last[rows[i].at("uid")]=i;
            Json kept=Json::array();
            for (size_t i=0;i<rows.size();++i)
                if (rows[i].at("at")>stamp || last.at(rows[i].at("uid"))==i)
                    kept.push_back(std::move(rows[i]));
            rows=std::move(kept);
        }
        if (candidate.dump().size()<=limit) {
            best=std::move(candidate);
            hi=mid;
        } else lo=mid+1;
    }
    require(!best.is_null(),"Cache budget cannot fit the current baseline");
    return best;
}
}

// Only the final state of a transaction is visible. A tile exit is a membership
// change. Never expose the geometry outside the tile or call it a deletion.
Json offlineWindow(Transaction db, const User &user, const Project &p, const Json &options,
                   const string &start, const string &end) {
    const auto bounds = options.value("bbox", Json::array());
    if (options.contains("bbox")) {
        require(bounds.is_array() && bounds.size() == 4, "Expected WGS84 bounding box");
        for (auto &v : bounds)
            require(v.is_number(), "Invalid coordinate");
        require(bounds[0] >= -180 && bounds[1] >= -90 && bounds[2] <= 180 && bounds[3] <= 90 &&
                    bounds[0] < bounds[2] && bounds[1] < bounds[3], "Invalid WGS84 bounds");
    }
    auto versions = db(R"(
        SELECT to_char(stamp AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
               encode(content,'hex'),actor
        FROM oneqgis.timeline JOIN oneqgis.boundary USING(xid)
        WHERE topic=$1 AND kind='project' AND stamp<=$3 AND stamp>=coalesce((
            SELECT max(stamp) FROM oneqgis.timeline JOIN oneqgis.boundary USING(xid)
            WHERE topic=$1 AND kind='project' AND stamp<=$2),$2::timestamptz)
        ORDER BY stamp LIMIT 65)", {p.topic, start, end});
    require(versions.size() && versions.size() <= 64, "Select a smaller project history range");
    auto since = std::max(start, versions.at());
    Json designs = Json::array(), layers = Json::array();
    Set ids;
    size_t bytes = 0;
    constexpr size_t maxBytes = 16 * 1024 * 1024;
    for (int i = 0; i < versions.size(); ++i) {
        require(!versions.is_null(i, 1), "Project unavailable within range");
        auto [specs, xml] = prepare(db, {user.device, user.actor, false}, unhex(versions.at(i, 1)));
        Set current;
        for (auto &s : specs)
            current.insert(s.at("id"));
        if (!i) {
            ids = current;
            layers = std::move(specs);
        }
        require(ids == current, "Select a range with the same layers");
        bytes += xml.size();
        require(bytes <= maxBytes, "Project history too large");
        designs.push_back({{"at", versions.at(i)}, {"actor", versions.at(i, 2)}, {"xml", std::move(xml)}});
    }
    int left = 10000;
    for (auto &s : layers) {
        auto source=layerDatabase(db,s);
        auto rows = source(R"(
          WITH states AS (
            SELECT DISTINCT ON (uid,stamp) uid,stamp,rev,operation,actor,value
            FROM oneqgis.feature_history h JOIN oneqgis.boundary b ON h.transaction_id=b.xid
            WHERE layer=$1 AND ($8='' OR (
              uid IN (SELECT jsonb_object_keys(nullif($8,'')::jsonb))
              AND NOT EXISTS (SELECT FROM oneqgis.feature_history gone
                  WHERE gone.layer=h.layer AND gone.uid=h.uid AND gone.operation='DELETE' AND gone.rev>=h.rev)))
              AND stamp<=$3 ORDER BY uid,stamp,rev DESC
          ), needed AS (
            (SELECT DISTINCT ON (uid) * FROM states WHERE stamp<=$2 ORDER BY uid,stamp DESC)
            UNION ALL SELECT * FROM states WHERE stamp>$2
          ), located AS (
            SELECT *, CASE WHEN value IS NULL THEN false WHEN $5='[]' THEN true ELSE
              coalesce(ST_Intersects(ST_SetSRID(ST_GeomFromGeoJSON(nullif(value->$4::text,'null'::jsonb)),
                $6::int), ST_Transform(ST_MakeEnvelope(($5::jsonb->>0)::float8,($5::jsonb->>1)::float8,
                ($5::jsonb->>2)::float8,($5::jsonb->>3)::float8,4326),$6::int)),false) END AS inside
            FROM needed
          ), transitions AS (
            SELECT *,lag(inside) OVER (PARTITION BY uid ORDER BY stamp) AS was_inside FROM located
          )
          SELECT uid,rev,to_char(stamp AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
            CASE WHEN inside OR value IS NULL THEN lower(operation) ELSE 'leave' END,actor,
            CASE WHEN inside THEN value::text END
          FROM transitions WHERE inside OR was_inside ORDER BY stamp,uid LIMIT $7)",
            {s.at("id"), since, end, s.at("geometry"), bounds.dump(), s.at("srid").dump(),
             to_string(left + 1), visibleKeys(source,s)});
        left -= rows.size();
        require(left >= 0, "Select a smaller area or time range");
        Json events = Json::array();
        for (int i = 0; i < rows.size(); ++i) {
            Json value = rows.is_null(i, 5) ? Json(nullptr) : Json(rows.at(i, 5));
            events.push_back({{"uid", rows.at(i)}, {"rev", rows.at(i, 1)}, {"at", rows.at(i, 2)},
                              {"kind", rows.at(i, 3)}, {"actor", rows.at(i, 4)}, {"value", std::move(value)}});
            bytes += events.back().dump().size();
            require(bytes <= maxBytes, "History too large");
        }
        s["events"] = std::move(events);
    }
    auto limit=options.value("maxBytes",int(maxBytes));
    require(limit>=512 && limit<=int(maxBytes),"Invalid history cache budget");
    return trimWindow({{"project", p.meta.at("id")}, {"start", since}, {"end", end}, {"bbox", bounds},
            {"designs", std::move(designs)}, {"layers", std::move(layers)}},limit);
}
} // namespace qc
