"""Exercise the wizard controls in a local Qt WebEngine window without credentials."""
from pathlib import Path
from PyQt5.QtCore import Qt, QEventLoop, QTimer, QPoint
from PyQt5.QtWidgets import QApplication
from PyQt5.QtWebEngineWidgets import QWebEngineView
from PyQt5.QtTest import QTest

app=QApplication([])
view=QWebEngineView()
view.resize(820,720)
view.show()
view.activateWindow()

def js(source):
    result=[]
    loop=QEventLoop()
    def done(value):
        result.append(value)
        loop.quit()
    view.page().runJavaScript(source,done)
    QTimer.singleShot(3000,loop.quit)
    loop.exec_()
    return result[0]

def load(page):
    loop=QEventLoop()
    view.loadFinished.connect(loop.quit)
    html=Path('web',page).read_text().replace('/* THEME */',Path('web/theme.css').read_text())
    if page=='index.html':
        # Keep this offline browser fixture independent of server events.
        html=html.replace('<script>',"<script>window.EventSource=class {};window.fetch=async()=>{throw Error('offline')};")
    view.setHtml(html)
    QTimer.singleShot(3000,loop.quit)
    loop.exec_()
    view.loadFinished.disconnect(loop.quit)
    QTest.qWait(120)

load('setup.html')
xy=js("""(() => {
 const e=document.getElementById('reveal'),p=document.getElementById('password');
 p.value='test-only-12345';
 window.submits=0;
 document.querySelector('form').addEventListener('submit',event=>{event.preventDefault();window.submits++},true);
 const r=e.getBoundingClientRect(),f=p.getBoundingClientRect();
 if(r.right>f.right+1 || r.left<f.left+f.width/2)return null;
 return [Math.round(r.x+r.width/2),Math.round(r.y+r.height/2)];
})()""")
assert xy

def check(visible):
    check_result=js("""(() => {
      const e=document.getElementById('reveal'),p=document.getElementById('password');
      return [p.type,p.value==='test-only-12345',p.validity.valid,e.getAttribute('aria-label'),
              getComputedStyle(e.querySelector('.slash')).display!=='none',window.submits];
    })()""")
    assert check_result==['text' if visible else 'password',True,True,'Hide password' if visible else 'Show password',visible,0],check_result

check(False)
QTest.mouseClick(view.focusProxy(),Qt.LeftButton,Qt.NoModifier,QPoint(*xy))
QTest.qWait(100)
check(True)
js("document.getElementById('reveal').focus()")
QTest.keyClick(view.focusProxy(),Qt.Key_Space)
QTest.qWait(100)
check(False)
QTest.keyClick(view.focusProxy(),Qt.Key_Return)
QTest.qWait(100)
check(True)
js("document.getElementById('reveal').dispatchEvent(new PointerEvent('click',{pointerType:'touch',bubbles:true}))")
check(False)
js("document.getElementById('reveal').click();window.dispatchEvent(new Event('pagehide'))")
check(False)
load('database.html')
assert js("""(() => {
 let submissions=0;
 window.fetch=()=>{submissions++;throw Error('No network expected')};
 $('certificate').value='restart';fields();
 for(let n=1;n<=7;n++){
  showStage({step:n,phase:'preview',summary:'summary',commands:'reviewed',sheet:'sheet',blocked:n===5?'No supervisor':'',manager:false});
  if(!submit.disabled || !$('preview').hidden)return false;
  $('manual').click();
  if($('preview').hidden!==(n===4) || $('operations').textContent!=='reviewed')return false;
  $('confirmed').click();
  if(submit.disabled!==(n===4))return false;
  if(n===5){if(!$('automatic').disabled || $('watch').hidden)return false;continue}
  $('automatic').click();
  if(!submit.disabled || $('confirmed').checked || choice!=='automatic')return false;
  $('manual').click();
  if(choice!=='manual' || !$('rescue').hidden)return false;
 }
 return submissions===0;
})()""")
print('PASS: mouse, keyboard and simulated touch password controls, stage previews, consent and supervisor gating')

