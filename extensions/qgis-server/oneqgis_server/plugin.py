"""One synchronous QGIS Server instance per process. No shared project cache."""
import re
from tempfile import TemporaryDirectory
from urllib.parse import parse_qsl, urlencode

from qgis.core import QgsProject, QgsSymbol, QgsSingleSymbolRenderer
from qgis.PyQt.QtGui import QColor
from .view import preview, capabilities
from qgis.server import (QgsAccessControlFilter, QgsBufferServerRequest,
                         QgsBufferServerResponse, QgsServerFilter)

from .snapshot import Rejected, materialize


def parameters(query):
    if len(query) > 4096:
        raise Rejected(400)
    p = {}
    try:
        for name, value in parse_qsl(query, keep_blank_values=True, strict_parsing=True,
                                     max_num_fields=16):
            key = name.upper()
            if key in p:
                raise Rejected(400)
            p[key] = value
    except ValueError:
        raise Rejected(400)
    operation = p.get('REQUEST')
    if p == {'REQUEST': 'Preview'}:
        return p, None
    if operation == 'GetCapabilities':
        if (p.keys() - {'REQUEST', 'SERVICE', 'VERSION'} or p.get('SERVICE', 'WMS') != 'WMS'
                or p.get('VERSION', '1.3.0') != '1.3.0'):
            raise Rejected(400)
        return p, None
    if operation not in ('GetMap', 'GetLegendGraphic'):
        raise Rejected(403)
    for key, value in [('SERVICE', 'WMS'), ('VERSION', '1.3.0'), ('FORMAT', 'image/png')]:
        if p.setdefault(key, value) != value:
            raise Rejected(400)
    common = {'SERVICE', 'VERSION', 'FORMAT', 'REQUEST'}
    if operation == 'GetMap':
        if p.keys() - common - {'LAYERS', 'STYLES', 'CRS', 'BBOX', 'WIDTH', 'HEIGHT', 'TRANSPARENT'}:
            raise Rejected(400)
        if p.get('STYLES', '').strip(',') or p.get('TRANSPARENT', 'FALSE').upper() not in ('TRUE', 'FALSE'):
            raise Rejected(400)
        if not re.fullmatch(r'EPSG:[1-9][0-9]{2,5}', p.get('CRS', '')):
            raise Rejected(400)
        for key in ('WIDTH', 'HEIGHT'):
            if not re.fullmatch(r'[1-9][0-9]{0,3}', p.get(key, '')) or int(p[key]) > 2048:
                raise Rejected(400)
        parts = p.get('BBOX', '').split(',')
        if len(parts) != 4 or not all(re.fullmatch(r'-?[0-9]{1,12}(?:\.[0-9]{1,16})?', v)
                                      for v in parts):
            raise Rejected(400)
        xmin, ymin, xmax, ymax = map(float, parts)
        if xmin >= xmax or ymin >= ymax:
            raise Rejected(400)
        ids = p.get('LAYERS', '').split(',')
    else:
        if p.keys() - common - {'LAYER'}:
            raise Rejected(400)
        ids = [p.get('LAYER', '')]
    if (len(ids) > 32 or len(ids) != len(set(ids)) or
            not all(re.fullmatch(r'[a-zA-Z0-9_.-]{1,160}', mid) for mid in ids)):
        raise Rejected(400)
    return p, ids


def render(package, query, dispatch, previous):
    """Use a new project per call. Restore the host server's project even on failure."""
    params, ids = parameters(query)
    with TemporaryDirectory(prefix='oneqgis-map-') as directory:
        path, ordered, unstyled = materialize(package, ids, directory, params['REQUEST'] == 'Preview')
        if ids is None:
            ids = ordered
        project = QgsProject()
        try:
            QgsProject.setInstance(project)
            if not project.read(path) or {layer.name() for layer in project.mapLayers().values()} != set(ids):
                raise Rejected(422)
            for layer in project.mapLayers().values():
                if not layer.isValid() or layer.providerType() != 'ogr' or not layer.readOnly():
                    raise Rejected(422)
                if layer.name() in unstyled:
                    symbol = QgsSymbol.defaultSymbol(layer.geometryType())
                    symbol.setColor(QColor('#2e7d32'))
                    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
            if params['REQUEST'] == 'GetCapabilities':
                return capabilities(project, ids)
            if params['REQUEST'] == 'Preview':
                params = preview(project, ids)
            project.writeEntry("WMSUseLayerIDs", "/", False)
            req = QgsBufferServerRequest('http://localhost/wms?' + urlencode(params))
            response = QgsBufferServerResponse()
            dispatch(req, response, project, params['REQUEST'])
            data = bytes(response.body())
            if response.statusCode() != 200 or not data.startswith(b'\x89PNG\r\n\x1a\n'):
                raise Rejected(422)
            return data
        finally:
            QgsProject.setInstance(previous)
            project.clear()


class ReadOnlyLayers(QgsAccessControlFilter):
    def __init__(self, iface):
        super().__init__(iface)
        self.allowed = frozenset()

    def layerPermissions(self, layer):
        rights = QgsAccessControlFilter.LayerPermissions()
        rights.canRead = layer.id() in self.allowed and layer.providerType() == 'ogr'
        rights.canInsert = rights.canUpdate = rights.canDelete = False
        return rights

    def allowToEdit(self, layer, feature):
        return False


class OneQgisServer(QgsServerFilter):
    def __init__(self, iface):
        super().__init__(iface)
        self.access = ReadOnlyLayers(iface)
        self.operation = None
        self.accepted = False
        iface.registerAccessControl(self.access, 100)
        iface.registerFilter(self, 100)

    def requestReady(self):
        handler = self.serverInterface().requestHandler()
        self.accepted = bool(self.access.allowed and handler.parameter('SERVICE') == 'WMS'
                             and handler.parameter('REQUEST') == self.operation)
        if not self.accepted:
            handler.setParameter('SERVICE', 'DENIED')

    def render(self, server, package, query):
        def dispatch(req, response, project, operation):
            self.access.allowed = frozenset(project.mapLayers())
            self.operation = operation
            self.accepted = False
            try:
                server.handleRequest(req, response, project)
                if not self.accepted:
                    raise Rejected(403)
            finally:
                self.operation = None
                self.accepted = False
                self.access.allowed = frozenset()

        return render(package, query, dispatch, None)
