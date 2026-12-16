#include "app.hpp"
#include "../role.hpp"
#include <pugixml.hpp>
namespace qc {
namespace {
using Node = pugi::xml_node;
using Doc = pugi::xml_document;
const Strings layerKeys = {"renderer-v2",  "labeling",    "fieldConfiguration",
                           "aliases",      "defaults",    "attributeEditorForm",
                           "editorlayout", "constraints", "constraintExpressions"};
const Strings projectKeys = {"relations", "projectCrs", "projectColors", "Variables", "properties"};
const std::regex secret(R"((dbname|password|authcfg)\s*=)", std::regex::icase);
string print(Node node) {
    std::ostringstream out;
    if (node)
        node.print(out, "", pugi::format_raw);
    return out.str();
}
void parse(Doc &doc, const string &value) {
    require(value.find("<!ENTITY") == string::npos && value.find('\0') == string::npos &&
                doc.load_buffer(value.data(), value.size(), pugi::parse_default, pugi::encoding_utf8),
            "Invalid XML");
    require(!doc.document_element().next_sibling(), "Multiple document roots");
    for (auto cur = doc.document_element(); cur;) {
        int depth = 0;
        for (auto n = cur; n; n = n.parent())
            require(++depth < 180, "XML nesting limit");
        if (cur.first_child())
            cur = cur.first_child();
        else {
            while (cur && !cur.next_sibling())
                cur = cur.parent();
            if (cur)
                cur = cur.next_sibling();
        }
    }
}
string document(Doc &doc, const Files &files) {
    string path;
    for (auto &[k, data] : files)
        if (k.ends_with(".qgs")) {
            require(path.empty(), "Multiple projects");
            path = k;
            parse(doc, data);
        }
    require(doc.child("qgis").child("projectlayers"), "Invalid project");
    return path;
}
Node lookup(Node root, const string &id) {
    if (id.empty())
        return root;
    for (auto n : root.child("projectlayers").children("maplayer"))
        if (n.child_value("id") == id)
            return n;
    throw Conflict{};
}
void set(Node n, const char *key, const string &value) {
    auto a = n.attribute(key);
    if (!a)
        a = n.append_attribute(key);
    a.set_value(value.c_str());
}
template <typename F> void visit(Node n, const F &callback) {
    callback(n);
    for (auto c : n.children())
        if (c.type() == pugi::node_element)
            visit(c, callback);
}
using Sources = std::map<Strings, Json>;
Sources allowed(Transaction db, const User &user) {
    Sources result;
    for (auto &s : Json::parse(catalog(reinterpret_cast<uintptr_t>(db.conn), schemas, user.device)))
        result[{s.value("database",string(PQdb(db.conn))),s.at("schema"), s.at("table"), s.at("geometry")}] = describe(s, user.editable);
    return result;
}
Json rewrite(Node root, const Sources &sources, const string &database, bool importing=false) {
    static const std::regex table(R"uri(\btable="([^"]+)"\."([^"]+)"\s+\(([^)]+)\)\s*(?:sql=\s*)?$)uri");
    static const std::regex param(R"((?:^|\s)(\w+)=(?:'([^']*)'|([^'\s]\S*)))");
    auto tree = root.child("projectlayers");
    root.child("properties").child("Paths").child("Absolute").text().set("false");
    Set used, ids;
    Json specs = Json::array();
    int restricted=0;
    for (auto layer : tree.children("maplayer")) {
        string mid = layer.child_value("id"), uri = layer.child_value("datasource");
        require(!mid.empty() && ids.insert(mid).second && string(layer.child_value("provider")) == "postgres",
                "Unsupported map layer");
        std::smatch match;
        Files params;
        require(uri.size() < 16384 && std::regex_search(uri, match, table), "Unsupported source");
        for (std::sregex_iterator i(uri.begin(), uri.end(), param), end; i != end; ++i)
            params[(*i)[1]] = (*i)[2].matched ? (*i)[2] : (*i)[3];
        require(!params["dbname"].empty() && !params.contains("service") &&
                    (params["host"].empty() || includes(hosts, params["host"])),
                "Unsupported database");
        Strings key = {params["dbname"],match[1], match[2], match[3]};
        if (!sources.contains(key)) {
            require(params["dbname"]==database || !importing,"Register the layer in its original database before importing.");
            require(!importing,"Register all referenced PostGIS layers before importing this project.");
            permit(oidcEnabled());
            ++restricted;
            continue;
        }
        auto spec = sources.at(key);
        string id = spec.at("id"), journal = "qc_events_" + replace(id, "-", "");
        require(used.insert(id).second && ids.insert(journal).second, "Repeated source");
        spec["mapId"] = mid;
        spec["journalId"] = journal;
        spec["localKey"] = spec.at("key");
        Set reserved = {"_qc_fid", "geom", "qc_rev"};
        auto field = [&](string name) {
            for (auto &ch : name)
                ch = std::tolower((unsigned char)ch);
            require(!name.starts_with("_qc_tmp_") && reserved.insert(name).second, "Reserved column");
        };
        field(spec.at("key"));
        for (auto &f : spec["fields"]) {
            field(f.at("name"));
            f["journalLocal"] = f.at("local");
            f["local"] = f.at("name");
        }
        specs.push_back(spec);
        string path = "./" + id + ".gpkg|layername=";
        visit(root, [&](Node n) {
            for (auto a : n.attributes())
                if (a.value() == uri) {
                    a.set_value((path + "features").c_str());
                    for (auto other : n.attributes())
                        if (string(other.value()) == "postgres")
                            other.set_value("ogr");
                }
            if (string(n.name()) == "layer-tree-layer" && n.attribute("id").value() == mid) {
                set(n, "source", path + "features");
                set(n, "providerKey", "ogr");
            }
        });
        layer.child("datasource").text().set((path + "features").c_str());
        layer.child("provider").text().set("ogr");
        if (spec["editable"] == false)
            set(layer, "readOnly", "1");
        auto config = layer.child("fieldConfiguration");
        if (!config)
            config = layer.append_child("fieldConfiguration");
        for (auto name : {"_qc_fid", "qc_rev"}) {
            auto f = config.append_child("field");
            set(f, "name", name);
            set(f.append_child("editWidget"), "type", "Hidden");
        }
    }
    if (restricted) {
        // Arbitrary XML (joins, relations, expressions, layout metadata) may
        // repeat a protected source. Build an allowlisted local document.
        root.remove_children();
        root.remove_attributes();
        set(root,"version","3.40.0");
        set(root,"oneqgisRestricted",std::to_string(restricted));
        auto group=root.append_child("layer-tree-group");
        tree=root.append_child("projectlayers");
        for (auto &s : specs) {
            string id=s.at("id"),mid="oq_"+replace(id,"-","");
            s["mapId"]=mid;
            auto n=tree.append_child("maplayer");
            set(n,"type","vector");
            set(n,"geometry",replace(replace(str(s,"shape"),"Multi",""),"LineString","Line"));
            if (!s.value("editable",false)) set(n,"readOnly","1");
            n.append_child("id").text().set(mid.c_str());
            n.append_child("datasource").text().set(("./"+id+".gpkg|layername=features").c_str());
            n.append_child("provider").text().set("ogr");
            n.append_child("layername").text().set(str(s,"table").c_str());
            auto item=group.append_child("layer-tree-layer");
            set(item,"id",mid);
            set(item,"name",str(s,"table"));
            set(item,"checked","Qt::Checked");
        }
        for (int i=0;i<restricted;i++)
            set(group.append_child("layer-tree-group"),"name","🔒 Authorization Required");
    }
    for (auto &spec : specs) {
        auto e = tree.append_child("maplayer");
        set(e, "type", "vector");
        set(e, "readOnly", "1");
        string shape = spec.at("shape");
        set(e, "wkbType", shape);
        set(e, "geometry", replace(replace(shape, "Multi", ""), "LineString", "Line"));
        e.append_child("id").text().set(str(spec, "journalId").c_str());
        e.append_child("datasource")
            .text()
            .set(("./" + str(spec, "id") + ".gpkg|layername=oneqgis_events").c_str());
        e.append_child("layername").text().set("oneQGIS local journal");
        e.append_child("provider").text().set("ogr");
        auto flags = e.append_child("flags");
        flags.append_child("Private").text().set("1");
        flags.append_child("Identifiable").text().set("0");
    }
    visit(root, [](Node n) {
        if (includes({"Macros", "editforminitcode", "editforminit", "editforminitfilepath"}, n.name())) {
            n.remove_children();
            n.remove_attributes();
        }
    });
    require(!std::regex_search(print(root), secret), "Embedded connection details");
    return specs;
}
string pid(const string &db, const string &schema, const string &name) {
    string seed = unhex("6ba7b8119dad11d180b400c04fd430c8") + "[" + Json(db).dump(-1, ' ', true) + ", " +
                  Json(schema).dump(-1, ' ', true) + ", " + Json(name).dump(-1, ' ', true) + "]";
    auto id = hash(seed, EVP_sha1());
    id[12] = '5';
    id[16] = "89ab"[std::stoi(id.substr(16, 1), nullptr, 16) % 4];
    return id.substr(0, 8) + "-" + id.substr(8, 4) + "-" + id.substr(12, 4) + "-" + id.substr(16, 4) + "-" +
           id.substr(20, 12);
}
Json bases(Node root) {
    Json j;
    for (auto &k : projectKeys)
        j[""][k] = hash(print(root.child(k.c_str())));
    for (auto n : root.child("projectlayers").children("maplayer"))
        for (auto &k : layerKeys)
            j[n.child_value("id")][k] = hash(print(n.child(k.c_str())));
    return j;
}
} // namespace
// A catalog entry uses the native QGIS storage key. Editing its display title
// keeps the sync UUID, timeline, offline queues and project links stable.
namespace {
string storageTable(Transaction db, const string &schema) {
    permit(includes(projectSchemas,schema) && schema!="oneqgis" && schema!="information_schema" &&
           !schema.starts_with("pg_"));
    return db.quote(schema)+".qgis_projects";
}
Json capabilities(Transaction db, const string &table) {
    auto result = db(R"(SELECT json_build_object(
        'create',has_table_privilege(oid,'INSERT'),
        'edit',has_column_privilege(oid,'content','UPDATE') AND has_column_privilege(oid,'metadata','UPDATE'),
        'remove',has_table_privilege(oid,'DELETE'))
        FROM pg_class WHERE oid=to_regclass($1) AND relkind='r' AND NOT relrowsecurity
          AND has_schema_privilege(relnamespace,'USAGE') AND has_table_privilege(oid,'SELECT'))", {table});
    return result.size() ? Json::parse(result.at()) : Json::object();
}
Node element(Node parent, const char *name) {
    auto n=parent.child(name);
    return n ? n : parent.append_child(name);
}
// Read-only import sources never become managed destinations or acquire
// project tracking triggers. Only use compatible, readable native tables.
Strings readableProjects(Transaction db) {
    auto rows=db(R"(SELECT n.nspname FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relname='qgis_projects' AND c.relkind='r' AND NOT c.relrowsecurity
          AND n.nspname NOT IN ('oneqgis','information_schema') AND n.nspname !~ '^pg_'
          AND has_schema_privilege(n.oid,'USAGE') AND has_table_privilege(c.oid,'SELECT')
          AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=c.oid AND attname='name'
                      AND atttypid IN ('text'::regtype,'varchar'::regtype) AND NOT attisdropped)
          AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=c.oid AND attname='content'
                      AND atttypid='bytea'::regtype AND NOT attisdropped)
        ORDER BY n.nspname='public' DESC,n.nspname)");
    Strings names;
    for(int i=0;i<rows.size();++i) names.push_back(rows.at(i));
    return names;
}
string importTable(Transaction db,const string &schema) {
    permit(includes(readableProjects(db),schema));
    return db.quote(schema)+".qgis_projects";
}
// Validate a copy using the same mapping as a client download. Persist the
// original PostGIS references, never the generated offline paths or journals.
Files readImport(Transaction db,const Json &body,std::string_view upload) {
    require(!body.contains("layers"),"Imported projects keep their original layer structure.");
    if(upload.empty()) {
        require(body.contains("source"),"Select a QGIS file or saved project.");
        const auto &source=body.at("source");
        auto from=sourceDatabase(db,source.value("database",""));
        auto table=importTable(from,str(source,"schema"));
        auto result=from("SELECT encode(content,'hex') FROM ONLY "+table+
                       " WHERE name=$1 AND xmin::text=$2 AND octet_length(content)<=33554432",
                       {str(source,"name"),str(source,"revision")});
        check(result.size()==1);
        return unzip(unhex(result.at()));
    }
    require(upload.size()<=projectFileLimit,"QGIS files may be at most 32 MiB.");
    auto format=body.value("format","");
    if(format=="qgs") return {{"project.qgs",string(upload)}};
    require(format=="qgz","Select a .qgz or .qgs project.");
    return unzip(string(upload));
}
void validateImport(Transaction db,Doc &doc,const Files &entries) {
    for(auto &[entry,bytes]:entries) {
        fs::path path(entry);
        require(!entry.empty() && !path.is_absolute() && entry.find_first_of("\\:")==string::npos &&
                path.lexically_normal()==path && std::find(path.begin(),path.end(),"..")==path.end(),
                "Unsafe project archive path.");
    }
    auto root=doc.child("qgis");
    static const std::regex credential(R"((password|authcfg)\s*=)",std::regex::icase);
    require(!std::regex_search(print(root),credential),
            "Remove saved passwords and authentication references from the project before importing.");
    visit(root,[](Node n) {
        if(includes({"Macros","editforminitcode","editforminit","editforminitfilepath"},n.name())) {
            n.remove_children();
            n.remove_attributes();
        }
    });
    Sources registered;
    for(auto &spec:Json::parse(catalog(reinterpret_cast<uintptr_t>(db.conn),schemas,std::nullopt)))
        registered[{spec.value("database",string(PQdb(db.conn))),spec.at("schema"),spec.at("table"),spec.at("geometry")}]=describe(spec,true);
    Doc preview;
    preview.reset(doc);
    rewrite(preview.child("qgis"),registered,db("SELECT current_database()").at(),true);
}
void attachLayers(Transaction db, Node root, const Strings &ids) {
    auto available=Json::parse(catalog(reinterpret_cast<uintptr_t>(db.conn),schemas,std::nullopt));
    auto tree=element(root,"layer-tree-group"), layers=element(root,"projectlayers");
    Set keep;
    for (auto &id:ids) {
        auto found=std::find_if(available.begin(),available.end(),[&](const auto &s){return s.at("id")==id;});
        require(found!=available.end() && keep.insert(id).second,"Select distinct registered layers");
        const auto &s=*found;
        auto database=s.value("database",string(PQdb(db.conn)));
        string mid="oq_"+replace(id,"-","");
        if (layers.find_child_by_attribute("maplayer","oneqgis",id.c_str())) continue;
        string schema=s.at("schema"), table=s.at("table"), geom=s.at("geometry"), key=s.at("key");
        for (const auto &part:{database,schema,table,geom,key})
            require(part.find_first_of("\\\"'()\r\n")==string::npos,"Use QGIS to add this source");
        string uri="dbname='"+database+"' key='"+key+"' srid="+s.at("srid").dump()+
                   " type="+str(s,"shape")+" table=\""+schema+"\".\""+table+"\" ("+geom+") sql=";
        auto n=layers.append_child("maplayer");
        set(n,"oneqgis",id);
        set(n,"type","vector");
        set(n,"geometry",replace(replace(str(s,"shape"),"Multi",""),"LineString","Line"));
        n.append_child("id").text().set(mid.c_str());
        n.append_child("datasource").text().set(uri.c_str());
        n.append_child("provider").text().set("postgres");
        auto label=s.contains("database")?database+"."+schema+"."+table:table;
        n.append_child("layername").text().set(label.c_str());
        auto item=tree.append_child("layer-tree-layer");
        set(item,"id",mid);
        set(item,"name",label);
        set(item,"checked","Qt::Checked");
        set(item,"providerKey","postgres");
        set(item,"source",uri);
    }
    for (auto n=layers.child("maplayer"); n;) {
        auto next=n.next_sibling("maplayer");
        string id=n.attribute("oneqgis").value();
        if (!id.empty() && !keep.contains(id)) {
            auto item=tree.find_child_by_attribute("layer-tree-layer","id",n.child_value("id"));
            require(item && !root.child("relations").child("relation"),"Remove related or grouped layers in QGIS");
            tree.remove_child(item);
            layers.remove_child(n);
        }
        n=next;
    }
}
} // namespace

