"""Exercise database setup or an OpenID map deep link in a new browser profile."""
import json
import os
import sys
from pathlib import Path
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtNetwork import QSslCertificate
from PyQt5.QtWebEngineWidgets import QWebEnginePage
from PyQt5.QtWidgets import QApplication

url = sys.argv[1]
setup = url == 'https://127.0.0.1:8765/'
assert setup or url.startswith('https://127.0.0.1:8765/maps/')
cert = QSslCertificate(Path(os.environ['TLS_CERT']).read_bytes())


class Page(QWebEnginePage):
    def certificateError(self, error):
        return (error.url().host() == '127.0.0.1' and error.certificateChain() and
                error.certificateChain()[0] == cert)

    def javaScriptConsoleMessage(self, level, text, line, source):
        if level == self.ErrorMessageLevel:
            print('Browser script error at line', line, flush=True)


app = QApplication([])
page = Page()

visits = 0


def verify(result):
    global visits
    if not result:
        return
    assert page.url().path() == QUrl(url).path()
    assert page.url().query() == QUrl(url).query()
    visits += 1
    if visits == 2:
        app.exit(0)
    else:
        page.load(QUrl(url))


def inspect():
    if setup:
        page.runJavaScript("""(() => {
            const button=document.querySelector('button[type=submit]');
            if (document.getElementById('resume')?.hidden===false && !button.dataset.resume){
                button.dataset.resume='pending';
                document.getElementById('adminPassword').value=%s;
                document.querySelector('#signIn button').click();
                return false;
            }
            if (button?.dataset.resume==='pending' && document.getElementById('resume').hidden){
                if(button.disabled || button.textContent!=='Check database' ||
                   document.getElementById('adminPassword').value ||
                   document.getElementById('database').value!=='oneqgis_wizard')
                    throw new Error('Setup did not resume safely');
                button.dataset.resume='done';
                button.click();
                return false;
            }
            if (button && !button.disabled && button.textContent==='Create database and initialize') {
                const steps=document.getElementById('steps').textContent;
                if (!steps.includes('Create database oneqgis_wizard') ||
                    !steps.includes('Create passwordless certificate login wizard_app') ||
                    !steps.includes('Install schema and permission notifications'))
                    throw new Error('Incomplete database preparation');
                if (!button.dataset.reviewed) {
                    button.dataset.reviewed='1';
                    document.getElementById('database').dispatchEvent(new Event('input',{bubbles:true}));
                    if (!document.getElementById('review').hidden || button.textContent!=='Check database')
                        throw new Error('Stale database review');
                }
                button.click();
                return false;
            }
            if (document.getElementById('success')?.hidden !== false) return false;
            return button.dataset.resume==='done' && document.getElementById('next')?.textContent.includes('password you just set');
        })()""" % json.dumps(password), lambda done: app.exit(0) if done else None)
        return
    page.runJavaScript("""document.getElementById('map')?.naturalWidth===1280 &&
        document.getElementById('status')?.textContent.startsWith('Historical snapshot')""", verify)


if setup:
    config = json.load(sys.stdin)
    initial = config.pop('initial')
    password = config.pop('newAdmin')
    forms = iter([dict(initial=initial), dict(password=password, again=password), config])

    def submit(ok):
        if ok:
            fields = next(forms)
            page.runJavaScript("""
            if(document.getElementById('host')){
                // Drop the session cookie for the first check, then use real sign-in.
                const fetchOnce=window.fetch;
                window.fetch=(url,options)=>{
                    window.fetch=fetchOnce;
                    return window.fetch(url,{...options,credentials:'omit'});
                };
                const select=(id,value)=>{
                    const field=document.getElementById(id);
                    field.value=value;
                    field.dispatchEvent(new Event('input',{bubbles:true}));
                };
                const secret=document.getElementById('runtimePassword');
                if(document.getElementById('certificate').value!=='managed' || !secret.disabled)
                    throw new Error('Expected generated mTLS by default');
                select('method','password');
                if(!secret.required || secret.disabled)throw new Error('Missing runtime password');
                secret.value='dummy';
                select('account','create');
                if(secret.value || !secret.disabled)throw new Error('Unexpected password retained');
                select('method','mtls');
                select('certificate','mounted');
                const setupFields=['setupUser','setupPassword','user'].map(id=>document.getElementById(id));
                if([...document.querySelectorAll('input[type=checkbox]')].some(c=>!c.closest('[hidden]')) ||
                   !setupFields.every(field=>field.required && !field.closest('[hidden]')) ||
                   document.getElementById('maintenance').value!=='postgres' ||
                   document.getElementById('maintenance').closest('details,[hidden]') ||
                   !document.body.innerText.includes('PGSSLROOTCERT') ||
                   document.querySelector('button[type=submit]').textContent!=='Check database')
                    throw new Error('Incorrect database preparation defaults');
            }
            for(const [name,value] of Object.entries(%s)){
                document.getElementById(name).value=value;
            }
            if(document.getElementById('password')){
                const field=document.getElementById('password'),eye=document.getElementById('reveal');
                const original=field.value,valid=field.validity.valid;
                if(!eye || eye.type!=='button' || field.type!=='password' || eye.tabIndex!==0)
                    throw new Error('Bad reveal control');
                for(const pointerType of ['mouse','touch']){
                    eye.focus();
                    eye.dispatchEvent(new PointerEvent('click',{pointerType,bubbles:true}));
                    if(eye.getAttribute('aria-label')!=='Hide password' || field.type!=='text' ||
                       field.value!==original || field.validity.valid!==valid)
                        throw new Error('Reveal changed the password or validation');
                    eye.click();
                    if(eye.getAttribute('aria-label')!=='Show password' || field.type!=='password' ||
                       field.value!==original || field.validity.valid!==valid)
                        throw new Error('Failed to mask');
                }
                eye.click();
                window.dispatchEvent(new Event('pagehide'));
                if(field.type!=='password')throw new Error('Password still visible on page exit');
            }
            document.querySelector('button[type=submit]').click();""" % json.dumps(fields))
    page.loadFinished.connect(submit)

timer = QTimer()
timer.timeout.connect(inspect)
timer.start(250)
QTimer.singleShot(18000, lambda: app.exit(1))
page.load(QUrl(url))
sys.exit(app.exec_())