load('index.html')
assert js("""(() => {
 for(const oidc of [false,true]){
  data={oidc};
  for(const enabled of [undefined,false,true]){
   editUser(enabled===undefined?undefined:{subject:'example',label:'Example',role:'gis_reader',enabled});
   const box=fields.querySelector('input[type="checkbox"]');
   if(!box || box.closest('label').textContent!=='Account enabled' || box.checked!==(enabled??true))return false;
   editor.close();
  }
 }
 return true;
})()""")
print('PASS: new local and OpenID accounts default to enabled and editing preserves disabled accounts')
assert js("""(() => {
 data={catalog:{schemas:['projects'],projects:[]},layers:[],databases:{current:'oneqgis',names:['oneqgis','Fellsmere','Appenine']}};
 for(const id of ['firstProject','newProject']){
  el(id).click();
  if(!projectStart.open || editor.open)return false;
  el('startCancel').click();
  if(projectStart.open)return false;
  el(id).click();
  el('startBlank').click();
  if(projectStart.open || !editor.open || !el('projectLayers'))return false;
  editor.close();
 }
 el('firstProject').click();
 el('startImport').click();
 const file=fields.querySelector('[type=file]');
 if(!editor.open || !file || file.disabled || file.accept!=='.qgz,.qgs')return false;
 editor.close();
 window.api=async(path,body)=>{
  if(path==='projects/sources')return body.schema?
    {projects:body.schema==='public'?[{schema:'public',name:'Routes',revision:'1'}]:[]}:
    {schemas:['projects','public']};
  if(path==='layers'&&body.action==='schemas')return {schemas:[{name:'public'}]};
  if(path==='layers'&&body.action==='browse')return {tables:body.database==='oneqgis'?[]:[
   {table:'roads',oid:'21',reason:''},{table:'locked',oid:'22',reason:'Missing TRIGGER permission'}]};
  window.submitted=body;
  throw Error('Stop before save');
 };
 el('newProject').click();
 el('startImport').click();
 const select=fields.querySelector('select');
 select.value='database';select.dispatchEvent(new Event('change'));
 return fields.querySelector('[type=file]').disabled;
})()""")
assert js("""(() => {
 const [,database,from,project,destination]=fields.querySelectorAll('select');
 if(!project.disabled || destination.value!=='projects')return false;
 database.value='Fellsmere';database.dispatchEvent(new Event('change'));
 return true;
})()""")
assert js("""(() => {
 const [,,from]=fields.querySelectorAll('select');
 from.value='public';from.dispatchEvent(new Event('change'));
 return from.value==='public';
})()""")
assert js("""(() => {
 if(fields.querySelector('input[type=text]').value!=='Routes copy')return false;
 el('confirm').click();
 return submitted.source.database==='Fellsmere' && submitted.source.schema==='public' && submitted.source.name==='Routes' && submitted.schema==='projects';
})()""")
print('PASS: project launchers, file and independent PostGIS source and destination schemas')
js("""editor.close();data.layerSources={schemas:[{name:'public',automatic:false}],unavailable:[]};
el('addLayers').click()""")
assert js("""(() => {
 if(!fields.textContent.includes('oneqgis.public'))return false;
 const database=fields.querySelector('select');
 database.value='Appenine';database.dispatchEvent(new Event('change'));
 return true;
})()""")
assert js("""(() => {
 const [roads,locked,automatic]=fields.querySelectorAll('input');
 if(roads.disabled||!locked.disabled||automatic.checked)return false;
 roads.click();el('confirm').click();
 return submitted.action==='add'&&submitted.database==='Appenine'&&!submitted.automatic&&submitted.schema==='public'&&
        submitted.tables.length===1&&submitted.tables[0].table==='roads';
})()""")
print('PASS: layer browser keeps automatic registration opt-in and disables ineligible tables')