Json projectSources(Transaction db,const Json &body) {
    if (!body.contains("schema")) return {{"schemas",readableProjects(db)}};
    auto schema=str(body,"schema");
    auto table=importTable(db,schema);
    auto rows=db("SELECT name,xmin::text FROM ONLY "+table+
                 " WHERE name IS NOT NULL AND content IS NOT NULL ORDER BY name");
    Json projects=Json::array();
    for (int i=0;i<rows.size();++i)
        projects.push_back({{"name",rows.at(i)},{"revision",rows.at(i,1)},{"schema",schema}});
    return {{"projects",projects}};
}

Json projectInventory(Transaction db) {
    auto database=db("SELECT current_database()").at();
    Json items=Json::array(), targets=Json::array();
    for (const auto &schema:projectSchemas) {
        auto table=storageTable(db,schema);
        auto caps=capabilities(db,table);
        if (caps.empty()) continue;
        if (caps.at("create")==true) targets.push_back(schema);
        auto rows=db("SELECT name,xmin::text,metadata->>'last_modified_time',metadata->>'oneqgis_title',"
                     "metadata->>'oneqgis_description',metadata->'oneqgis_layers' FROM "+table+" ORDER BY name");
        for (int i=0;i<rows.size();++i) {
            Json item={{"schema",schema},{"name",rows.at(i)},{"revision",rows.at(i,1)},
                       {"title",rows.is_null(i,3)?rows.at(i):rows.at(i,3)},
                       {"description",rows.is_null(i,4)?"":rows.at(i,4)},{"permissions",caps}};
            item["id"]=pid(database,schema,rows.at(i));
            if (!rows.is_null(i,2)) item["modified"]=rows.at(i,2);
            if (!rows.is_null(i,5)) item["layers"]=Json::parse(rows.at(i,5));
            items.push_back(item);
        }
    }
    return {{"projects",items},{"schemas",targets}};
}

