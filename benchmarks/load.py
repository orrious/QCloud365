"""Load only a fresh, isolated Compose benchmark database."""
import argparse, base64, collections, concurrent.futures, http.client, json, math, os
import secrets, socket, ssl, sys, threading, time, uuid
import psycopg2
from wsproto import WSConnection, ConnectionType
from wsproto.events import Request, AcceptConnection, TextMessage, Ping

args = argparse.ArgumentParser()
args.add_argument('--seconds',type=int,default=120)
args.add_argument('--users',type=int,default=100)
args.add_argument('--rate',type=int,default=10)
args.add_argument('--burst',type=int,default=50)
args.add_argument('--bursts',type=int,default=3)
args.add_argument('--features',type=int,default=5000)
a=args.parse_args()
N=a.users
assert N<=a.features<=5000
assert 0<=a.burst<=N<=100 and 1<=a.rate<=20 and 1<=a.seconds<=600
assert os.environ['PUBLIC_URL']=='https://proxy' and os.environ['ONEQGIS_SCHEMAS']=='bench'
clock=time.monotonic
context=ssl.create_default_context(cafile='/tmp/ca.crt')
context.verify_flags|=ssl.VERIFY_X509_PARTIAL_CHAIN
local=threading.local()
failures=collections.Counter()
stop=threading.Event()
password=secrets.token_urlsafe(32)
admin='Basic '+base64.b64encode(('admin:'+password).encode()).decode()

def request(path,data=None,auth=admin,cookie=None):
    if not hasattr(local,'http'):
        local.http=http.client.HTTPSConnection('proxy',443,context=context,timeout=12)
    h=local.http
    try:
        h.request('POST' if data is not None else 'GET',path,
                  json.dumps(data) if data is not None else None,
                  {'Authorization':auth,'Content-Type':'application/json','Origin':'https://proxy','X-oneQGIS':'admin',
                   **({'Cookie':cookie} if cookie else {})})
        res=h.getresponse()
        raw=res.read()
        if res.status!=200:
            raise RuntimeError(str(res.status))
        if path=='/admin/setup/login':
            return res.getheader('Set-Cookie').split(';')[0]
        return json.loads(raw)
    except Exception:
        h.close()
        raise

def dist(values):
    x=sorted(values)
    return dict(n=len(x),**{label:round(1000*x[math.ceil(q*len(x))-1],2)
        for label,q in [('p50',.5),('p95',.95),('p99',.99),('max',1)] if x})

def log(**data):
    print(json.dumps(data),flush=True)

setup = [entry['setup_password'] for entry in map(json.loads,sys.stdin)
         if entry['event']=='admin.setup_required']
if not setup:
    raise RuntimeError('Start with a fresh benchmark stack')
session=request('/admin/setup/login',dict(initial=setup[-1]),auth='')
request('/admin/setup',dict(password=password),auth='',cookie=session)
db=psycopg2.connect('')
db.autocommit=True
c=db.cursor()
c.execute('CREATE SCHEMA IF NOT EXISTS bench')
# A fresh layer per run. No deletion or edits to existing layers.
name='test_'+uuid.uuid4().hex[:10]
c.execute(f'CREATE TABLE bench.{name} (id integer PRIMARY KEY, seq int NOT NULL, geom geometry(Point,3857))')
c.execute(f'INSERT INTO bench.{name} SELECT i,0,ST_SetSRID(ST_Point(i,0),3857) FROM generate_series(1,%s) i',(a.features,))
layer=next(s['id'] for s in request('/admin/layers',{'action':'scan'})['layers'] if s['table']==name)
route='/v2/layers/'+layer+'/sync'
tokens=[request('/admin/devices',dict(action='issue',actor=name+'-'+str(i),editable=True,layers=[layer]))['token'] for i in range(N)]
writes={}
pulls=[]
acks={}

notifications=[]
clients=[]

class Client:
    def __init__(self,i):
        self.i=i
        self.token=tokens[i]
        self.hint=threading.Event()
        self.ready=threading.Event()
        self.known={}
        self.values={}
        self.delivery={}
        self.ws=WSConnection(ConnectionType.CLIENT)
        self.sock=context.wrap_socket(socket.create_connection(('proxy',443),timeout=25),server_hostname='proxy')
        self.send(Request(host='proxy',target='/v2/events'))
        threading.Thread(target=self.receive,daemon=True).start()
        threading.Thread(target=self.pull,daemon=True).start()

    def send(self,event):
        self.sock.sendall(self.ws.send(event))

    def receive(self):
        try:
            while not stop.is_set():
                raw=self.sock.recv(4096)
                if not raw: raise EOFError
                self.ws.receive_data(raw)
                for e in self.ws.events():
                    if isinstance(e,AcceptConnection):
                        self.send(TextMessage(data=json.dumps(dict(token=self.token,layer=layer))))
                    elif isinstance(e,Ping):
                        self.send(e.response())
                    elif isinstance(e,TextMessage):
                        msg=json.loads(e.data)
                        if msg.get('type')=='layer' and msg.get('layer')==layer:
                            notifications.append(clock())
                        elif msg.get('type')!='ready':
                            raise ValueError()
                        self.hint.set()
                    else: raise EOFError
        except Exception as e:
            if not stop.is_set():
                failures['socket '+type(e).__name__]+=1

    def pull(self):
        while not stop.is_set():
            self.hint.wait()

            self.hint.clear()
            start=clock()
            try:
                reply=request(route,dict(client='load',known=self.known,conflict=0),'Bearer '+self.token)
                t=clock()
                if self.ready.is_set(): pulls.append(t-start)
                for key,row in reply['features'].items():
                    self.known[key]=row['rev']
                    seq=row['v']['seq']
                    self.values[key]=(seq,row['v']['geom']['coordinates'])
                    if seq:
                        self.delivery.setdefault(seq,t)
                assert not reply['conflicts']
                if len(self.known)==a.features:self.ready.set()
            except Exception as e:
                failures['pull '+str(e)[:60]]+=1
                time.sleep(.5)
                self.hint.set()

