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
    Timer { id: watchdog; interval: 25000; onTriggered: root.subscribe() }
    Timer { id: switchWhenReady; interval: 100; onTriggered: root.tryUpdate() }
    onCredentialChanged: Qt.callLater(subscribe)
    onPointsLayerChanged: Qt.callLater(subscribe)
    onUpdateTargetChanged: if (updateTarget) switchWhenReady.restart()
    function subscribe() {
        watchdog.stop()
        reconnect.stop()
        const old = stream
        stream = null
        if (old) old.abort()
        if (!credential || !pointsLayer) return
        const xhr = new XMLHttpRequest()
        stream = xhr
        let offset = 0
        xhr.onreadystatechange = function() {
            if (root.stream!==xhr) return
            if (xhr.readyState===XMLHttpRequest.LOADING && xhr.status===200) {
                watchdog.restart()
                const text = xhr.responseText
                let end
                while ((end=text.indexOf("\n\n",offset))>=0) {
                    const frame = text.slice(offset,end)
                    offset = end+2
                    if (frame.startsWith("data: ")) root.notified(JSON.parse(frame.slice(6)))
                }
                // Qt keeps the complete response in memory. Bound it per connection.
                if (offset>262144) Qt.callLater(root.subscribe)
            } else if (xhr.readyState===XMLHttpRequest.DONE) {
                watchdog.stop()
                root.stream = null
                if (xhr.status===401 || xhr.status===403) {
                    root.credential = ""
                    root.report("Access denied · sign in again")
                } else {
                    root.report("Offline · reconnecting")
                    reconnect.restart()
                }
            }
        }
        xhr.open("GET",endpoint+"/v2/events")
        xhr.setRequestHeader("Authorization","Bearer "+credential)
        xhr.send()
        watchdog.restart()
    }
    function notified(event) {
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
        return activeProject && !pendingProject && !pendingLayer && !importingDemo && !picker.visible &&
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
        if (attachProject()) return
        if (attachLayer()) return
        pointsLayer = (importingDemo || (cached && cached === qgisProject.fileName))
            ? qgisProject.mapLayer("qcloud365_demo_points") || null : null
        importingDemo = false
        path = pointsLayer ? qgisProject.fileName : ""
        if (pointsLayer) {
            cached = path
            write("cached", path)
            status = "Connecting"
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
        checkProjects()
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
        text: root.issues || root.updated ? "365 !" : "365"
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
            Label { color: QfTheme.mainTextColor; text: "QCloud365"; font.bold: true; font.pixelSize: 22 }
            Label { color: QfTheme.mainTextColor; visible: root.updated; width: parent.width
                text: "Project update waiting for sync. Close forms and this picker to continue."
                wrapMode: Text.Wrap
            }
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
                model: root.shared.concat(root.layerChoices)
                delegate: Button {
                    width: registeredList.width
                    height: 48
                    text: modelData.version
                        ? modelData.name
                        : modelData.schema+"."+modelData.table+(root.copies[modelData.id]?" · cached":"")
                    onClicked: modelData.version ? root.openProject(modelData) : root.openLayer(modelData)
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
    Component.onDestruction: {
        const old = stream
        stream = null
        if (old) old.abort()
    }
    Component.onCompleted: {
        db = LocalStorage.openDatabaseSync("QCloud365_demo","1.0","Revisions",1000000)
        db.transaction(tx => tx.executeSql("CREATE TABLE IF NOT EXISTS checkpoint (k TEXT PRIMARY KEY, data TEXT)"))
        db.transaction(tx => tx.executeSql("CREATE TABLE IF NOT EXISTS receipts (local_id TEXT PRIMARY KEY, ephemeral_id TEXT, rev INTEGER, held INTEGER)"))
        cached = read("cached","")
        copies = read("copies",{})
        savedProjects = read("shared",{})
        listProjects([])
        listLayers([])
        actions = iface.findItemByObjectName("welcomeActionsContainer")
        if (actions) actions.insertItem(1,welcome)
        iface.addItemToPluginsToolbar(toolbar)
        console.log("QCloud365 ready", actions)
        attach()
    }
}
