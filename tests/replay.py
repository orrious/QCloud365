"""Linux end-to-end replay. Needs a fresh *_test database with PostGIS and DISPLAY."""
import os
import io
from zipfile import ZipFile
from pathlib import Path
import sys
import tempfile
import time
import subprocess
from contextlib import closing, contextmanager
from threading import Thread
import psycopg2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import access
from transport import Transport
from package import archive
from service import DEMO_CLIENTS, Handler, ThreadingHTTPServer, install, sync

class LoseFirstReceipt(Handler):
    """Fail after COMMIT, exactly once per client, then demand the identical receipt."""
    lost = {}
    recovered = set()
    idle_requests = None

    def client_request(self, cursor, device, actor, editable):
        self.actor = actor
        if self.path=='/test/start-idle':
            def change():
                time.sleep(6)
                LoseFirstReceipt.before_commit = len(LoseFirstReceipt.idle_requests)
                with closing(psycopg2.connect('')) as db,db,db.cursor() as c:
                    c.execute("UPDATE client_test.trails SET name='Pushed from SQL' WHERE code=17")
            LoseFirstReceipt.idle_requests = []
            Thread(target=change,daemon=True).start()
            return {}
        if LoseFirstReceipt.idle_requests is not None and (self.path.endswith('/sync') or self.path=='/v2/projects'):
            LoseFirstReceipt.idle_requests.append(self.path)
        return super().client_request(cursor, device, actor, editable)

    def send(self, status, data):
        if status == 200 and isinstance(data,dict) and 'ack' in data:
            actor = self.actor
            if actor not in self.lost:
                self.lost[actor] = data
                return super().send(503, {})
            if actor not in self.recovered:
                assert data == self.lost[actor]
                self.recovered.add(actor)
        return super().send(status, data)


@contextmanager
def service():
    endpoint = Transport.environment()
    with ThreadingHTTPServer(('127.0.0.1',8766 if endpoint.proxy else 8765),LoseFirstReceipt) as http:
        endpoint.configure(http)
        thread = Thread(target=http.serve_forever,daemon=True)
        thread.start()
        try:
            yield
        finally:
            http.shutdown()
            thread.join()


def desktop(home, status):
    process = subprocess.run([sys.executable, str(ROOT/'tests/qgis_smoke.py'),
                                    str(home/'office'),status], text=True,stdout=subprocess.PIPE,
                                   env=dict(os.environ,HOME=str(home),QT_QPA_PLATFORM='offscreen',
                                            TEST_PLUGIN=str(home/'qgis')),
                                   timeout=45)
    print(process.stdout,flush=True)
    process.check_returncode()
    return process.stdout