void manageProject(Transaction db, const Json &body, std::string_view upload) {
    string action=str(body,"action"), schema=str(body,"schema"), name=str(body,"name");
    auto table=storageTable(db,schema);
    bool importing=action=="import", create=action=="create" || importing;
    require(create || action=="edit" || action=="delete","Unknown project action");
    auto caps=capabilities(db,table);
    permit(caps.value(create?"create":action=="delete"?"remove":"edit",false));
    db("SELECT set_config('oneqgis.client','admin',true)");
    Doc doc;
    Files entries;
    string path="project.qgs";
    Json metadata=Json::object();
    if (create) {
        require(!name.empty() && name==trim(name) && name.size()<=128 &&
                name.find_first_of("/\\?#")==string::npos && !std::regex_search(name,std::regex("[[:cntrl:]]")),
                "Enter a project name without path separators or control characters");
        // Reusing a deleted storage key could reconnect stale client queues to a new project.
        check(!db("SELECT 1 FROM oneqgis.timeline WHERE topic='project:'||md5($1)||md5($2) LIMIT 1",
                  {schema,name}).size());
        if(importing) {
            entries=readImport(db,body,upload);
            path=document(doc,entries);
            validateImport(db,doc,entries);
        } else {
            auto root=doc.append_child("qgis");
            set(root,"version","3.40.0");
            root.append_child("layer-tree-group");
            root.append_child("projectlayers");
        }
    } else {
        Strings match={name,str(body,"revision")};
        if (action=="delete") {
            check(db("DELETE FROM "+table+" WHERE name=$1 AND xmin::text=$2 RETURNING name",match).size()==1);
            return;
        }
        auto row=db("SELECT encode(content,'hex'),metadata ? 'oneqgis_layers' FROM "+table+
                    " WHERE name=$1 AND xmin::text=$2 AND octet_length(content)<=33554432 FOR UPDATE",match);
        check(row.size()==1);
        entries=unzip(unhex(row.at()));
        path=document(doc,entries);
        if (body.contains("layers")) permit(row.at(0,1)=="t");
    }
    auto root=doc.child("qgis");
    auto title=importing ? name : trim(str(body,"title"));
    auto description=importing ? string() : trim(str(body,"description"));
    // A QGIS-authored archive may contain metadata absent from the table's JSON.
    // Never clear those fields just because the catalog displayed the storage name.
    if ((!create || importing) && !body.contains("layers")) {
        auto previous=root.child("projectMetadata");
        if (importing || (title==name && !body.value("titleChanged",false))) {
            string original=previous.child_value("title");
            if (original.empty()) original=root.child_value("title");
            if (!original.empty()) title=original;
        }
        if (importing || (description.empty() && !body.value("descriptionChanged",false)))
            description=previous.child_value("abstract");
    }
    require(!title.empty() && title.size()<=256 && description.size()<=1024 &&
            !std::regex_search(title+description,std::regex("[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f]")),
            "Enter a title and a short description");
    set(root,"projectname",title);
    element(root,"title").text().set(title.c_str());
    auto details=element(root,"projectMetadata");
    element(details,"title").text().set(title.c_str());
    element(details,"abstract").text().set(description.c_str());
    metadata["oneqgis_title"]=title;
    metadata["oneqgis_description"]=description;
    if (!importing && (create || body.contains("layers"))) {
        auto ids=body.value("layers",Strings{});
        attachLayers(db,root,ids);
        metadata["oneqgis_layers"]=ids;
    }
    entries[path]=print(root);
    size_t remaining=projectFileLimit;
    for(auto &[key,bytes]:entries) {
        require(bytes.size()<=remaining,"Project too large");
        remaining-=bytes.size();
    }
    auto blob=zip(entries);
    require(blob.size()<=33554432 && entries[path].size()<=33554432,"Project too large");
    string fields="$2::jsonb || jsonb_build_object('last_modified_time',now(),'last_modified_user','admin')";
    Strings args={name,metadata.dump(),hex(blob)};
    if (create)
        check(db("INSERT INTO "+table+"(name,metadata,content) VALUES($1,"+fields+
                 ",decode($3,'hex')) ON CONFLICT(name) DO NOTHING RETURNING name",args).size()==1);
    else
        check(db("UPDATE "+table+" SET metadata=coalesce(metadata,'{}') || "+fields+
                 ",content=decode($3,'hex') WHERE name=$1 RETURNING name",args).size()==1);
}