for i in range(N):
    clients.append(Client(i))
    if i%5==4:time.sleep(.18)
for client in clients:
    assert client.ready.wait(30),failures
def online():
    if hasattr(local,"http"):local.http.close()
    return sum(layer in s['layers'] for s in request('/admin/settings')['connected'])
assert online()==N
log(ready=N,config=vars(a),layer=layer)
log(warmup_errors=failures.copy())
failures.clear()
gates=[threading.Lock() for _ in clients]
rev=[1]*N
attempts=[]
sent={}
def push(seq,i,kind,planned):
    with gates[i]:
        edit=dict(id=str(uuid.uuid4()),uid=str(1+i*(a.features//N)),kind='update',rev=rev[i],changes=dict(seq=seq,
                   geom=dict(type='Point',coordinates=[1+i*(a.features//N),seq])))
        t=clock()
        sent[seq]=t
        writes[seq]=(kind,planned,i)
        for delay in (0,.2,.5,1,2):
            time.sleep(delay)
            attempts.append(clock())
            try:
                response=request(route,dict(client='load',edits=[edit]),'Bearer '+tokens[i])
                if response['held']:
                    failures['held']+=1
                    return
                rev[i]=response['revisions'][edit['uid']]
                acks[seq]=(clock(),response['ack'][edit['id']])
                return
            except Exception as e:
                failures['write '+str(e)[:60]]+=1
        failures['exhausted']+=1

schedule=[(k/a.rate,k%N,'steady') for k in range(a.rate*a.seconds)]
for b in range(a.bursts):
    offset=a.seconds*(b+1)/(a.bursts+1)+.05
    schedule.extend((offset,(int(offset*a.rate)+N//2-a.burst//2+j)%N,'burst'+str(b+1)) for j in range(a.burst))
schedule.sort()
def until(t):
    time.sleep(max(0,t-clock()))
pool=concurrent.futures.ThreadPoolExecutor(max_workers=N)
futures=[]
start=clock()+.2
for seq,(offset,i,kind) in enumerate(schedule,1):
    until(start+offset)
    futures.append(pool.submit(push,seq,i,kind,start+offset))
until(start+a.seconds)
end=start+a.seconds
log(phase='window',acknowledged=sum(t<=end for t,_ in list(acks.values())),offered=len(schedule),
    pulls=len(pulls),notifications=len(notifications),errors=failures.copy())
for future in futures:future.result()
pool.shutdown()
c.execute(f'SELECT id::text,seq,ST_X(geom),ST_Y(geom) FROM bench.{name}')
expected={k:(seq,[x,y]) for k,seq,x,y in c.fetchall()}
def converged():return sum(p.values==expected for p in clients)
deadline=clock()+30
while converged()<N and clock()<deadline:time.sleep(.05)
last=max(t for t,_ in list(acks.values())) if acks else end
c.execute("""SELECT (value->>'seq')::int,ephemeral_id::text FROM oneqgis.feature_history
             WHERE layer=%s AND operation='UPDATE'""",(layer,))
commits=c.fetchall()
actual=dict(commits)
correct=sum(actual.get(k)==v[1] for k,v in acks.items())
log(phase='audit',rows=len(commits),distinct=len(actual),receipts=correct,attempts=len(attempts),
    connected=online(),converged=converged(),errors=failures.copy(),pull_ms=dist(pulls),
    last_ack_after_window_s=round(last-end,3),notifications=len(notifications))
for kind in sorted(set(x[2] for x in schedule)):
    ids=[seq for seq in acks if writes[seq][0]==kind]
    seen=[(seq,[p.delivery[seq] for p in clients if seq in p.delivery]) for seq in ids]
    log(phase=kind,dispatch_delay_ms=dist(sent[k]-writes[k][1] for k in ids),
        ack_ms=dist(acks[k][0]-sent[k] for k in ids),
        observed_ms=dist(t-sent[k] for k,v in seen for t in v),
        all_clients_ms=dist(max(v)-sent[k] for k,v in seen if len(v)==N),
        observed_pairs=sum(len(v) for k,v in seen),expected_pairs=N*len(ids),
        last_observed_s=round(max((max(v)-writes[k][1] for k,v in seen if v),default=0),3))
stop.set()
assert len(commits)==len(actual)==correct==len(schedule) and converged()==N and online()==N