def field(home, actions, expected, launch=False):
    # Only a temporary test plugin gets timers. The application is unmodified.
    folder = home/'Documents/QField Documents/QField/plugins/qcloud365'
    folder.mkdir(exist_ok=True,parents=True)
    main = folder/'main.qml'
    key = 'plugins\\' + str(main).replace('/','_') + '\\'
    conf = home/'.config/OPENGIS.ch/QField.conf'
    if not conf.exists():
        conf.parent.mkdir(exist_ok=True,parents=True)
        conf.write_text('[General]\nenableInfoCollection=false\nwidth=410\nheight=720\n'
                        '[QField]\nCollectionFormShownV2=true\n[qfield]\n'
                        +key+'uuid=qcloud365\n'+key+'userEnabled=true\n'+key+'permissionGranted=true\n')
    with ZipFile(io.BytesIO(archive('QCloud365-QField.zip', Transport.environment().origin))) as z:
        source = z.read('qcloud365/main.qml').decode().rstrip()[:-1]
        (folder/'LayerSync.qml').write_bytes(z.read('qcloud365/LayerSync.qml'))
    source = source.replace('property string credential: ""', 'property string credential: "' + os.environ['FIELD_TOKEN'] + '"')
    # Wait for a state transition, never advance merely because time elapsed.
    source += """
    Timer {
        property int step: 0
        running: true
        repeat: true
        interval: 150
        onTriggered: {
            switch (step) {
    """
    for i, (condition, code) in enumerate(actions):
        source += 'case %d: { if (!(%s)) return; %s; step++; break }\n' % (i, condition, code)
    source += """
            default: stop(); console.log("REPLAY_DONE")
            }
        }
    }
    """
    main.write_text(source+'}\n')
    cmd = [os.environ['QFIELD']]
    if launch:
        cmd.append(str(home/'Documents/QField Documents/Imported Projects/QCloud365/QCloud365.qgs'))
    env = dict(os.environ, HOME=str(home),XDG_CONFIG_HOME=str(home/'.config'),
               XDG_DATA_HOME=str(home/'.local/share'), XDG_CACHE_HOME=str(home/'.cache'),
               QT_QUICK_BACKEND='software',LIBGL_ALWAYS_SOFTWARE='1',
               no_proxy='localhost,127.0.0.1', NO_PROXY='localhost,127.0.0.1')
    for key in ['http_proxy','https_proxy','HTTP_PROXY','HTTPS_PROXY']:
        env[key] = 'http://127.0.0.1:9'
    with subprocess.Popen(cmd,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True) as app:
        deadline = time.monotonic() + 35
        try:
            while time.monotonic() < deadline:
                try:
                    trace = app.communicate(timeout=0.5)[0]
                    raise RuntimeError(f"QField exited early ({app.returncode})\n{trace[-3000:]}")
                except subprocess.TimeoutExpired as e:
                    if b"REPLAY_DONE" in (e.output or b""):
                        break
        finally:
            if app.poll() is None:
                app.terminate()
                try:
                    trace = app.communicate(timeout=5)[0]
                except subprocess.TimeoutExpired:
                    app.kill()
                    trace = app.communicate()[0]
                    raise RuntimeError("QField did not stop")
        if "REPLAY_DONE" not in trace:
            raise TimeoutError("QField never reached the expected state\n" + trace[-3000:])
    print('\n'.join(s for s in trace.splitlines() if 'QCloud365' in s or 'CHECK' in s),flush=True)
    for item in expected:
        if item not in trace:
            raise AssertionError('Missing '+item+'\n'+trace[-2500:])


def check_external_client():
    """Exercise a third client without enabling it on HTTP or changing the fixture."""
    payload = dict(client='ExampleAdapter', points={
        '1': dict(rev=1, v=['Field', 'Open', 1, 1]),
        '2': dict(rev=1, v=['Alex', 'Open', 2, 1]),
    })
    with closing(psycopg2.connect('')) as db, db.cursor() as c:
        c.execute("UPDATE qcloud365.points SET status='Reviewed' WHERE uid='1'")
        result = sync(c, payload, actor='ExampleAdapter', editable=True, client_labels=(*DEMO_CLIENTS, 'ExampleAdapter'))
        assert result['points']['1']['v'] == ['Field', 'Reviewed', 1, 1]
        assert not result['conflicts']
        c.execute("SELECT actor FROM qcloud365.history WHERE uid='1' AND rev=3")
        assert c.fetchone() == ('ExampleAdapter',)
        db.rollback()
    print('PASS: External client and direct SQL share merge and history.')


