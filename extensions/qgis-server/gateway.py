"""Private WSGI entrypoint. One synchronous QGIS runtime per worker."""
from http import HTTPStatus
import json
import os

from qgis.core import QgsApplication
from qgis.server import QgsServer
from oneqgis_server import serverClassFactory
from oneqgis_server.snapshot import MAX_PACKAGE, Rejected

QgsApplication.setPrefixPath('/usr', True)
qgis = QgsApplication([], False)
qgis.initQgis()
server = QgsServer()
plugin = serverClassFactory(server.serverInterface())


def application(env, start_response):
    headers = [('Cache-Control', 'private, no-store'), ('X-Content-Type-Options', 'nosniff')]
    status = 200
    data = b''
    try:
        if env['PATH_INFO'] == '/ready' and env['REQUEST_METHOD'] == 'GET':
            status = 204
        elif env['PATH_INFO'] != '/render':
            raise Rejected(404)
        elif env['REQUEST_METHOD'] != 'POST' or env.get('CONTENT_TYPE') != 'application/zip':
            raise Rejected(405)
        else:
            size = int(env.get('CONTENT_LENGTH') or '0')
            if not 0 < size <= MAX_PACKAGE:
                raise Rejected(413)
            package = env['wsgi.input'].read(size)
            if len(package) != size:
                raise Rejected(400)
            data = plugin.render(server, package, env.get('QUERY_STRING', ''))
            headers.append(('Content-Type', 'application/xml' if data.startswith(b'<') else 'image/png'))
    except Rejected as exc:
        status = exc.status
    except Exception:
        # Provider errors can contain URIs or private data.
        status = 503
    if status != 204:
        headers.append(('Content-Length', str(len(data))))
        print(json.dumps(dict(event='map.request', status=status, worker=os.getpid())), flush=True)
    start_response(f'{status} {HTTPStatus(status).phrase}', headers)
    return [data]
