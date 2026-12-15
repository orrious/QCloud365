import QtQuick
import QtQuick.Controls
import QtQuick.LocalStorage
import org.qfield.core
import org.qfield.gui
import org.qgis

Item {
    id: root
    required property var host
    readonly property var db: host.db
    readonly property string credential: host.credential
    readonly property string journalId: layerSpec && layerSpec.journalId || "oneqgis_events"
    function read(key, fallback) { return host.read(key, fallback) }
    function write(key, value) { host.write(key, value) }
    function report(message) { host.report(message) }
    function request(route, data, done) { return host.request(route, data, done) }
    property bool reviewOnly: false
    property bool revoked: false
    function isolate() {
        const s=state()
        const queue=read("review",[])
        for (;;) {
            const cmd=prepare(s).body
            if (!cmd.edits) break
            if (!layerSpec.reviewProof) throw Error("Review proof unavailable · preserve local edits")
            for (const edit of cmd.edits) s.refresh[edit.uid]=true
            cmd.proof=layerSpec.reviewProof
            queue.push({layer:layerSpec.id,body:cmd})
            db.transaction(function(tx) {
                tx.executeSql("INSERT OR REPLACE INTO checkpoint VALUES('review',?)",[JSON.stringify(queue)])
                tx.executeSql("INSERT OR REPLACE INTO checkpoint VALUES(?,?)",["sync2:"+path,JSON.stringify(s)])
            })
        }
        host.sendReviews()
    }
    function reset() {
        reviewOnly=false
        revoked=false
        synced = false
        generation++
        pending = false
        soon.stop()
        retry.stop()
        pointsLayer = null
        editing = false
        boundary = -1
        timeout.stop()
        if (activeRequest) activeRequest.abort()
        activeRequest = null
        busy = false
        issues = ""
    }
    property bool pending: false
    function start() {
        if (busy || editing || host.upgrading) pending = true
        else soon.restart()
    }
    property var pointsLayer: null
    property string path: ""
    property string issues: ""
    property bool editing: false
    property bool busy: false
    property bool synced: false
    function readyForUpdate() {
        if (!synced || busy || blocked() || !pointsLayer) return false
        const s = state()
        return !s.applying && !s.issues.length && !Object.keys(s.refresh).length && journalEnd()===s.seq
    }
    property int generation: 0
    property var activeRequest: null

    property var layerSpec: null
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
    function values(feature,journal) {
        const result = {}
        for (const f of layerSpec.fields) {
            let v = feature.attribute(journal && f.journalLocal || f.local)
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
            if (!feature.setAttribute(layerSpec.localKey || "qc_key",uid)) throw Error("Cannot set key")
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
        const it = QfLayerUtils.createFeatureIterator(qgisProject.mapLayer(journalId))
        try {
            while (it.hasNext()) {
                const f = it.next()
                if (String(f.attribute("kind"))!=="base") continue
                const key = String(f.attribute("qc_key"))
                s.seq = Math.max(s.seq,Number(f.id))
                s.rev[key] = Number(f.attribute("qc_rev"))
                s.seen[key] = values(f,true)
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

    function snapshot() {
        const rows = layerSpec ? {} : {"1":null, "2":null}
        const it = QfLayerUtils.createFeatureIterator(pointsLayer)
        try {
            while (it.hasNext()) {
                const f = it.next()
                if (layerSpec) {
                    const key = String(f.attribute(layerSpec.localKey || "qc_key"))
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
        const journal = qgisProject.mapLayer(journalId)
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
        const journal = qgisProject.mapLayer(journalId)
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
                    events[uid] = {id:id,seq:seq,uid:uid,value:kind==="delete"?null:values(f,true)}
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
    function scrubJournal(key) {
        const journal=qgisProject.mapLayer(journalId)
        const remove=[]
        const it=QfLayerUtils.createFeatureIterator(journal)
        try {
            while (it.hasNext()) {
                const f=it.next()
                if (String(f.attribute("qc_key"))===key) remove.push(f.id)
            }
        } finally { it.close() }
        const ro=journal.readOnly
        try {
            journal.readOnly=false
            for (const fid of remove)
                if (!QfLayerUtils.deleteFeature(qgisProject,journal,fid,true)) throw Error("Cannot clear local journal")
        } finally { journal.readOnly=ro }
    }
    function receive(s, sent, reply) {
        if (sent.body.edits) {
            const receipts = []
            for (const e of sent.body.edits) {
                const number = reply.ack[e.id]
                if (typeof number !== "string" || !/^[0-9]+$/.test(number)) throw Error("Unexpected oneQGIS receipt")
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
            if (row.evict) {
                host.forgetHistory()
                if (!rows[k]) {
                    scrubJournal(k)
                    delete s.rev[remoteKey]
                    delete s.seen[k]
                    delete s.refresh[remoteKey]
                    delete s.aliases[k]
                    continue
                }
            }
            const current = rows[k] ? rows[k].v : null
            if (!equalRows(current,row.v)) {
                if (blocked()) { report("Return to browse mode to receive changes"); return }
                s.applying = {uid:k,v:row.v,rev:row.rev}
                checkpoint(s,[])
                const readOnly=pointsLayer.readOnly
                try {
                    if (readOnly) pointsLayer.readOnly=false
                    apply(k,rows[k],row.v)
                } finally { if (readOnly) pointsLayer.readOnly=true }
                // Wait for the journal before advancing the revision.
                soon.restart()
                return
            }
            s.rev[remoteKey] = row.rev
            s.seen[k] = current
            delete s.refresh[remoteKey]
        }
        if (reply.replaceConflicts) s.issues = []
        for (const issue of reply.conflicts) {
            s.conflict = issue.id
            s.issues.push((layerSpec?"Feature ":"Point ")+issue.uid+" · "+issue.fields.join(", "))
        }
        checkpoint(s,[])
        issues = s.issues.join("\n")
        synced = true
        host.reconsiderUpdate()
        report(issues ? "Conflict recorded" : "Synced")
    }
    function tick() {
        if (!credential || !pointsLayer) return
        if (revoked) { host.checkAccess(); return }
        if (busy || editing || host.upgrading) { pending = true; return }
        pending = false
        retry.stop()
        synced = false
        try {
            if (reviewOnly && layerSpec.reviewProof) isolate()
            const s = state()
            const sent = prepare(s)
            const session = generation
            busy = true
            const route = layerSpec ? "/v2/layers/"+layerSpec.id+"/sync" : "/v2/sync"
            activeRequest = request(route, sent.body, function(reply,code) {
                busy = false
                timeout.stop()
                if (!pointsLayer || generation !== session || editing) return
                if (code===403 && layerSpec) {
                    if (sent.body.edits && layerSpec.reviewProof) isolate()
                    return
                }
                if (!reply) { retry.restart(); report("Offline or rejected · retrying"); return }
                if (pending) soon.restart()
                try { receive(s,sent,reply) } catch(e) { report(String(e)) }
            })
            timeout.restart()
        } catch(e) { busy = false; report(String(e)) }
    }

    QfFeatureModel { id: editor; project: qgisProject }
    Timer { id: timeout; interval: 5000; onTriggered: {
        if (root.activeRequest) root.activeRequest.abort()
        root.busy = false
        retry.restart()
        root.report("Offline · retrying")
    } }
    Timer { id: soon; interval: 80; onTriggered: root.tick() }
    Timer { id: retry; interval: 1500; onTriggered: root.start() }
    Connections {
        target: iface.findItemByObjectName("featureForm")
        function onVisibleChanged() {
            if (!target.visible) {
                if (!root.synced && root.pointsLayer) root.start()
                host.reconsiderUpdate()
            }
        }
    }
    Connections {
        target: iface.findItemByObjectName("stateMachine")
        function onStateChanged() {
            if (target.state!=="digitize") {
                if (!root.synced && root.pointsLayer) root.start()
                host.reconsiderUpdate()
            }
        }
    }
    Connections {
        target: root.pointsLayer
        function onEditingStarted() { root.editing = true; root.boundary = root.journalEnd() }
        function onAfterCommitChanges() { root.finishBoundary() }
        function onEditingStopped() { root.finishBoundary(); root.boundary = -1; root.editing = false; soon.restart() }
    }
}
