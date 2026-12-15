"""Private API for an existing QGIS Server. Ordinary OWS requests are untouched."""
import base64
import hmac
import json
import os
from pathlib import Path
import re
import time
from zipfile import BadZipFile

from qgis.server import QgsServerApi, QgsServerRequest

from .plugin import render
from .snapshot import MAX_PACKAGE, Rejected

ROOT = '/oneqgis/render'
MAX_BODY = 45 * 1024 * 1024


def unpack(request, key):
    if request.method() != QgsServerRequest.PostMethod:
        raise Rejected(405)
    if key is None:
        raise Rejected(503)
    if request.header('Content-Type').split(';')[0].strip() != 'application/json':
        raise Rejected(415)
    signature = request.header('X-OneQGIS-Signature')
    if not re.fullmatch('[0-9a-f]{64}', signature):
        raise Rejected(403)
    raw = request.data()
    if not 0 < raw.size() <= MAX_BODY:
        raise Rejected(413)
    body = bytes(raw)
    if not hmac.compare_digest(hmac.digest(key, body, 'sha256').hex(), signature):
        raise Rejected(403)
    message = json.loads(body)
    if not isinstance(message, dict) or set(message) != {'time', 'query', 'package'}:
        raise Rejected(400)
    if type(message['time']) is not int or abs(int(time.time()) - message['time']) > 60:
        raise Rejected(403)
    if not isinstance(message['query'], str) or not isinstance(message['package'], str):
        raise Rejected(400)
    package = base64.b64decode(message['package'], validate=True)
    if not 0 < len(package) <= MAX_PACKAGE:
        raise Rejected(413)
    return package, message['query']


class RenderApi(QgsServerApi):
    def __init__(self, iface):
        super().__init__(iface)
        self.key = None
        try:
            key = Path(os.environ['ONEQGIS_RENDERER_KEY_FILE']).read_bytes().strip()
            if re.fullmatch(b'[0-9a-f]{64}', key):
                self.key = key
        except (KeyError, OSError):
            # No shared secret means this endpoint alone is unavailable.
            pass

    def name(self):
        return 'oneQGIS'

    def description(self):
        return 'Render an authorized oneQGIS snapshot'

    def rootPath(self):
        return ROOT

    def accept(self, url):
        return url.path().endswith(ROOT) and not url.hasQuery()

    def executeRequest(self, context):
        response = context.response()
        response.setHeader('Cache-Control', 'private, no-store')
        try:
            package, query = unpack(context.request(), self.key)
            service = context.serverInterface().serviceRegistry().getService('WMS')
            if service is None:
                raise Rejected(503)

            def dispatch(request, output, project, operation):
                # Calling server.handleRequest recursively would replace the host
                # request handler and run unrelated plugins on the nested request.
                service.executeRequest(request, output, project)
                output.finish()

            data = render(package, query, dispatch, context.project())
            response.setHeader('Content-Type', 'application/xml' if data.startswith(b'<') else 'image/png')
            response.write(data)
        except Rejected as err:
            response.setStatusCode(err.status)
        except (ValueError, BadZipFile):
            response.setStatusCode(400)
        except Exception:
            # Provider and QGIS exception text can include private layer data.
            response.setStatusCode(503)


class ServerPlugin:
    def __init__(self, iface):
        self.api = RenderApi(iface)
        if not iface.serviceRegistry().registerApi(self.api):
            raise RuntimeError('Could not register oneQGIS Server API')