std::pair<Json, string> prepare(Transaction db, const User &user, const string &blob) {
    Doc doc;
    document(doc, unzip(blob));
    auto specs = rewrite(doc.document_element(), allowed(db, user), db("SELECT current_database()").at());
    return {specs, print(doc.document_element())};
}
std::vector<Project> projects(Transaction db, const User &user, const string &wanted, bool lock) {
    std::vector<Project> out;
    if (projectSchemas.empty())
        return out;
    auto sources = allowed(db, user);
    string database = db("SELECT current_database()").at();
    for (auto &schema : projectSchemas) {
        string table = db.quote(schema) + ".qgis_projects";
        if (db(R"(SELECT NOT EXISTS (SELECT FROM pg_class c WHERE c.oid=to_regclass($1)
            AND ((nullif(current_setting('oneqgis.mapped_role',true),'') IS NULL AND NOT c.relrowsecurity) OR
                (has_schema_privilege(nullif(current_setting('oneqgis.mapped_role',true),'')::name,c.relnamespace,'USAGE')
                AND has_table_privilege(nullif(current_setting('oneqgis.mapped_role',true),'')::name,c.oid,'SELECT')
                AND NOT pg_has_role(nullif(current_setting('oneqgis.mapped_role',true),'')::name,c.relowner,'USAGE')))))",
            {table}).at() == "t")
            continue;
        auto rows = asUser(db,"SELECT name FROM " + table + " WHERE octet_length(content)<=33554432 ORDER BY name",{});
        for (int i = 0; i < rows.size(); i++) {
            auto name = rows.at(i), id = pid(database, schema, name);
            if (!wanted.empty() && id != wanted)
                continue;
            if (lock) db("SELECT 1 FROM "+table+" WHERE name=$1 FOR UPDATE",{name});
            auto content =
                asUser(db,"SELECT encode(content,'hex') FROM " + table +
                       " WHERE name=$1 AND octet_length(content)<=33554432",
                   {name});
            if (!content.size())
                continue;
            auto blob = unhex(content.at());
            try {
                Doc doc;
                document(doc, unzip(blob));
                auto root = doc.document_element();
                auto base = bases(root), specs = rewrite(root, sources, database);
                string version = hash(blob + specs.dump()).substr(0, 24);
                Json meta = {
                    {"name", name}, {"id", id}, {"version", version}, {"layers", specs}, {"bases", base}};
                if (auto restricted=root.attribute("oneqgisRestricted")) {
                    meta["restricted"]=restricted.as_int();
                    meta["bases"]=Json::object();
                }
                out.push_back({meta, print(root),
                               "project:" + hash(schema, EVP_md5()) + hash(name, EVP_md5()), table,
                               lock ? blob : ""});
            } catch (const Forbidden &) {
            } catch (const std::invalid_argument &) {
                log("project.unsupported", {{"project", id}}, true);
            }
        }
    }
    return out;
}
Project project(Transaction db, const User &user, const string &id, bool lock) {
    permit(uuid(id));
    auto result = projects(db, user, id, lock);
    permit(!result.empty());
    return std::move(result.front());
}
string projectCopy(Transaction db, const User &user, const string &ref, bool makeTicket) {
    auto ptr = reinterpret_cast<uintptr_t>(db.conn);
    auto p = project(db, user, ref.substr(0, ref.find('/')));
    permit(ref == str(p.meta, "id") + "/" + str(p.meta, "version"));
    if (makeTicket)
        return ticket(ptr, user.device, std::nullopt, ref);
    Files entries = {{package_name(std::nullopt, ref) + ".qgs", p.xml}, {"project.json", p.meta.dump()}};
    for (auto &item : p.meta.at("layers")) {
        auto id = str(item, "id");
        entries[id + ".gpkg"] =
            generate(db, describe(Json::parse(resolve(ptr, schemas, user.device, id)), user.editable), true);
    }
    return zip(entries);
}
string section(const string &xml, const string &mid, const string &key) {
    Doc doc;
    parse(doc, xml);
    return print(lookup(doc.document_element(), mid).child(key.c_str()));
}
namespace {
Json normalized(Node n) {
    if (!n)
        return nullptr;
    Json result = {
        {"tag", n.name()}, {"attrs", Json::object()}, {"text", n.child_value()}, {"children", Json::array()}};
    for (auto attr : n.attributes())
        result["attrs"][attr.name()] = attr.value();
    for (auto c : n.children())
        if (c.type() == pugi::node_element)
            result["children"].push_back(normalized(c));
    return result;
}
void restore(Node parent, const Json &value) {
    if (value.is_null())
        return;
    auto n = parent.append_child(str(value, "tag").c_str());
    for (auto &[k, v] : value.at("attrs").items())
        set(n, k.c_str(), v);
    if (value.at("text") != "")
        n.text().set(str(value, "text").c_str());
    for (auto &child : value.at("children"))
        restore(n, child);
}
struct Children {
    Strings order;
    Json entries = Json::object();
    explicit Children(const Json &arr) {
        for (auto &child : arr) {
            Json key = {child.at("tag")};
            for (string k : {"id", "field", "name", "key"})
                if (child.at("attrs").contains(k) && child.at("attrs").at(k) != "") {
                    key.push_back(k);
                    key.push_back(child.at("attrs").at(k));
                    break;
                }
            auto id = key.dump();
            check(!entries.contains(id));
            entries[id] = child;
            order.push_back(id);
        }
    }
};
Json merge(const Json &old, const Json &change, const Json &live, bool prefer) {
    if (old == change || change == live)
        return live;
    if (old == live)
        return change;
    if (old.is_null() || change.is_null() || live.is_null()) {
        check(prefer);
        return change;
    }
    Json result = live;
    Set keys;
    for (auto p : {&old, &change})
        for (auto &[k, v] : p->at("attrs").items())
            keys.insert(k);
    auto pick = [&](Json a, Json b, Json c) {
        if (a == b)
            return c;
        check(prefer || c == a || c == b);
        return b;
    };
    for (auto &k : keys) {
        auto get = [&](const Json &n) -> Json {
            return n.at("attrs").contains(k) ? n.at("attrs").at(k) : Json(nullptr);
        };
        auto v = pick(get(old), get(change), get(live));
        if (v.is_null())
            result["attrs"].erase(k);
        else
            result["attrs"][k] = v;
    }
    result["text"] = pick(old.at("text"), change.at("text"), live.at("text"));
    if (old.at("children") == change.at("children"))
        return result;
    Children a(old.at("children")), b(change.at("children")), c(live.at("children"));
    auto order = c.order;
    if (a.order != b.order) {
        check(c.order == a.order || c.order == b.order);
        order = b.order;
    }
    result["children"] = Json::array();
    Set all;
    for (auto list : {&a, &b, &c})
        all.insert(list->order.begin(), list->order.end());
    Json nodes;
    for (auto &id : all)
        nodes[id] = merge(a.entries[id], b.entries[id], c.entries[id], prefer);
    for (auto &id : order)
        if (!nodes[id].is_null())
            result["children"].push_back(nodes[id]);
    return result;
}
Node parseSection(Doc &doc, const string &xml, const string &key, Node current, Node root) {
    if (xml.empty())
        return {};
    require(xml.find("<!") == string::npos, "Invalid section");
    parse(doc, xml);
    auto n = doc.document_element();
    require(n.name() == key, "Invalid section");
    bool fields =
        includes({"fieldConfiguration", "aliases", "defaults", "constraints", "constraintExpressions"}, key);
    for (auto child = n.first_child(); child;) {
        auto next = child.next_sibling();
        if ((key == "properties" && includes({"Paths", "Macros"}, child.name())) ||
            (fields && includes({"_qc_fid", "qc_rev"},
                                child.attribute(key == "fieldConfiguration" ? "name" : "field").value())))
            n.remove_child(child);
        child = next;
    }
    visit(n, [](Node e) {
        require(!includes({"Macros", "editforminitcode", "datasource"}, e.name()),
                "Unsupported project content");
    });
    require(!std::regex_search(print(n), secret), "Embedded connection details");
    if (key == "properties")
        for (auto child : current.children())
            if (includes({"Macros", "Paths"}, child.name()))
                n.append_copy(child);
    if (key == "relations") {
        Files sources;
        for (auto layer : root.child("projectlayers").children("maplayer"))
            sources[layer.child_value("id")] = layer.child_value("datasource");
        for (auto relation : n.children("relation")) {
            for (auto k : {"referencingLayer", "referencedLayer"})
                require(sources.contains(relation.attribute(k).value()), "Unknown relationship");
            string id = relation.attribute("layerId").value();
            if (sources.contains(id)) {
                set(relation, "dataSource", sources.at(id));
                set(relation, "providerKey", "postgres");
            }
        }
    }
    return n;
}
} // namespace
Json publish(Transaction db, const User &user, const Project &p, const Json &body, bool prefer) {
    permit(user.editor() && !p.meta.contains("restricted"));
    string mid = str(body, "layer"), key = str(body, "section"), base = str(body, "base");
    require(includes(mid.empty() ? projectKeys : layerKeys, key), "Unsupported section");
    auto entries = unzip(p.blob);
    Doc doc, newDoc, oldDoc;
    auto path = document(doc, entries);
    auto root = doc.document_element(), target = lookup(root, mid), current = target.child(key.c_str());
    auto replacement = parseSection(newDoc, str(body, "xml"), key, current, root);
    require(replacement ||
                (body.contains("before") && !includes({"properties", "projectCrs", "renderer-v2"}, key)),
            "Required section");
    if (hash(print(current)) != base && normalized(current) != normalized(replacement)) {
        check(body.contains("before"));
        auto old = parseSection(oldDoc, str(body, "before"), key, current, root);
        auto merged = merge(normalized(old), normalized(replacement), normalized(current), prefer);
        newDoc.reset();
        restore(newDoc, merged);
        replacement = newDoc.document_element();
    }
    if (normalized(current) == normalized(replacement))
        return {{"base", hash(print(current))}};
    if (current)
        target.remove_child(current);
    if (replacement)
        target.append_copy(replacement);
    entries[path] = print(root);
    auto output = zip(entries);
    require(output.size() <= 33554432 && entries[path].size() <= 33554432, "Project too large");
    db("SELECT set_config('oneqgis.client',$1,true)", {user.actor});
    auto updated=asUser(db, "UPDATE " + p.table +
           " SET "
           "content=decode($1,'hex'),metadata=metadata||jsonb_build_object('last_modified_time',now(),'last_"
           "modified_user',$2::text) WHERE name=$3 RETURNING name",
       {hex(output), user.actor, p.meta.at("name")});
    permit(updated.size()==1);
    db("SELECT pg_notify('oneqgis',$1)", {p.topic});
    return {{"base", hash(print(replacement))}};
}
Json design(Transaction db, const User &user, const Project &p, const Json &body) {
    auto ptr = reinterpret_cast<uintptr_t>(db.conn);
    const auto &bases = p.meta.at("bases");
    if (body.size() == 1 && body.contains("known")) {
        auto known = body.at("known");
        require(known.is_object(), "Invalid project baseline");
        Json changes = Json::array(), removed = Json::array();
        Doc doc;
        parse(doc, p.xml);
        for (auto &[mid, values] : known.items()) {
            require(values.is_object(), "Invalid baseline");
            if (!bases.contains(mid))
                removed.push_back(mid);
        }
        for (auto &[mid, values] : bases.items()) {
            auto node = lookup(doc.document_element(), mid);
            for (auto &[key, base] : values.items())
                if (!known.contains(mid) || !known.at(mid).contains(key) || known.at(mid).at(key) != base)
                    changes.push_back({{"layer", mid},
                                       {"section", key},
                                       {"base", base},
                                       {"xml", print(node.child(key.c_str()))}});
        }
        return {{"changes", changes}, {"removed", removed}, {"version", p.meta.at("version")}};
    }
    permit(user.editor() && !p.meta.contains("restricted"));
    require(body.size() == 6 && uuid(str(body, "id")) && body.at("before").is_string(), "Invalid edit");
    string id = p.meta.at("id"), mid = str(body, "layer"), key = str(body, "section");
    require(includes(mid.empty() ? projectKeys : layerKeys, key), "Unsupported section");
    string request = Json{{"project", id}, {"edit", body}}.dump();
    auto [prior, held] = begin_review(ptr, user.actor, request);
    if (!prior.empty())
        return Json::parse(prior);
    check(bases.contains(mid));
    string base = bases.at(mid).at(key), before = section(p.xml, mid, key), after = before;
    if (!held) {
        try {
            base = publish(db, user, p, body).at("base").get<string>();
        } catch (const Conflict &) {
            held = true;
        }
        if (!held)
            after = section(project(db, user, id, true).xml, mid, key);
    }
    return Json::parse(finish_edit(ptr, user.actor, request, base, held,
                                   !held && body.at("base") != bases.at(mid).at(key), before, after));
}
} // namespace qc
