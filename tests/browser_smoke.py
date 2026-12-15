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
            if (document.getElementById('success')?.hidden !== false) return false;
            if (document.getElementById('again')) return true;
            document.querySelector('#success a').click();
            return false;
        })()""", lambda done: app.exit(0) if done else None)
        return
    page.runJavaScript("""document.getElementById('map')?.naturalWidth===1280 &&
        document.getElementById('status')?.textContent.startsWith('Historical snapshot')""", verify)


if setup:
    config = json.load(sys.stdin)
    initial = config.pop('initial')
    password = config.pop('newAdmin')
    forms = iter([dict(initial=initial), config, dict(password=password, again=password)])

    def submit(ok):
        if ok:
            fields = next(forms)
            page.runJavaScript("""for(const [name,value] of Object.entries(%s)){
                const el=document.getElementById(name);
                if(el.type==='checkbox')el.checked=value;else el.value=value;
            }
            document.querySelector('form').dispatchEvent(new Event('change'));
            document.querySelector('button[type=submit]').click();""" % json.dumps(fields))
    page.loadFinished.connect(submit)

timer = QTimer()
timer.timeout.connect(inspect)
timer.start(250)
QTimer.singleShot(18000, lambda: app.exit(1))
page.load(QUrl(url))
sys.exit(app.exec_())
