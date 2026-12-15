const fs=require('fs'),vm=require("vm"),assert=require("assert")
const code=fs.readFileSync("qfield/History.js","utf8")
const page=fs.readFileSync("web/timeline.html","utf8").split("<script>")[1].split("</script>")[0].replace('/* HISTORY */',code)
new vm.Script(page)
const context={}
vm.runInNewContext(code,context)
const {rows,expandPage}=context
const items=Array.from({length:481},(_,i)=>({at:new Date(Date.UTC(2026,0,1,16,-i)).toISOString().replace('Z','000+00:00'),topic:"layer:a",ref:String(i),actor:"office",kind:"UPDATE"}))
const open={}
const show=()=>rows(items,[{id:"a",table:"Lots"}],open)
assert.equal(show().length,1)
open[show()[0].key]=true
assert.equal(show().length,10)
open[show()[2].key]=true
assert.match(show()[3].label,/15:45 · 15 min/)
open[show()[3].key]=true
assert.match(show()[4].label,/Lots/)
assert.equal(show()[5].event.ref,'1')
const midnight=[{at:"2026-01-02T00:00:00.000000+00:00"},{at:"2026-01-01T23:59:59.999999+00:00"}]
assert.equal(rows(midnight,[],{}).length,2)
const marker={before:items[0].at,from:items[3].at,at:items[1].at,count:3}
const expanded=expandPage([marker],marker,[items[1],items[2]])
assert.equal(expanded.length,3)
assert.equal(expanded[2].count,1)
assert.equal(expandPage(expanded,expanded[2],[items[3],items[4]])[2].ref,'3')
const project={start:items[7].at,end:items[0].at,layers:[{events:[{at:items[6].at,uid:'1',value:'{"name":"x"}'},{at:items[1].at,uid:'1',value:null}]}]}
assert.equal(context.snapshot(project,items[2].at).layers[0].features['1'].name,'x')
assert.equal(context.snapshot(project,items[0].at).layers[0].features['1'],undefined)
console.log('PASS: web script parse, day/hour/quarter grouping, UTC boundary, dense pagination and cache replay')

// Exercise the real login handler with deterministic timers and no external traffic.
async function testRenewal(){
 const elements={}, timers=new Map(), requests=[], sockets=[];
 let serial=0,revoked=false;
 const document={getElementById(id){
  return elements[id]??={replaceChildren(){},add(option){this.value=option.value}}
 }};
 const env={window:{},document,location:{origin:'https://gis.example'},
  Option:class{constructor(label,value){this.value=value}},
  WebSocket:class{
   constructor(){sockets.push(this)}
   close(){this.closed=true}
   send(data){this.message=JSON.parse(data)}
  },
  clearTimeout(key){timers.delete(key)},
  setTimeout(run,ms){timers.set(++serial,{run,ms});return serial},
  async fetch(path,opts){
   requests.push(path)
   let reply;
   if(path==='/auth/exchange')reply={token:'first',refresh:'a',refresh_in:7}
   else if(path==='/v2/projects')reply={projects:revoked?[]:[{name:'Map',id:'map'}]}
   else if(path==='/auth/refresh'){
    if(JSON.parse(opts.body).refresh==='b')return {status:401,ok:false}
    assert.equal(JSON.parse(opts.body).refresh,'a')
    reply={token:'second',refresh:'b',refresh_in:12}
   }else throw Error('Unexpected request')
   return {status:200,ok:true,json:async()=>reply}
  }}
 vm.runInNewContext(page,env)
 document.getElementById('key').value='oq1.test'
 await elements.login.onsubmit({preventDefault(){}})
 assert.deepEqual(requests,['/auth/exchange','/v2/projects'])
 sockets[0].onopen()
 assert.equal(sockets[0].message.token,'first')
 async function fire(ms){
  assert.equal(timers.size,1)
  const [key,event]=timers.entries().next().value
  assert.equal(event.ms,ms)
  timers.delete(key)
  await event.run()
 }
 await fire(7000)
 assert(sockets[0].closed)
 sockets[1].onopen()
 assert.deepEqual(sockets[1].message,{token:'second',project:'map'})
 document.getElementById('details').textContent='Private feature'
 revoked=true
 await sockets[1].onmessage({data:'{"type":"access"}'})
 assert.equal(elements.details.textContent,'')
 assert.match(elements.state.textContent,/denied/)
 await fire(12000)
 assert(sockets[1].closed)
 assert.equal(timers.size,0)
 assert.match(elements.state.textContent,/expired/)
 console.log('PASS: timeline timer, renewed WebSocket credential and expired-session cleanup')
}
testRenewal().catch(error=>{console.error(error);process.exitCode=1})
