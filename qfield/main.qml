import "History.js" as History
import QtQuick
import QtWebSockets
import QtQuick.Controls
import QtQuick.LocalStorage
import org.qfield.core
import org.qfield.gui
import org.qgis

Item {
    id: root
    readonly property string endpoint: "http://127.0.0.1:8765"
    readonly property bool oidc: false
    property bool signingIn: false
    property string renewal: ""
    Timer { id: renewTimer; onTriggered: root.renewSession() }
    property string credential: ""
    property var actions
    property var db
    property string cached: ""
    property var projects: []
    property string status: "Ready"
    property bool importingDemo: false
    LayerSync { id: primary; host: root }
    Component { id: workerFactory; LayerSync { host: root } }
    property alias layerSpec: primary.layerSpec
    property alias pointsLayer: primary.pointsLayer
    property alias path: primary.path
    property var workers: []
    readonly property string issues: [primary].concat(workers).map(w=>w.issues).filter(x=>!!x).join("\n")
    property var shared: []
    property var savedProjects: ({})
    property var pendingProject: null
    property var activeProject: null
    property var updateTarget: null
    property bool upgrading: false
    readonly property bool updated: !!updateTarget
    property int projectEpoch: 0
    property int catalogRequest: 0
    property var updateRequest: null
    Timer {
        id: ticketTimeout
        interval: 5000
        onTriggered: {
            if (root.updateRequest) root.updateRequest.abort()
            root.updateRequest = null
            root.upgrading = false
            root.updateTarget = null
        }
    }
    property var stream: null
    Timer { id: reconnect; interval: 1500; onTriggered: root.subscribe() }
    Timer { id: switchWhenReady; interval: 100; onTriggered: root.tryUpdate() }
    onCredentialChanged: { Qt.callLater(subscribe); if (oidc) Qt.callLater(checkAccess) }
    onPointsLayerChanged: Qt.callLater(subscribe)
    onUpdateTargetChanged: if (updateTarget) switchWhenReady.restart()
    Component {
        id: channel
        WebSocket {
            id: ws
            url: "ws"+root.endpoint.slice(4)+"/v2/events"
            onTextMessageReceived: function(message) {
                if (root.stream===ws) root.notified(JSON.parse(message))
            }
            onStatusChanged: {
                if (root.stream!==ws) return
                if (status===WebSocket.Open) {
                    const scope = root.activeProject ? {project:root.activeProject.id} :
                        (root.layerSpec ? {layer:root.layerSpec.id} : {demo:true})
                    scope.token = root.credential
                    sendTextMessage(JSON.stringify(scope))
                } else if (status===WebSocket.Error || status===WebSocket.Closed) {
                    root.report("Offline · reconnecting")
                    reconnect.restart()
                }
            }
        }
    }
    property bool sendingReview: false
    property bool checkingAccess: false
    property bool checkAgain: false
    property double tokenDeadline: 0
    property string offlineMode: "edit"
    Timer { id: expiry; onTriggered: root.enforceExpiry() }
    function enforceExpiry() {
        if (!oidc || !db) return
        const policy=read("policy",null)
        const left=policy ? policy.expires+policy.days*86400000-Date.now() : -1
        const protect=policy && (policy.encrypted || [])
        const locked=protect && (protect.includes("*") || (activeProject ? protect.includes(activeProject.id) : protect.length>0))
        offlineMode=locked ? "locked" : left>=0 ? "edit" : (!policy || policy.requireLogin ? "locked" : "read")
        if (offlineMode==="edit") {
            expiry.interval=Math.min(2000000000,left+100)
            expiry.restart()
            return
        }
        if (offlineMode==="locked") historyPanel.close()
        for (const w of [primary].concat(workers)) {
            if (!w.pointsLayer || !w.layerSpec) continue
            if (offlineMode==="read") w.pointsLayer.readOnly=true
            else lockLayer(w,false)
        }
        report("Offline editing expired · sign in again")
    }
    function forgetHistory() {
        db.transaction(tx=>tx.executeSql("DELETE FROM checkpoint WHERE k LIKE 'history:%'"))
        historyPanel.serial++
        historyPanel.useLocal(null)
        historyMap.layers=[]
        detail.text=""
    }
    function lockLayer(worker,purge) {
        const spec=worker.layerSpec
        const id=spec.id
        if (!/^[0-9a-f-]{36}$/.test(id)) throw Error("Invalid layer")
        const file=qgisProject.fileName
        const folder=QfFileUtils.absolutePath(file)
        const journal=worker.journalId
        const source=folder+"/"+(spec.mapId ? id+".gpkg" : "features.gpkg")
        const original=worker.path
        const mid=spec.mapId || "qc_"+id.replace(/-/g,"")
        worker.reset()
        QfProjectUtils.removeMapLayer(qgisProject,mid)
        QfProjectUtils.removeMapLayer(qgisProject,journal)
        if (purge) {
            forgetHistory()
            write("sync2:"+original,null)
            if (activeProject) {
                delete savedProjects[revision(activeProject)]
                write("shared",savedProjects)
                shared=shared.filter(p=>p.id!==activeProject.id)
            } else {
                delete copies[id]
                write("copies",copies)
                layerChoices=layerChoices.filter(s=>s.id!==id)
            }
            Qt.callLater(function() {
                const files=[source,source+"-wal",source+"-shm",source+"-journal"].filter(f=>QfFileUtils.fileExists(f))
                QfFileUtils.deleteFiles(files)
                if (QfFileUtils.fileExists(source)) root.report("Authorization Required · removal pending")
            })
            report("🔒 Authorization Required")
        }
    }
    function sendReviews() {
        if (sendingReview || !credential) return
        const queue=read("review",[])
        if (!queue.length) return
        const first=queue[0]
        sendingReview=true
        request("/v2/layers/"+first.layer+"/review",first.body,function(reply) {
            sendingReview=false
            if (!reply || !first.body.edits.every(e=>reply.ack && reply.ack[e.id])) return
            const pending=read("review",[])
            if (pending[0].body.edits[0].id!==first.body.edits[0].id) return
            db.transaction(function(tx) {
                for (const e of first.body.edits)
                    tx.executeSql("INSERT OR IGNORE INTO receipts VALUES(?,?,?,?)",
                        [e.id,reply.ack[e.id],reply.revisions[e.uid],reply.held?1:0])
                tx.executeSql("INSERT OR REPLACE INTO checkpoint VALUES('review',?)",[JSON.stringify(pending.slice(1))])
            })
            sendReviews()
        })
    }
    function checkAccess() {
        if (!oidc || !credential || !db) return
        if (checkingAccess) { checkAgain=true; return }
        const layers={}
        for (const id in copies) layers[id]=[]
        for (const ref in savedProjects)
            for (const s of savedProjects[ref].meta.layers) layers[s.id]=[]
        const token=credential, epoch=projectEpoch
        checkingAccess=true
        request("/v2/access",{layers:layers},function(reply) {
            checkingAccess=false
            if (checkAgain) { checkAgain=false; Qt.callLater(checkAccess) }
            if (!reply || token!==credential || reply.actor!==read("owner","")) return
            const scopes={}
            for (const id in reply.layers) if (reply.layers[id].rls) scopes[id]=reply.layers[id].scope
            if (JSON.stringify(read("scopes",{}))!==JSON.stringify(scopes)) forgetHistory()
            write("scopes",scopes)
            write("policy",{days:reply.days,requireLogin:reply.requireLogin,expires:tokenDeadline,encrypted:reply.encrypted})
            const denied={}
            for (const id in reply.layers) if (reply.layers[id].state==="revoked") denied[id]=true
            write("denied",denied)
            if (Object.keys(denied).length) forgetHistory()
            if (epoch!==projectEpoch) { Qt.callLater(checkAccess); return }
            for (const w of [primary].concat(workers)) {
                if (!w.layerSpec || !w.pointsLayer) continue
                const a=reply.layers[w.layerSpec.id]
                if (!a || a.state==="unavailable") continue
                if (a.state==="revoked") {
                    if (w.editing || w.busy) { w.pending=true; w.revoked=true; continue }
                    w.isolate()
                    lockLayer(w,true)
                } else {
                    w.reviewOnly=!a.editable
                    w.pointsLayer.readOnly=!a.editable
                    w.start()
                }
            }
            enforceExpiry()
            sendReviews()
        })
    }
    function subscribe() {
        reconnect.stop()
        const old = stream
        stream = null
        if (old) { old.active = false; old.destroy() }
        if (!credential || !pointsLayer) return
        stream = channel.createObject(root)
        stream.active = true
    }
    function notified(event) {
        if (event.type==="access" || event.type==="ready") checkAccess()
        if (historyPanel.visible && !historyRefresh.running) historyRefresh.start()
        const all = event.type==="ready" || event.type==="settings"
        if (activeProject && (all || event.type==="projects" || event.type==="catalog"))
            checkProjects()
        for (const w of [primary].concat(workers)) {
            if (all || (event.type==="demo" && !w.layerSpec) ||
                    (event.type==="layer" && w.layerSpec && w.layerSpec.id===event.layer)) w.start()
        }
    }
    function reconsiderUpdate() {
        if (updateTarget) switchWhenReady.restart()
    }
    function safeToSwitch() {
        return activeProject && !pendingProject && !pendingLayer && !importingDemo && !picker.visible && !historyPanel.visible &&
               [primary].concat(workers).every(w=>w.readyForUpdate())
    }
    function tryUpdate() {
        if (!updateTarget || !safeToSwitch()) return
        const meta = updateTarget
        const epoch = projectEpoch
        const key = revision(meta)
        const cached = savedProjects[key]
        if (cached && QfFileUtils.fileExists(cached.path)) {
            updateTarget = null
            iface.loadFile(cached.path)
            return
        }
        upgrading = true
        ticketTimeout.restart()
        updateRequest = request("/v2/projects/"+meta.id+"/"+meta.version+"/tickets",{},function(ticket) {
            if (epoch!==projectEpoch) return
            ticketTimeout.stop()
            updateRequest = null
            upgrading = false
            if (!ticket || !ticket.path.startsWith("/download/")) {
                updateTarget = null
                report("Update deferred · retrying on refresh")
                return
            }
            if (!updateTarget || revision(updateTarget)!==key || !safeToSwitch()) return
            pendingProject = meta
            upgrading = true
            updateTarget = null
            iface.importUrl(endpoint+ticket.path,"QP-"+key,true)
        })
    }
    function checkProjects() {
        const seq = ++catalogRequest
        const epoch = projectEpoch
        request("/v2/projects",null,function(reply) {
            if (!reply || seq!==catalogRequest || epoch!==projectEpoch) return
            listProjects(reply.projects)
            updateTarget = activeProject && reply.projects.find(p=>p.id===activeProject.id && p.version!==activeProject.version) || null
        })
    }
    function revision(meta) { return meta.id+"-"+meta.version }
    function listProjects(items) {
        const result = items.slice()
        const last = {}
        for (const key in savedProjects) {
            const copy = savedProjects[key]
            if (!QfFileUtils.fileExists(copy.path)) continue
            if (oidc && copy.meta.layers.some(s=>read("denied",{})[s.id])) continue
            const id = copy.meta.id
            if (!last[id] || (copy.opened || 0)>=(last[id].opened || 0)) last[id] = copy
        }
        for (const id in last) {
            const index = result.findIndex(item=>item.id===id)
            if (index<0) result.push(last[id].meta)
            else result[index] = last[id].meta
        }
        shared = result
    }
    function openProject(meta) {
        picker.close()
        const key = revision(meta)
        const cachedProject = savedProjects[key]
        if (cachedProject && QfFileUtils.fileExists(cachedProject.path)) {
            iface.loadFile(cachedProject.path)
            return
        }
        request("/v2/projects/"+meta.id+"/"+meta.version+"/tickets",{},function(ticket) {
            if (!ticket || !ticket.path.startsWith("/download/")) {
                report("Project unavailable · refresh the list")
                picker.open()
                return
            }
            pendingProject = meta
            iface.importUrl(endpoint+ticket.path,"QP-"+key,true)
        })
    }
    function detach() {
        historyPanel.close()
        activeProject = null
        projectEpoch++
        ticketTimeout.stop()
        if (updateRequest) updateRequest.abort()
        updateRequest = null
        updateTarget = null
        upgrading = false
        primary.reset()
        for (const worker of workers) { worker.reset(); worker.destroy() }
        workers = []
    }
    function attachProject() {
        const file = qgisProject.fileName
        if (!file) return false
        let meta = pendingProject
        pendingProject = null
        for (const key in savedProjects)
            if (savedProjects[key].path===file) meta = savedProjects[key].meta
        if (!meta || !file.endsWith("QP-"+revision(meta)+".qgs")) return false
        if (!meta.layers.every(s=>qgisProject.mapLayer(s.mapId) && qgisProject.mapLayer(s.journalId))) {
            report("Missing project layers")
            return false
        }
        savedProjects[revision(meta)] = {path:file,meta:meta,opened:Date.now()}
        write("shared",savedProjects)
        listProjects(shared)
        const extra = []
        for (let i=0;i<meta.layers.length;i++) {
            const spec = meta.layers[i]
            const worker = i===0 ? primary : workerFactory.createObject(root)
            worker.layerSpec = spec
            worker.path = file+"#"+spec.id
            worker.pointsLayer = qgisProject.mapLayer(spec.mapId)
            if (i>0) extra.push(worker)
        }
        workers = extra
        activeProject = meta
        report("Connecting")
        return true
    }
    property var layerChoices: []
    property var copies: ({})
    property var pendingLayer: null
    function listLayers(available) {
        const result = available.slice()
        for (const id in copies) {
            if (oidc && read("denied",{})[id]) continue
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
            return true
        }
        return false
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
        detach()
        if (oidc) {
            Qt.callLater(checkAccess)
            if (!credential) Qt.callLater(enforceExpiry)
        }
        if (attachProject()) return
        if (attachLayer()) return
        pointsLayer = (importingDemo || (cached && cached === qgisProject.fileName))
            ? qgisProject.mapLayer("oneqgis_demo_points") || null : null
        importingDemo = false
        path = pointsLayer ? qgisProject.fileName : ""
        if (pointsLayer) {
            cached = path
            write("cached", path)
            status = "Connecting"
        }
    }
    function report(message) {
        if (status !== message) console.log("oneQGIS", message)
        status = message
    }
    function request(route, data, done) {
        if (!credential) { done(null); return null }
        const activeToken=credential
        const xhr = new XMLHttpRequest()
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            if (xhr.status === 401 || xhr.status === 403) {
                if (activeToken!==root.credential) { done(null); return }
                if (xhr.status===403 && oidc && route!=="/v2/access") {
                    done(null,403)
                    if (!route.endsWith("/review")) Qt.callLater(checkAccess)
                    return
                }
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
            xhr.setRequestHeader("X-oneQGIS","demo")
            xhr.send(JSON.stringify(data))
        } else xhr.send()
        return xhr
    }
    function setSession(session) {
        renewTimer.stop()
        renewal=session.refresh || ""
        if (session.token) tokenDeadline=Date.now()+session.remaining*1000
        credential=session.token || ""
        if (renewal) {
            renewTimer.interval=session.refresh_in*1000
            renewTimer.start()
        }
    }
    function renewSession() {
        const key=renewal
        if (!key) return
        const xhr=new XMLHttpRequest()
        xhr.onreadystatechange=function() {
            if (xhr.readyState!==XMLHttpRequest.DONE || root.renewal!==key) return
            if (!xhr.status || xhr.status>=500 || xhr.status===429) {
                renewTimer.interval=30000
                renewTimer.start()
                return
            }
            if (xhr.status===200) {
                try {
                    root.setSession(JSON.parse(xhr.responseText))
                    return
                } catch(e) {}
            }
            root.setSession({})
            root.report("Session expired. Sign in again to resume synchronization.")
        }
        xhr.open("POST",endpoint+"/auth/refresh")
        xhr.setRequestHeader("Content-Type","application/json")
        xhr.send(JSON.stringify({refresh:key}))
    }
    function signIn(value) {
        if (!oidc) {
            credential=value
            browse()
            return
        }
        signingIn=true
        const xhr=new XMLHttpRequest()
        xhr.onreadystatechange=function() {
            if (xhr.readyState!==XMLHttpRequest.DONE) return
            root.signingIn=false
            try {
                if (xhr.status===200) {
                    const result=JSON.parse(xhr.responseText)
                    const owner=root.read("owner","")
                    if (owner && owner!==result.actor) {
                        root.signOut(result.token)
                        root.report("Use a separate QField profile for this account to protect pending edits.")
                        return
                    }
                    root.write("owner",result.actor)
                    root.setSession(result)
                    root.browse()
                    return
                }
            } catch(e) {}
            root.report("Sign-in failed. Request a new sign-in code.")
        }
        xhr.open("POST",endpoint+"/auth/exchange")
        xhr.setRequestHeader("Content-Type","application/json")
        xhr.send(JSON.stringify({code:value}))
    }
    function signOut(token) {
        setSession({})
        const xhr=new XMLHttpRequest()
        xhr.open("POST",endpoint+"/auth/logout")
        xhr.setRequestHeader("Authorization","Bearer "+token)
        xhr.setRequestHeader("Content-Type","application/json")
        xhr.onreadystatechange=function() {
            if (xhr.readyState===XMLHttpRequest.DONE && xhr.status!==200)
                root.report("Signed out locally. Server revocation could not be confirmed.")
        }
        xhr.send("{}")
    }
    function browse() {
        picker.open()
        if (!credential) { report(oidc ? "Sign in with your organization" : "Enter your device token to sync"); return }
        checkProjects()
        request("/v2/layers",null,function(reply) {
            if (reply) listLayers(reply.layers)
        })
        request("/projects", null, function(items) {
            projects = items || []
            if (!items) report("Offline · retrying")
            else if (!pointsLayer) report("Choose a project")
            console.log("oneQGIS catalog", projects.length)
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
                iface.importUrl(endpoint + ticket.path, "oneQGIS demo", true)
            })
        }
    }
    Connections {
        target: iface
        function onImportEnded(path, originalUrl) {
            if (!path) {
                root.importingDemo = false
                root.pendingProject = null
                root.pendingLayer = null
                root.upgrading = false
            }
        }
        function onLoadProjectTriggered() { root.detach() }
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
    Drawer {
        id: historyPanel
        parent: toolbar.Overlay.overlay
        edge: Qt.LeftEdge
        interactive: visible
        width: Math.min(410, parent ? parent.width * 0.92 : 340)
        height: parent ? parent.height : 500
        property var entries: []
        property var events: []
        property var conflicts: []
        property var expanded: ({})
        property var offline: null
        property string availability: ""
        function redraw() {
            if (!root.activeProject) return
            entries=conflicts.concat(History.rows(events,root.activeProject.layers,expanded))
        }
        function choose(row) {
            historyMap.layers=[]
            selected=null
            stamp.text=row.at
            if (row.load) {
                const ticket=++serial
                const page=events
                root.request("/v2/projects/"+root.activeProject.id+"/timeline",{before:row.load.before},function(data){
                    if (!data || ticket!==serial) return
                    events=History.expandPage(page,row.load,data.events)
                    redraw()
                })
                return
            }
            if (row.key) {
                expanded[row.key]=!expanded[row.key]
                detail.text=row.from+" → "+row.at
                redraw()
                return
            }
            selected=row.event || row
            detail.text=JSON.stringify(selected,null,2)
        }
        function cacheKey() {
            return "history:"+root.activeProject.id+":"+Qt.md5(root.oidc ? root.read("owner","") : root.credential)
        }
        function download() {
            if (!root.activeProject || !root.credential) return
            const key=cacheKey()
            const ticket=++serial
            availability="Downloading history…"
            const options={days:historyDays.value,maxBytes:historySize.value*1048576}
            const previous=keepHistory.checked && root.read(key,null)
            if (previous) options.start=previous.start
            root.write("historyOptions",{days:historyDays.value,size:historySize.value,keep:keepHistory.checked})
            root.request("/v2/projects/"+root.activeProject.id+"/timeline",{window:options},function(data) {
                if (ticket!==serial || !root.activeProject || cacheKey()!==key) return
                if (!data || data.project!==root.activeProject.id) {
                    availability="Download failed · existing cache unchanged"
                    return
                }
                try {
                    root.write(key,data)
                    useLocal(data)
                } catch(e) { availability="Cannot store history" }
            })
        }
        function useLocal(data) {
            offline=data
            selected=null
            pluginActions=[]
            before=""
            conflicts=[]
            events=data?History.history(data):[]
            availability=data?"Cached · "+data.start.slice(0,10)+" – "+data.end.slice(0,16).replace("T"," ")+" UTC":"No cached history"
            redraw()
        }
        function local() {
            if (!root.activeProject || root.offlineMode==="locked") return
            serial++
            useLocal(root.read(cacheKey(),null))
        }
        property var pluginActions: []
        property var selected: null
        property string before: ""
        property int serial: 0
        function load(older) {
            if (!root.activeProject || !visible) return
            const ticket = ++serial
            root.request("/v2/projects/"+root.activeProject.id+"/timeline",older ? {calendar:true,before:before} : {calendar:true},function(data) {
                if (ticket!==serial) return
                if (!data) {
                    if (root.credential) local()
                    else { useLocal(null); detail.text="Sign in to view history" }
                    return
                }
                offline=null
                availability=""
                pluginActions=data.actions || []
                conflicts=data.conflicts
                events=older ? events.concat(data.events) : data.events
                redraw()
                before=data.before || ""
            })
        }
        function preview(entry) {
            if (!root.activeProject) return
            selected=null
            const ticket=++serial
            const body={at:stamp.text}
            if (entry) body.entry=entry
            function show(data) {
                if (serial!==ticket) return
                historyMap.layers=data && !entry ? data.layers : []
                if (data && entry) { detail.text=JSON.stringify(data.data,null,2); return }
                detail.text=data ? "Read only · "+data.at+"\n"+data.layers.map(s=>s.table+"\n"+JSON.stringify(s.features,null,2)).join("\n") : "Snapshot unavailable"
            }
            if (offline) {
                if (!entry) show(History.snapshot(offline,body.at))
                return
            }
            root.request("/v2/projects/"+root.activeProject.id+"/timeline",body,show)
        }
        function decide(choice) {
            if (!selected || !root.activeProject) return
            const id="xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g,function(k){
                const n=Math.floor(Math.random()*16)
                return (k==="x"?n:8+(n%4)).toString(16)
            })
            const body={choice:choice,id:id,proposal:selected.id,version:selected.version}
            selected=null
            const epoch=root.projectEpoch
            root.request("/v2/projects/"+root.activeProject.id+"/resolve",body,function(result){
                if (epoch!==root.projectEpoch) return
                detail.text=result ? "Resolved" : "Unable to resolve. Review the latest values."
                historyPanel.load(false)
            })
        }
        onOpened: load(false)
        onClosed: { offline=null; availability=""; events=[]; conflicts=[]; expanded={}; historyMap.layers=[]; pluginActions=[]; serial++; entries=[]; selected=null; detail.text=""; stamp.text=""; root.reconsiderUpdate() }
        Timer { id: historyRefresh; interval: 300; onTriggered: { if (!historyPanel.offline) historyPanel.load(false) } }
        contentItem: Column {
            spacing: 4
            Label { text: "oneQGIS Timeline · UTC"; font.bold: true; padding: 8 }
            Row {
                Button { text: "Latest"; onClicked: historyPanel.load(false) }
                Button { text: "Older"; enabled: !!historyPanel.before; onClicked: historyPanel.load(true) }
                Button { text: "Close"; onClicked: historyPanel.close() }
            }
            Row {
                Button { text: "Cache history"; enabled: !!root.credential; onClicked: historyPanel.download() }
                Button { text: "Cached"; enabled: root.offlineMode!=="locked"; onClicked: historyPanel.local() }
            }
            CheckBox { id: keepHistory; text: "Keep downloaded history" }
            Row {
                Label { text: "Days" }
                SpinBox { id: historyDays; from: 1; to: 36500; value: 30; editable: true; width: 124 }
                Label { text: "MiB" }
                SpinBox { id: historySize; from: 1; to: 16; value: 16; editable: true; width: 112 }
            }
            Label { text: historyPanel.availability; width: parent.width; wrapMode: Text.Wrap; visible: !!text }
            ListView {
                width: parent.width
                height: Math.max(80,parent.height*0.23)
                clip: true
                model: historyPanel.entries
                delegate: Button {
                    width: ListView.view.width
                    text: modelData.label || ("⚠ Conflict · "+modelData.actor)
                    font.bold: !!modelData.key || !!modelData.heading
                    flat: !!modelData.event
                    onClicked: historyPanel.choose(modelData)
                }
            }
            TextField { id: stamp; width: parent.width; placeholderText: "YYYY-MM-DDTHH:MM:SSZ" }
            Button { text: "View read-only snapshot"; enabled: !!stamp.text; onClicked: historyPanel.preview() }
            Row {
                visible: !!historyPanel.selected && !!historyPanel.selected.editable
                Button { text: "Keep current"; onClicked: historyPanel.decide("current") }
                Button { text: "Apply proposal"; onClicked: historyPanel.decide("proposal") }
            }
            ComboBox {
                visible: count>0
                model: historyPanel.pluginActions
                displayText: "Snapshot actions…"
                onActivated: function(index) { historyPanel.preview(model[index]) }
            }
            Canvas {
                id: historyMap
                property var layers: []
                visible: layers.length>0
                width: parent.width
                height: visible ? Math.min(145,parent.height*0.18) : 0
                onLayersChanged: requestPaint()
                onPaint: {
                    const ctx=getContext("2d")
                    ctx.fillStyle="#eff2ea"
                    ctx.fillRect(0,0,width,height)
                    let xmin=Infinity, xmax=-Infinity, ymin=Infinity, ymax=-Infinity
                    const parts=[]
                    function collect(c) {
                        if (!c || !c.length) return
                        if (typeof c[0]==="number") c=[c]
                        if (typeof c[0][0]!=="number") { for (const child of c) collect(child); return }
                        for (const p of c) {
                            xmin=Math.min(xmin,p[0]); xmax=Math.max(xmax,p[0])
                            ymin=Math.min(ymin,p[1]); ymax=Math.max(ymax,p[1])
                        }
                        parts.push(c)
                    }
                    for (const layer of layers) {
                        if (layer.srid!==layers[0].srid) {
                            ctx.fillStyle="#343934"
                            ctx.fillText("Multiple CRSs · see feature details",8,25)
                            return
                        }
                        for (const uid in layer.features) {
                            const geom=layer.features[uid][layer.geometry]
                            if (geom) collect(geom.coordinates)
                        }
                    }
                    const scale=Math.min((width-18)/(xmax-xmin||1),(height-18)/(ymax-ymin||1))
                    ctx.strokeStyle="#176798"
                    ctx.lineWidth=2
                    for (const line of parts) {
                        ctx.beginPath()
                        for (let i=0;i<line.length;i++) {
                            const x=width/2+(line[i][0]-(xmin+xmax)/2)*scale
                            const y=height/2-(line[i][1]-(ymin+ymax)/2)*scale
                            if (line.length===1) ctx.arc(x,y,4,0,Math.PI*2)
                            else if (i===0) ctx.moveTo(x,y)
                            else ctx.lineTo(x,y)
                        }
                        ctx.stroke()
                    }
                }
            }
            ScrollView {
                width: parent.width
                height: Math.max(60,parent.height-y-10)
                clip: true
                TextArea { id: detail; readOnly: true; wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText }
            }
        }
    }
    QfWelcomeAction {
        id: welcome
        width: root.cellWidth
        iconSource: QfTheme.getThemeVectorIcon("ic_cloud_active_24dp")
        iconColor: "#137865"
        label: "oneQGIS\nprojects"
        onClicked: root.browse()
    }
    Button {
        id: toolbar
        text: root.issues || root.updated ? "oneQGIS !" : "oneQGIS"
        visible: !!root.pointsLayer
        onClicked: root.browse()
    }
    Popup {
        id: picker
        onClosed: root.reconsiderUpdate()
        parent: toolbar.Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(340, parent ? parent.width - 24 : 340)
        modal: true
        padding: 20
        background: Rectangle { radius: 12; color: QfTheme.mainBackgroundColor }
        contentItem: Column {
            spacing: 12
            Label { color: QfTheme.mainTextColor; text: "oneQGIS"; font.bold: true; font.pixelSize: 22 }
            Button { text: "Project timeline"; visible: !!root.activeProject; onClicked: { historyPanel.open(); picker.close() } }
            Label { color: QfTheme.mainTextColor; visible: root.updated; width: parent.width
                text: "Project update waiting for sync. Close forms and this picker to continue."
                wrapMode: Text.Wrap
            }
            Label { color: QfTheme.mainTextColor; text: root.status; width: parent.width; wrapMode: Text.Wrap }
            Label { color: QfTheme.mainTextColor; text: root.issues; visible: !!text; width: parent.width; wrapMode: Text.Wrap }
            Button {
                visible: root.oidc
                text: root.credential ? "Sign out" : "Open sign-in page"
                onClicked: {
                    if (root.credential) root.signOut(root.credential)
                    else Qt.openUrlExternally(root.endpoint+"/signin")
                }
            }
            TextField {
                id: secret
                width: parent.width
                placeholderText: root.oidc ? "Paste single-use sign-in code" : "Device token"
                echoMode: TextInput.Password
                visible: !root.credential
            }
            Button {
                visible: !root.credential
                text: "Sign in"
                enabled: !root.signingIn && !!secret.text.trim()
                onClicked: {
                    root.signIn(secret.text.trim())
                    secret.clear()
                }
            }
            ListView {
                id: registeredList
                visible: count > 0
                height: Math.min(152,count*50)
                width: parent.width
                clip: true
                model: root.shared.concat(root.layerChoices)
                delegate: Button {
                    width: registeredList.width
                    height: 48
                    text: modelData.version
                        ? modelData.name
                        : (modelData.database ? modelData.database+"." : "")+modelData.schema+"."+modelData.table+(root.copies[modelData.id]?" · cached":"")
                    onClicked: modelData.version ? root.openProject(modelData) : root.openLayer(modelData)
                }
            }
            Button {
                id: openButton
                visible: !root.oidc && (!!root.cached || root.projects.length > 0)
                text: root.cached ? "Open oneQGIS demo · cached" : (root.projects.length ? root.projects[0].name : "Waiting for service")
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
    Component.onDestruction: {
        const old = stream
        stream = null
        if (old) old.active = false
    }
    Component.onCompleted: {
        db = LocalStorage.openDatabaseSync("oneQGIS_demo","1.0","Revisions",1000000)
        db.transaction(tx => tx.executeSql("CREATE TABLE IF NOT EXISTS checkpoint (k TEXT PRIMARY KEY, data TEXT)"))
        db.transaction(tx => tx.executeSql("CREATE TABLE IF NOT EXISTS receipts (local_id TEXT PRIMARY KEY, ephemeral_id TEXT, rev INTEGER, held INTEGER)"))
        const prefs=read("historyOptions",{days:30,size:16,keep:false})
        historyDays.value=prefs.days
        historySize.value=prefs.size
        keepHistory.checked=prefs.keep
        cached = read("cached","")
        copies = read("copies",{})
        savedProjects = read("shared",{})
        listProjects([])
        listLayers([])
        actions = iface.findItemByObjectName("welcomeActionsContainer")
        if (actions) actions.insertItem(1,welcome)
        iface.addItemToPluginsToolbar(toolbar)
        console.log("oneQGIS ready", actions)
        attach()
    }
}
