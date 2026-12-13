import QtQuick
import QtQuick.Controls
import QtQuick.LocalStorage
import org.qfield.core
import org.qfield.gui
import org.qgis

Item {
    id: root
    readonly property string endpoint: "http://127.0.0.1:8765"
    property string credential: ""
    property var actions
    property var db
    property var pointsLayer: null
    property string path: ""
    property string cached: ""
    property var projects: []
    property string status: "Ready"
    property string issues: ""
    property bool importingDemo: false
    property bool editing: false
    property bool busy: false
    property int generation: 0
    property var activeRequest: null

    property var layerSpec: null
    property var layerChoices: []
    property var copies: ({})
    property var pendingLayer: null
    function listLayers(available) {
        const result = available.slice()
        for (const id in copies) {
            if (!result.some(item=>item.id===id)) result.push(copies[id].spec)
        }
        layerChoices = result
    }
    function openLayer(spec) {
        picker.close()
        const copy = copies[spec.id]
        if (copy && QfFileUtils.fileExists(copy.path)) {
            iface.loadFile(copy.path)
            return
        }
        request("/v2/layers/"+spec.id+"/tickets",{},function(ticket) {
            if (!ticket || !ticket.path.startsWith("/download/")) {
                report("Layer unavailable")
                picker.open()
                return
            }
            pendingLayer = spec
            iface.importUrl(endpoint+ticket.path, "QC-"+spec.id, true)
        })
    }
    function attachLayer() {
        layerSpec = null
        const file = qgisProject.fileName
        const candidates = pendingLayer ? [pendingLayer] : []
        for (const id in copies) if (copies[id].path === file) candidates.push(copies[id].spec)
        for (const item of candidates) {
            const layer = qgisProject.mapLayer("qc_"+item.id.replace(/-/g,""))
            if (!layer) continue
            pointsLayer = layer
            path = file
            layerSpec = item
            copies[item.id] = {spec:item,path:path}
            write("copies",copies)
            pendingLayer = null
            report("Connecting")
            soon.restart()
            return true
        }
        return false
    }
    function geojson(feature) {
        const text = feature.geometry.asWkt(17)
        if (!text || /empty|null/i.test(text)) return null
        const number = "([-+0-9.eE]+)"
        const raw = text.slice(text.indexOf("(")).replace(/\(/g,"[").replace(/\)/g,"]")
            .replace(new RegExp(number+"\\s+"+number,"g"),"[$1,$2]")
        let coords = JSON.parse(raw)
        if (layerSpec.shape === "Point") coords = coords[0]
        if (layerSpec.shape === "MultiPoint" && coords.length && Array.isArray(coords[0][0]))
            coords = coords.map(p=>p[0])
        return {type:layerSpec.shape,coordinates:coords}
    }
    function coordinatesText(coords) {
        if (!Array.isArray(coords[0])) return coords.join(" ")
        return "("+coords.map(c=>coordinatesText(c)).join(",")+")"
    }
    function values(feature) {
        const result = {}
        for (const f of layerSpec.fields) {
            let v = feature.attribute(f.local)
            if (v == null) v = null
            else if (f.type==="jsonb") v = JSON.parse(v)
            else if (f.type==="bigint" || f.type.startsWith("numeric")) v = Number(v)
            else if (f.type==="boolean") v = !!v
            result[f.name] = v
        }
        result[layerSpec.geometry] = geojson(feature)
        return result
    }
    function equalRows(a,b) {
        if (!a || !b || !layerSpec) return JSON.stringify(a)===JSON.stringify(b)
        return Object.keys(a).length===Object.keys(b).length &&
            Object.keys(a).every(k=>JSON.stringify(a[k])===JSON.stringify(b[k]))
    }
    function applyLayer(uid,row,value) {
        if (!value) {
            if (row && !QfLayerUtils.deleteFeature(qgisProject,pointsLayer,row.feature.id,true)) throw Error("Delete failed")
        } else {
            const g = value[layerSpec.geometry]
            const coords = g ? coordinatesText(g.coordinates) : ""
            const geom = QfGeometryUtils.createGeometryFromWkt(g ? g.type+(g.type==="Point" ? "("+coords+")" : coords) : "")
            const feature = row ? row.feature : QfFeatureUtils.createFeature(pointsLayer,geom)
            if (!feature.setAttribute("qc_key",uid)) throw Error("Cannot set key")
            for (const field of layerSpec.fields) {
                let v = value[field.name]
                if (v != null && field.storage==="TEXT") v = field.type==="jsonb" ? JSON.stringify(v) : String(v)
                if (!feature.setAttribute(field.local,v)) throw Error("Cannot set "+field.name)
            }
            editor.currentLayer = pointsLayer
            editor.feature = feature
            if ((g && !editor.changeGeometry(geom)) || !(row ? editor.save() : editor.create()))
                throw Error("Local layer write failed")
        }
        pointsLayer.triggerRepaint()
    }
    function initialState() {
        const s = {seq:0,rev:{},refresh:{},seen:{},aliases:{},conflict:0,issues:[],applying:null}
        const it = QfLayerUtils.createFeatureIterator(qgisProject.mapLayer("qc365_events"))
        try {
            while (it.hasNext()) {
                const f = it.next()
                if (String(f.attribute("kind"))!=="base") continue
                const key = String(f.attribute("qc_key"))
                s.seq = Math.max(s.seq,Number(f.id))
                s.rev[key] = Number(f.attribute("qc_rev"))
                s.seen[key] = values(f)
            }
        } finally { it.close() }
        return s
    }
    function layerEdit(s,e,prior) {
        const uid = s.aliases[e.uid] || e.uid
        const v = e.value
        const patch = {}
        const expected = {}
        if (!v && !prior) return null
        for (const col of layerSpec.columns) {
            const k = col.name
            if (!col.writable) continue
            if (v && (!prior ? v[k]!=null : JSON.stringify(v[k])!==JSON.stringify(prior[k]))) {
                patch[k] = v[k]
                if (prior) expected[k] = prior[k]
            }
        }
        if (prior && v && !Object.keys(patch).length) return null
        const edit = {id:e.id,uid:uid,kind:!v?"delete":(prior?"update":"insert"),rev:prior?s.rev[uid]:0,changes:patch}
        if (prior) edit.expected = v ? expected : prior
        return edit
    }

    function read(key, fallback) {
        let value = fallback
        db.readTransaction(function(tx) {
            const rows = tx.executeSql("SELECT data FROM checkpoint WHERE k=?", [key]).rows
            if (rows.length) value = JSON.parse(rows.item(0).data)
        })
        return value
    }
    function write(key, value) {
        db.transaction(function(tx) {
            tx.executeSql("INSERT OR REPLACE INTO checkpoint VALUES(?,?)", [key, JSON.stringify(value)])
        })
    }
    function attach() {
        generation++
        editing = false
        if (attachLayer()) return
        pointsLayer = (importingDemo || (cached && cached === qgisProject.fileName))
            ? qgisProject.mapLayer("qcloud365_demo_points") || null : null
        importingDemo = false
        path = pointsLayer ? qgisProject.fileName : ""
        if (pointsLayer) {
            cached = path
            write("cached", path)
            status = "Connecting"
            soon.restart()
        }
    }
    function report(message) {
        if (status !== message) console.log("QCloud365", message)
        status = message
    }
    function request(route, data, done) {
        if (!credential) { done(null); return null }
        const xhr = new XMLHttpRequest()
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            if (xhr.status === 401 || xhr.status === 403) {
                root.credential = ""
                done(null)
                root.report("Access denied · check permissions and sign in")
                return
            }
            if (xhr.status !== 200) { done(null); return }
            let reply
            try { reply = JSON.parse(xhr.responseText) } catch(e) { done(null); return }
            done(reply)
        }
        xhr.open(data ? "POST" : "GET", endpoint + route)
        xhr.setRequestHeader("Authorization", "Bearer " + credential)
        if (data) {
            xhr.setRequestHeader("Content-Type","application/json")
            xhr.setRequestHeader("X-QCloud365","demo")
            xhr.send(JSON.stringify(data))
        } else xhr.send()
        return xhr
    }
    function browse() {
        picker.open()
        if (!credential) { report("Enter your device token to sync"); return }
        request("/v2/layers",null,function(reply) {
            if (reply) listLayers(reply.layers)
        })
        request("/projects", null, function(items) {
            projects = items || []
            if (!items) report("Offline · retrying")
            else if (!pointsLayer) report("Choose a project")
            console.log("QCloud365 catalog", projects.length)
        })
    }
    function openDemo() {
        picker.close()
        if (cached && QfFileUtils.fileExists(cached)) {
            iface.loadFile(cached)
        } else {
            request("/tickets", {}, function(ticket) {
                if (!ticket || !ticket.path.startsWith("/download/")) {
                    root.report("Download unavailable · sign in and try again")
                    picker.open()
                    return
                }
                root.importingDemo = true
                iface.importUrl(endpoint + ticket.path, "QCloud365 demo", true)
            })
        }
    }
    function snapshot() {
        const rows = layerSpec ? {} : {"1":null, "2":null}
        const it = QfLayerUtils.createFeatureIterator(pointsLayer)
        try {
            while (it.hasNext()) {
                const f = it.next()
                if (layerSpec) {
                    const key = String(f.attribute("qc_key"))
                    rows[key] = {feature:f,v:values(f)}
                    continue
                }
                const uid = String(f.attribute("uid"))
                if ((uid !== "1" && uid !== "2") || rows[uid]) throw Error("Only the two demo points are supported")
                const coords = f.geometry.asWkt(17).match(/[-+0-9.eE]+/g)
                if (!coords || coords.length !== 2) throw Error("Expected a point")
                const owner = f.attribute("owner"), state = f.attribute("status")
                if (typeof owner !== "string" || typeof state !== "string") throw Error("Fill in both text fields")
                rows[uid] = {feature:f, v:[owner,state,Number(coords[0]),Number(coords[1])]}
            }
        } finally { it.close() }
        return rows
    }
    function apply(uid, row, v) {
        if (layerSpec) return applyLayer(uid,row,v)
        if (!v) {
            if (!QfLayerUtils.deleteFeature(qgisProject, pointsLayer, row.feature.id, true)) throw Error("Delete failed")
        } else {
            const g = QfGeometryUtils.createGeometryFromWkt("POINT("+v[2]+" "+v[3]+")")
            const f = row ? row.feature : QfFeatureUtils.createFeature(pointsLayer, g)
            if (!f.setAttribute("uid",uid) || !f.setAttribute("owner",v[0]) || !f.setAttribute("status",v[1]))
                throw Error("Attribute write failed")
            editor.currentLayer = pointsLayer
            editor.feature = f
            if (!editor.changeGeometry(g) || !(row ? editor.save() : editor.create())) throw Error("Local save failed")
        }
        pointsLayer.triggerRepaint()
    }
    function blocked() {
        const form = iface.findItemByObjectName("featureForm")
        const mode = iface.findItemByObjectName("stateMachine")
        return editing || (form && form.visible) || (mode && mode.state === "digitize")
    }
    function state() {
        if (layerSpec) {
            const saved = read("sync2:"+path,null)
            if (saved) return saved
            const initial = initialState()
            checkpoint(initial,[])
            return initial
        }
        return read("sync2:"+path, {seq:0, rev:{"1":1,"2":1}, refresh:{},
            seen:{"1":["Alex","Open",1,1],"2":["Alex","Open",2,1]},
            conflict:0, issues:[], applying:null})
    }
    function checkpoint(s, receipts) {
        db.transaction(function(tx) {
            for (const receipt of receipts) tx.executeSql("INSERT INTO receipts VALUES(?,?,?,?)",
                [receipt.id,receipt.ephemeral,receipt.rev,receipt.held ? 1 : 0])
            tx.executeSql("INSERT OR REPLACE INTO checkpoint VALUES(?,?)",["sync2:"+path,JSON.stringify(s)])
        })
    }
    function receiptCount() {
        let count = 0
        db.readTransaction(tx => { count = tx.executeSql("SELECT count(*) AS n FROM receipts").rows.item(0).n })
        return count
    }
    // OGR may write geometry and attributes separately in one native commit.
    // Persist only boundaries we observed, never group by time or proximity.
    property int boundary: -1
    function journalEnd() {
        const journal = qgisProject.mapLayer("qc365_events")
        if (!journal) return -1
        const it = QfLayerUtils.createFeatureIterator(journal)
        let last = 0
        try {
            while (it.hasNext()) last = Math.max(last,Number(it.next().id))
        } finally { it.close() }
        return last
    }
    function finishBoundary() {
        if (boundary < 0) return
        const end = journalEnd()
        if (end > boundary) {
            write("boundary:"+path+":"+boundary,end)
            boundary = end
        }
        soon.restart()
    }
    function nextEvents(s) {
        const journal = qgisProject.mapLayer("qc365_events")
        if (!journal) throw Error("Older cache · preserve edits and upgrade the working copy")
        const limit = read("boundary:"+path+":"+s.seq,s.seq+1)
        const it = QfLayerUtils.createFeatureIterator(journal)
        const events = {}
        try {
            while (it.hasNext()) {
                const f = it.next()
                const seq = Number(f.id)
                if (seq <= s.seq || seq > limit) continue
                const uid = String(f.attribute(layerSpec ? "qc_key" : "uid"))
                if (!layerSpec && uid !== "1" && uid !== "2") throw Error("Unsupported point ID")
                if (events[uid] && events[uid].seq > seq) continue
                const id = String(f.attribute("changeid"))
                const kind = String(f.attribute("kind"))
                if (layerSpec) {
                    events[uid] = {id:id,seq:seq,uid:uid,value:kind==="delete"?null:values(f)}
                    continue
                }
                const xy = f.geometry.asWkt(17).match(/[-+0-9.eE]+/g)
                const value = kind === "delete" ? null :
                    [f.attribute("owner"),f.attribute("status"),Number(xy[0]),Number(xy[1])]
                events[uid] = {id:id,seq:seq,uid:uid,value:value}
            }
        } finally { it.close() }
        return Object.keys(events).sort().map(k => events[k])
    }
    function prepare(s) {
        for (;;) {
            const events = nextEvents(s)
            if (!events.length) break
            const edits = []
            for (const e of events) {
                const k = e.uid
                const prior = s.seen[k]
                const v = e.value
                if (s.applying && s.applying.uid === k && equalRows(s.applying.v,v)) {
                    const remoteKey = layerSpec ? (s.aliases[k] || k) : k
                    s.rev[remoteKey] = s.applying.rev
                    delete s.refresh[remoteKey]
                    s.applying = null
                } else if (layerSpec) {
                    const change = layerEdit(s,e,prior)
                    if (change) edits.push(change)
                } else if (JSON.stringify(prior) !== JSON.stringify(v)) {
                    if (!prior) throw Error("New features are outside this demo")
                    const patch = {}
                    if (v) {
                        if (v[0] !== prior[0]) patch.owner = v[0]
                        if (v[1] !== prior[1]) patch.status = v[1]
                        if (v[2] !== prior[2] || v[3] !== prior[3]) patch.geometry = v.slice(2)
                    }
                    const original = {owner:prior[0],status:prior[1],geometry:prior.slice(2)}
                    const expected = {}
                    for (const name in (v ? patch : original)) expected[name] = original[name]
                    edits.push({uid:k,id:e.id,rev:s.rev[k],kind:v ? "update" : "delete",changes:patch,expected:expected})
                }
                s.seq = Math.max(s.seq,e.seq)
                s.seen[k] = v
            }
            if (edits.length) return {body:{client:"QField",edits:edits}}
            checkpoint(s,[])
        }
        const known = Object.assign({},s.rev)
        for (const k in s.refresh) known[k] = 0
        return {body:{client:"QField",known:known,conflict:s.conflict}}
    }
    function receive(s, sent, reply) {
        if (sent.body.edits) {
            const receipts = []
            for (const e of sent.body.edits) {
                const number = reply.ack[e.id]
                if (typeof number !== "string" || !/^[0-9]+$/.test(number)) throw Error("Unexpected QC365 receipt")
                let key = e.uid
                if (layerSpec && e.kind==="insert" && !reply.held) {
                    key = reply.keys[e.uid]
                    if (!key) throw Error("Missing permanent key")
                    s.aliases[e.uid] = key
                }
                if (!reply.held) s.rev[key] = reply.revisions[e.uid]
                s.refresh[key] = true
                receipts.push({id:e.id,ephemeral:number,rev:reply.revisions[e.uid],held:reply.held})
            }
            checkpoint(s,receipts)
            soon.restart()
            return
        }
        if (nextEvents(s).length) { soon.restart(); return }
        const rows = snapshot()
        const incoming = layerSpec ? reply.features : reply.points
        for (const remoteKey in incoming) {
            let k = remoteKey
            if (layerSpec) {
                for (const local in s.aliases) if (s.aliases[local]===remoteKey) k = local
            }
            const row = incoming[remoteKey]
            const current = rows[k] ? rows[k].v : null
            if (!equalRows(current,row.v)) {
                if (blocked()) { report("Return to browse mode to receive changes"); return }
                s.applying = {uid:k,v:row.v,rev:row.rev}
                checkpoint(s,[])
                apply(k,rows[k],row.v)
                // Wait for the journal before advancing the revision.
                soon.restart()
                return
            }
            s.rev[remoteKey] = row.rev
            s.seen[k] = current
            delete s.refresh[remoteKey]
        }
        for (const issue of reply.conflicts) {
            s.conflict = issue.id
            s.issues.push((layerSpec?"Feature ":"Point ")+issue.uid+" · "+issue.fields.join(", "))
        }
        checkpoint(s,[])
        issues = s.issues.join("\n")
        report(issues ? "Conflict recorded" : "Synced")
    }
    function tick() {
        if (!credential || !pointsLayer || busy || editing) return
        try {
            const s = state()
            const sent = prepare(s)
            const session = generation
            busy = true
            const route = layerSpec ? "/v2/layers/"+layerSpec.id+"/sync" : "/v2/sync"
            activeRequest = request(route, sent.body, function(reply) {
                busy = false
                timeout.stop()
                if (!pointsLayer || generation !== session || editing) return
                if (!reply) { report("Offline or rejected · retrying"); return }
                try { receive(s,sent,reply) } catch(e) { report(String(e)) }
            })
            timeout.restart()
        } catch(e) { busy = false; report(String(e)) }
    }

    QfFeatureModel { id: editor; project: qgisProject }
    Timer { id: timeout; interval: 5000; onTriggered: {
        if (root.activeRequest) root.activeRequest.abort()
        root.busy = false
        root.report("Offline · retrying")
    } }
    Timer { id: soon; interval: 80; onTriggered: root.tick() }
    Timer { interval: 900; running: !!root.pointsLayer; repeat: true; onTriggered: root.tick() }
    Connections {
        target: root.pointsLayer
        function onEditingStarted() { root.editing = true; root.boundary = root.journalEnd() }
        function onAfterCommitChanges() { root.finishBoundary() }
        function onEditingStopped() { root.finishBoundary(); root.boundary = -1; root.editing = false; soon.restart() }
    }
    Connections {
        target: iface
        function onImportEnded(path, originalUrl) { if (!path) root.importingDemo = false }
        function onLoadProjectTriggered() { root.generation++; root.pointsLayer = null }
        function onLoadProjectEnded() { root.attach() }
    }
    // Keep all four shortcuts visible where space permits. Restore stock
    // bindings when disabled or if another plugin changes the action count.
    readonly property bool fitRow: !!actions && actions.count === 4 && actions.parent.width >= 340
    readonly property real cellWidth: fitRow ? Math.floor(actions.parent.width / 4) : (actions ? actions.itemWidth : 100)
    Repeater {
        model: root.fitRow ? [0,2,3] : []
        delegate: Item {
            Binding {
                target: root.fitRow ? root.actions.itemAt(modelData) : null
                property: "width"
                value: root.cellWidth
                when: root.fitRow
            }
        }
    }
    QfWelcomeAction {
        id: welcome
        width: root.cellWidth
        iconSource: QfTheme.getThemeVectorIcon("ic_cloud_active_24dp")
        iconColor: "#137865"
        label: "QCloud365\nprojects"
        onClicked: root.browse()
    }
    Button {
        id: toolbar
        text: root.issues ? "365 !" : "365"
        visible: !!root.pointsLayer
        onClicked: root.browse()
    }
    Popup {
        id: picker
        parent: toolbar.Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(340, parent ? parent.width - 24 : 340)
        modal: true
        padding: 20
        background: Rectangle { radius: 12; color: QfTheme.mainBackgroundColor }
        contentItem: Column {
            spacing: 12
            Label { color: QfTheme.mainTextColor; text: "QCloud365"; font.bold: true; font.pixelSize: 22 }
            Label { color: QfTheme.mainTextColor; text: root.status; width: parent.width; wrapMode: Text.Wrap }
            Label { color: QfTheme.mainTextColor; text: root.issues; visible: !!text; width: parent.width; wrapMode: Text.Wrap }
            TextField {
                id: secret
                width: parent.width
                placeholderText: "Device token"
                echoMode: TextInput.Password
                visible: !root.credential
            }
            Button {
                visible: !root.credential
                text: "Sign in"
                enabled: !!secret.text.trim()
                onClicked: {
                    root.credential = secret.text.trim()
                    secret.clear()
                    root.browse()
                }
            }
            ListView {
                id: registeredList
                visible: count > 0
                height: Math.min(152,count*50)
                width: parent.width
                clip: true
                model: root.layerChoices
                delegate: Button {
                    width: registeredList.width
                    height: 48
                    text: modelData.schema+"."+modelData.table+(root.copies[modelData.id]?" · cached":"")
                    onClicked: root.openLayer(modelData)
                }
            }
            Button {
                id: openButton
                text: root.cached ? "Open QCloud365 demo · cached" : (root.projects.length ? root.projects[0].name : "Waiting for service")
                enabled: !!root.cached || root.projects.length > 0
                width: parent.width
                height: 48
                background: Rectangle { radius: 8; color: openButton.down ? "#0b5549" : "#137865" }
                contentItem: Label { text: openButton.text; color: "white"; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                onClicked: root.openDemo()
            }
            Button {
                text: "Close"
                flat: true
                anchors.horizontalCenter: parent.horizontalCenter
                onClicked: picker.close()
            }
        }
    }
    Component.onCompleted: {
        db = LocalStorage.openDatabaseSync("QCloud365_demo","1.0","Revisions",1000000)
        db.transaction(tx => tx.executeSql("CREATE TABLE IF NOT EXISTS checkpoint (k TEXT PRIMARY KEY, data TEXT)"))
        db.transaction(tx => tx.executeSql("CREATE TABLE IF NOT EXISTS receipts (local_id TEXT PRIMARY KEY, ephemeral_id TEXT, rev INTEGER, held INTEGER)"))
        cached = read("cached","")
        copies = read("copies",{})
        listLayers([])
        actions = iface.findItemByObjectName("welcomeActionsContainer")
        if (actions) actions.insertItem(1,welcome)
        iface.addItemToPluginsToolbar(toolbar)
        console.log("QCloud365 ready", actions)
        attach()
    }
}