def run(home):
    with ZipFile(io.BytesIO(archive('QCloud365-QGIS.zip', Transport.environment().origin))) as z:
        z.extractall(home/'qgis')
    install(ROOT/'seed')
    import layers.events
    layers.events.start()
    with closing(psycopg2.connect('')) as db, db, db.cursor() as c:
        for name in ('field', 'office'):
            os.environ[name.upper() + '_TOKEN'] = access.manage(c, dict(action='issue', actor=name, editable=True))['token']
    check_external_client()
    with service():
        subprocess.run([sys.executable, str(ROOT/'tests/admin_smoke.py')], check=True, timeout=15)
        assert 'Reviewed' in desktop(home,'Reviewed')
        field(home, [
            ('root.actions && root.actions.count >= 4', 'welcome.clicked()'),
            ('picker.visible && root.projects.length === 1', 'openButton.clicked()'),
            ('root.pointsLayer && root.status === "Synced"', '''const r=primary.snapshot()["1"]
                      console.log("CHECK office", JSON.stringify(r.v))
                      primary.apply("1", r, ["Robin",r.v[1],1.25,1.15])'''),
            ('primary.state().rev["1"] === 3 && primary.receiptCount() === 1', 'console.log("CHECK rev",primary.state().rev["1"])')
        ], ['CHECK office ["Alex","Reviewed",1,1]', 'CHECK rev 3'])
        assert "'Robin', 'Reviewed', 1.25, 1.15" in desktop(home,'-')
    field(home, [
        ('root.pointsLayer && root.status.startsWith("Offline")', '''const rows=primary.snapshot()
                  primary.apply("1",rows["1"],["Sam","Reviewed",1.25,1.15])
                  primary.apply("2",rows["2"],["Alex","Open",2.25,1])'''),
        ('primary.snapshot()["1"].v[0] === "Sam" && primary.snapshot()["2"].v[2] === 2.25', 'console.log("CHECK offline",root.status)')
    ], ['CHECK offline Offline'], True)
    with closing(psycopg2.connect('')) as db, db, db.cursor() as c:
        c.execute("UPDATE qcloud365.points SET status='Closed' WHERE uid='1'")
        c.execute("DELETE FROM qcloud365.points WHERE uid='2'")
    with service():
        with closing(psycopg2.connect('')) as db, db.cursor() as c:
            c.execute("SELECT change_id,ephemeral_id FROM qcloud365.receipt WHERE actor='field'")
            first_pair, = c.fetchall()
        field(home,[('root.pointsLayer && root.issues.length > 0','''const rows=primary.snapshot()
              root.db.readTransaction(function(tx) {
                  const r = tx.executeSql("SELECT local_id,ephemeral_id FROM receipts").rows
                  for (let i=0;i<r.length;i++) console.log("CHECK pair",r.item(i).local_id,r.item(i).ephemeral_id)
              })
              console.log("CHECK receipts",primary.receiptCount()); console.log("CHECK merged", JSON.stringify(rows["1"].v),rows["2"]===null,root.issues)''')],
              ['CHECK pair %s %s' % first_pair, 'CHECK receipts 3', 'CHECK merged ["Sam","Closed",1.25,1.15] true Point 2 · deletion'],True)
        text = desktop(home,'-')
        assert "'Sam', 'Closed', 1.25, 1.15" in text and "'2': None" in text
    with closing(psycopg2.connect('')) as db, db, db.cursor() as c:
        c.execute("SELECT uid,rev,value,actor FROM qcloud365.history ORDER BY uid,rev")
        print("CHECK history", c.fetchall(), flush=True)
        c.execute("SELECT actor FROM qcloud365.history WHERE uid='1' AND rev IN (2,3,5) ORDER BY rev")
        assert c.fetchall() == [('office',), ('field',), ('field',)]
        c.execute("SELECT uid, fields, proposal FROM qcloud365.conflicts WHERE actor='field'")
        assert c.fetchall() == [('2',['deletion'],['Alex','Open',2.25,1])]
        c.execute("SELECT uid,count(*) FROM qcloud365.history GROUP BY uid ORDER BY uid")
        assert c.fetchall() == [('1',5),('2',2)]
    desktop(home,'offline-test')
    with service():
        assert 'Second offline' in desktop(home,'-')
    with closing(psycopg2.connect('')) as db, db, db.cursor() as c:
        c.execute("SELECT value->>1 FROM qcloud365.history WHERE uid='1' AND rev>5 ORDER BY rev")
        assert c.fetchall() == [('First offline',),('Second offline',)]
    # Mount a previously unknown projected line layer for both existing actors.
    import layers
    os.environ['QC365_SCHEMAS'] = 'client_test'
    with closing(psycopg2.connect('')) as db, db, db.cursor() as c:
        c.execute("""CREATE SCHEMA client_test;
            CREATE TABLE client_test.trails(code integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, name text, path geometry(LineString,3857));
            INSERT INTO client_test.trails VALUES (17,'Creek',ST_GeomFromText('LINESTRING(1 2,3 4)',3857));""")
        layers.register(c)
        spec, = layers.catalog(c)
        c.execute("SELECT id FROM qcloud365.device WHERE actor IN ('office','field')")
        for device, in c.fetchall():
            layers.grant(c,device,[spec['id']])
    with service():
        desktop(home,'registered-write')
        field(home,[
            ('root.actions && root.actions.count >= 4','welcome.clicked()'),
            ('root.layerChoices.length===1','root.openLayer(root.layerChoices[0])'),
            ('root.layerSpec && root.status==="Synced"', '''const row=primary.snapshot()["17"]
                console.log("CHECK registered",row.v.name,JSON.stringify(row.v.path))
                primary.apply("17",row,{name:"Field",path:{type:"LineString",coordinates:[[1,2],[5,8]]}})'''),
            ('root.layerSpec && primary.state().rev["17"]===3','console.log("CHECK registered push")')
        ], ['CHECK registered Office','CHECK registered push'])
        desktop(home,'registered-read')
    with closing(psycopg2.connect('')) as db,db.cursor() as c:
        c.execute("SELECT name,ST_AsText(path) FROM client_test.trails")
        assert c.fetchall()==[('Field','LINESTRING(1 2,5 8)')]
    field(home,[
        ('root.actions && root.actions.count>=4 && root.layerChoices.length===1',
            'root.openLayer(root.layerChoices[0])'),
        ('root.layerSpec && root.status.startsWith("Offline")', '''const r=primary.snapshot()["17"]
            primary.apply("17",r,{name:"Survey",path:r.v.path})'''),
        ('root.layerSpec && primary.snapshot()["17"].v.name==="Survey" && primary.journalEnd()>primary.state().seq',
            'console.log("CHECK registered offline")')
    ],['CHECK registered offline'])
    with closing(psycopg2.connect('')) as db,db,db.cursor() as c:
        c.execute("UPDATE client_test.trails SET path=ST_GeomFromText('LINESTRING(1 2,9 9)',3857)")
    with service():
        field(home,[
            ('root.actions && root.actions.count>=4 && root.layerChoices.length===1',
                'root.openLayer(root.layerChoices[0])'),
            ('root.layerSpec && primary.state().rev["17"]===5 && primary.snapshot()["17"].v.path.coordinates[1][0]===9',
                'console.log("CHECK reconnect", primary.snapshot()["17"].v.name)')
        ],['CHECK reconnect Survey'])
    with closing(psycopg2.connect('')) as db,db.cursor() as c:
        c.execute("SELECT name,ST_AsText(path) FROM client_test.trails")
        assert c.fetchall()==[('Survey','LINESTRING(1 2,9 9)')]
    with service():
        desktop(home,'registered-insert')
        field(home,[
            ('root.actions && root.actions.count>=4 && root.layerChoices.length===1',
                'root.openLayer(root.layerChoices[0])'),
            ('root.layerSpec && primary.state().rev["1"]===1 && primary.snapshot()["1"]',
                'const r=primary.snapshot()["1"]; console.log("CHECK added",r.v.name); primary.apply("1",r,null)'),
            ('root.layerSpec && primary.state().rev["1"]===2 && !primary.snapshot()["1"]',
                'console.log("CHECK deleted")')
        ],['CHECK added Added','CHECK deleted'])
        desktop(home,'registered-deleted')
    with closing(psycopg2.connect('')) as db,db.cursor() as c:
        c.execute("SELECT operation,actor FROM qcloud365.feature_history WHERE uid='1' ORDER BY rev")
        assert c.fetchall()==[('INSERT','office'),('DELETE','field')]
    print('PASS: Catalog, dynamic working copies, office and field edits on a registered LineString.')
    assert LoseFirstReceipt.recovered == {'office','field'}
    print('PASS: Both clients retried the original local UUID and recovered identical QC365 IDs.')
    print('PASS: Both clients, offline restart, direct SQL, merge and move/delete conflict.')
    os.environ['QC365_PROJECT_SCHEMAS'] = 'client_projects'
    os.environ['QC365_PROJECT_EDITORS'] = 'office'
    os.environ['QC365_PROJECT_HOSTS'] = os.environ['PGHOST']
    with closing(psycopg2.connect('')) as db,db,db.cursor() as c:
        c.execute("""CREATE SCHEMA client_projects;
            CREATE TABLE client_test.stops(id integer PRIMARY KEY, name text,
                trail integer REFERENCES client_test.trails(code), geom geometry(Point,3857));
            INSERT INTO client_test.stops VALUES (5,'Start',17,ST_SetSRID(ST_Point(1,2),3857));""")
        layers.register(c)
        stop, = [s for s in layers.catalog(c) if s['table']=='stops']
        c.execute("SELECT id FROM qcloud365.device WHERE actor IN ('office','field')")
        for device, in c.fetchall():
            layers.grant(c,device,[stop['id']])
    with service():
        for action in ('publish','verify'):
            if action=='verify':
                layers.events.scan()
            subprocess.run([sys.executable,ROOT/'tests/project_qgis.py',action],check=True,timeout=35,
                env=dict(os.environ,TEST_PLUGIN=str(home/'qgis'),HOME=str(home),QT_QPA_PLATFORM='offscreen'))
        field(home,[
            ('root.actions && root.actions.count>=4','welcome.clicked()'),
            ('root.shared.length===1','root.openProject(root.shared[0])'),
            ('root.workers.length===1 && root.status==="Synced"', 'historyPanel.open()'),
            ('historyPanel.entries.length>0','stamp.text=historyPanel.entries[0].at; historyPanel.preview()'),
            ('detail.text.startsWith("Read only")', '''
                historyPanel.close()
                for (const worker of [primary,root.workers[0]]) {
                    const key = worker.layerSpec.table==="trails" ? "17":"5"
                    const row = worker.snapshot()[key]
                    console.log("CHECK project",row.v.name)
                    worker.apply(key,row,Object.assign({},row.v,{name:"Field "+worker.layerSpec.table}))
                }'''),
            ('root.workers.length===1 && [primary,root.workers[0]].every(w=>!w.nextEvents(w.state()).length)',
                'console.log("CHECK two queues")')
        ],['CHECK project Office trails','CHECK project Office stops','CHECK two queues'])
    with closing(psycopg2.connect('')) as db,db.cursor() as c:
        c.execute('SELECT trails.name,stops.name FROM client_test.trails JOIN client_test.stops ON code=trail')
        assert c.fetchall()==[('Field trails','Field stops')]
    field(home,[
        ('root.actions && root.shared.length===1','root.openProject(root.shared[0])'),
        ('root.workers.length===1 && root.status.startsWith("Offline")','''
            for (const w of [primary,root.workers[0]]) {
                const key = w.layerSpec.table==="trails" ? "17" : "5"
                const row = w.snapshot()[key]
                console.log("CHECK cached",row.v.name,w.state().rev[key])
                if (key==="5") w.apply(key,row,Object.assign({},row.v,{name:"Replayed field"}))
            }''')
    ],['CHECK cached Field trails','CHECK cached Field stops'])
    with service():
        subprocess.run([sys.executable,ROOT/'tests/project_qgis.py','upgrade'],check=True,timeout=35,
            env=dict(os.environ,TEST_PLUGIN=str(home/'qgis'),HOME=str(home),QT_QPA_PLATFORM='offscreen'))
        field(home,[
            ('root.actions && root.shared.length===1','root.openProject(root.shared[0])'),
            ('root.workers.length===1 && Object.keys(root.savedProjects).length===2 && root.shared.length===1 && root.shared[0].version===root.activeProject.version && root.status==="Synced"', '''
                for (const w of [primary,root.workers[0]]) {
                    const key = w.layerSpec.table==="trails" ? "17" : "5"
                    console.log("CHECK updated",w.snapshot()[key].v.name)
                }''')
        ],['CHECK updated Replayed office','CHECK updated Replayed field'])
    with closing(psycopg2.connect('')) as db,db.cursor() as c:
        c.execute('SELECT trails.name,stops.name FROM client_test.trails JOIN client_test.stops ON code=trail')
        assert c.fetchall()==[('Replayed office','Replayed field')]
    print('PASS: QField replayed offline edits and switched to the new revision automatically.')
    # Verify an idle stock client sees a direct SQL write without any refresh loop.
    with service():
        field(home,[
            ('root.actions && root.shared.length===1','root.openProject(root.shared[0])'),
            ('root.workers.length===1 && primary.synced && root.workers[0].synced',
             'root.request("/test/start-idle",{},function(){})'),
            ('root.status==="Synced" && (primary.layerSpec.table==="trails" ? primary : root.workers[0]).snapshot()["17"].v.name==="Pushed from SQL"',
             'console.log("CHECK received server push")')
        ],['CHECK received server push'])
    assert LoseFirstReceipt.before_commit==0, LoseFirstReceipt.idle_requests
    assert set(LoseFirstReceipt.idle_requests)=={'/v2/layers/'+spec['id']+'/sync'},LoseFirstReceipt.idle_requests
    print('PASS: no periodic sync during idle window, only the affected layer synced after SQL commit')
    print('PASS: PostgreSQL project, styles, form widgets, relation, settings and both queues.')


if __name__=='__main__':
    if not os.environ.get('PGDATABASE','').endswith('_test') or not os.environ.get('QFIELD'):
        sys.exit('Set PGDATABASE to a new disposable *_test database and QFIELD to the executable path.')
    with tempfile.TemporaryDirectory() as d:
        run(Path(d))
