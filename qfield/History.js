// Server timestamps are canonical UTC strings, including six fractional digits.
function rows(events, layers, expanded) {
    const days=new Map(), result=[]
    for (const event of events) {
        const date=event.at.slice(0,10)
        if (!days.has(date)) days.set(date,[])
        days.get(date).push(event)
    }
    function total(items) { return items.reduce((n,e)=>n+(e.count||1),0) }
    function branch(items,key,title,pad) {
        const open=!!expanded[key], count=total(items)
        result.push({key:key,at:items[0].at,from:items[items.length-1].at,
            label:pad+(open?"▾ ":"▸ ")+title+" · "+count+(count===1?" change":" changes")})
        return open
    }
    function contents(items,level,parent,pad) {
        // Skip an hour or quarter if it would repeat its parent.
        if (total(items)>20 && level<2) {
            const buckets=new Map()
            for (const e of items) {
                const slot=level===0?"00":String(100+15*Math.floor(Number(e.at.slice(14,16))/15)).slice(1)
                const k=e.at.slice(0,14)+slot
                if (!buckets.has(k)) buckets.set(k,[])
                buckets.get(k).push(e)
            }
            if (buckets.size===1) return contents(items,level+1,parent,pad)
            buckets.forEach(function(list,stamp) {
                const key=parent+"/"+level+"/"+stamp
                if (branch(list,key,stamp.replace("T"," ")+(level===0?" · 1 h":" · 15 min"),pad))
                    contents(list,level+1,key,pad+"   ")
            })
            return
        }
        const byLayer=new Map()
        for (const marker of items) {
            if (marker.before) result.push({at:marker.at,load:marker,
                label:pad+"Load "+marker.count+" changes · "+marker.from.slice(11,19)+" UTC"})
        }
        for (const e of items) {
            if (e.before) continue
            if (!byLayer.has(e.topic)) byLayer.set(e.topic,[])
            byLayer.get(e.topic).push(e)
        }
        byLayer.forEach(function(list,topic) {
            const spec=layers.find(x=>"layer:"+x.id===topic)
            const name=spec ? spec.table : topic.indexOf("review:")===0?"Review":"Project"
            if (total(items)>20) {
                if (!branch(list,parent+"/"+topic,name,pad)) return
            } else result.push({label:pad+name+" · "+list.length,at:list[0].at,heading:true})
            for (const e of list) {
                const ref=e.ref ? " #"+e.ref : ""
                result.push({label:pad+"   "+e.kind+ref+" · "+e.actor+" · "+e.at.slice(11,19),event:e,at:e.at})
            }
        })
    }
    days.forEach(function(day,date) {
        if (branch(day,date,date,"")) contents(day,0,date,"   ")
    })
    return result
}

// The existing cursor never separates changes sharing a commit boundary.
function expandPage(events, marker, page) {
    const at=events.indexOf(marker)
    if (at<0) return events
    const part=page.filter(e=>e.at>=marker.from && e.at<marker.before)
    if (!part.length) return events
    const last=part[part.length-1].at
    if (part.length<marker.count)
        part.push({before:last,at:marker.from,from:marker.from,count:marker.count-part.length})
    return events.slice(0,at).concat(part,events.slice(at+1))
}

// Extract timeline events from the same response as the feature cache.
// Baseline rows before the coverage start are never new edits.
function history(data) {
    const events=[]
    for (const d of data.designs)
        if (d.at>=data.start) events.push({at:d.at,topic:"project",kind:"project",actor:d.actor})
    for (const s of data.layers)
        for (const e of s.events)
            if (e.at>=data.start) events.push({at:e.at,topic:"layer:"+s.id,kind:e.kind,actor:e.actor,ref:e.uid})
    if (!events.length) events.push({at:data.start,topic:"project",kind:"baseline",actor:""})
    return events.sort((a,b)=>a.at===b.at?0:a.at>b.at?-1:1)
}

function snapshot(data, at) {
    if (!data || !at || at<data.start || at>data.end) return null
    const layers=[]
    for (const layer of data.layers) {
        const features=Object.create(null)
        for (const event of layer.events) {
            if (event.at>at) break
            if (event.value===null) delete features[event.uid]
            else features[event.uid]=JSON.parse(event.value)
        }
        layers.push({table:layer.table,geometry:layer.geometry,srid:layer.srid,features:features})
    }
    return {at:at,layers:layers}
}
