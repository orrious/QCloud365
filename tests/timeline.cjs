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
