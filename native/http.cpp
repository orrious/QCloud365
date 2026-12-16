#include "http.hpp"
#include <algorithm>
#include <charconv>
#include <cctype>

namespace qc {
using Body = Route::Body;

Route route(const string& method, const string& path, const Strings& plugins) {
    const bool get = method=="GET", post = method=="POST";
    const auto target = path.substr(0,path.find('?'));
    Route result;
    result.management = target=="/" || target.starts_with("/admin/") || target.starts_with("/plugins/");
    // Derive log labels only from constants, including on a method mismatch.
    // Only browser callbacks and map requests have a query string.
    auto match = [&](bool allowed, const string& label, const string& endpoint,
                     const string& ref="", Body body=Body::none) {
        result.label = label;
        if (allowed && target==path) {
            result.endpoint = endpoint;
            result.ref = ref;
            result.body = body;
            result.guarded = body==Body::project || body==Body::layer || body==Body::demo;
        }
        return result;
    };
    if (target=="/") return match(get,"/","home");
    if (target=="/signin") {
        result.label = "/signin";
        if (get) result.endpoint = "signin";
        return result;
    }
    if (target.starts_with("/maps/")) {
        result.label = "/maps/*";
        auto suffix = target.find('/',6);
        auto action = suffix == string::npos ? "" : target.substr(suffix);
        if (!get) result.endpoint = "map_method";
        if (get && (action.empty() || action=="/image" || action=="/wms")) {
            // A WMS query sent to the viewer URL must never get an HTML login page.
            if (action.empty() && target!=path) {
                auto query = path.substr(target.size()+1);
                for (auto &c : query) c = std::toupper(static_cast<unsigned char>(c));
                if (query.find("REQUEST=")!=string::npos || query.find("SERVICE=")!=string::npos)
                    action = "/wms";
            }
            result.endpoint = action.empty() ? "map_page" : action=="/image" ? "map_image" : "map_wms";
            result.ref = target.substr(6,suffix-6);
            result.guarded = !action.empty();
        }
        return result;
    }
    for (const string name : {"browser", "start", "complete", "exchange", "refresh", "logout"})
        if (target=="/auth/"+name)
            return match(post, target, "auth_"+name, "", Body::project);
    if (target=="/ready") return match(get,"/ready","ready");
    if (target=="/timeline") return match(get,"/timeline","timeline_page");
    if (target=="/admin/setup/login") return match(post,target,"setup_login","",Body::settings);
    if (target=="/admin/projects/import") return match(post,target,"admin_project_import","",Body::settings);
    if (target=="/admin/projects/sources") return match(post,target,"admin_project_sources","",Body::settings);
    if (target=="/admin/database") return match(post,target,"database_setup","",Body::settings);
    if (target=="/admin/setup") return match(post,target,"admin_setup","",Body::settings);
    if (target=="/admin/events") return match(get,"/admin/events","dashboard_events");
    if (target=="/v2/events") return match(get,"/v2/events","client_events");
    if (target=="/v2/projects") return match(get,"/v2/projects","projects");
    if (target=="/v2/access") return match(post,target,"access","",Body::project);
    if (target=="/v2/layers") return match(get,"/v2/layers","layers");
    if (target=="/projects") return match(get,"/projects","demo_projects");
    if (target=="/tickets") return match(post,"/tickets","demo_ticket");
    if (target=="/oneQGIS.zip") return match(get,"/oneQGIS.zip","demo_copy");
    if (target=="/sync" || target=="/v2/sync")
        return match(post,target,target=="/sync" ? "demo_sync":"demo_exchange","",Body::demo);
    if (target.starts_with("/download/")) return match(get,"/download/*","download",target);
    if (target.starts_with("/plugins/")) {
        auto name = target.substr(sizeof("/plugins/")-1);
        return match(get && std::find(plugins.begin(),plugins.end(),name)!=plugins.end(),
                     "/plugins/*","archive",name);
    }
    if (target.starts_with("/admin/plugins/"))
        return match(get,"/admin/plugins/*","plugin_result",target.substr(sizeof("/admin/plugins/")-1));
    for (const string name : {"settings","devices","layers","plugins","projects","users"}) {
        if (target=="/admin/"+name)
            return match(get || post,target,"admin_"+name,"",post ? Body::settings : Body::none);
    }
    const bool project = target.starts_with("/v2/projects/");
    const string prefix = project ? "/v2/projects/" : "/v2/layers/";
    auto slash = target.rfind('/');
    if (!target.starts_with(prefix) || slash<=prefix.size()) return result;
    auto ref = target.substr(prefix.size(),slash-prefix.size());
    auto action = target.substr(slash+1);
    // A project copy or ticket uses a compound project-id/version reference.
    auto label = prefix+"*/"+action;
    string endpoint = (project ? "project_" : "layer_")+action;
    if (action=="copy" || action=="tickets")
        return match(action=="copy" ? get : post,label,endpoint,ref);
    if (action=="sync" || (!project && action=="review") || (project && (action=="publish" || action=="resolve" || action=="timeline")))
        return match(post,label,endpoint,ref,project ? Body::project : Body::layer);
    return result;
}

size_t Route::body_size(const Strings& lengths, bool transfer_encoded, const Strings& origins,
                        const Strings& markers, const string& origin) const {
    require(!transfer_encoded && lengths.size()<=1,"Invalid request framing");
    if (body==Body::none) return 0;
    if (body==Body::settings)
        require(origins==Strings{origin} && markers==Strings{"admin"},"Invalid settings request");
    if (body==Body::demo) require(markers==Strings{"demo"},"Invalid sync request");
    require(lengths.size()==1,"Missing content length");
    const auto& value = lengths.front();
    size_t size = 0;
    auto end = value.data()+value.size();
    auto parsed = std::from_chars(value.data(),end,size);
    require(parsed.ec==std::errc{} && parsed.ptr==end && size>0 &&
            size<=bodyLimit(),"Invalid command size");
    return size;
}

std::vector<std::pair<string,string>> Route::headers(int status, const string& type, size_t length) const {
    std::vector<std::pair<string,string>> fields{
        {"Content-Type",type=="html" ? "text/html; charset=utf-8" : type=="zip" ? "application/zip" :
                        type=="png" ? "image/png" : type=="xml" ? "application/xml" : "application/json"},
        {"X-Content-Type-Options","nosniff"},
        {"Referrer-Policy","no-referrer"},
        {"Content-Security-Policy","default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'"},
        {"Content-Length",std::to_string(length)},
        {"Cache-Control","no-store"}
    };
    if (endpoint=="map_page")
        for (auto &[key,value] : fields)
            if (key=="Content-Security-Policy") value+="; img-src 'self' blob:";
    if (status==200 && !setupCookie.empty()) fields.emplace_back("Set-Cookie",setupCookie);
    if (status==200 && !sessionCookie.empty())
        fields.emplace_back("Set-Cookie", "__Host-oneQGIS="+sessionCookie+"; Path=/; Secure; HttpOnly; SameSite=Lax");
    if (status==401)
        fields.emplace_back("WWW-Authenticate",management ? "Basic realm=\"oneQGIS\"" : "Bearer realm=\"oneQGIS\"");
    return fields;
}
}
