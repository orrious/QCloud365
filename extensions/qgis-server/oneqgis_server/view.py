"""Derive view bounds from the authorized features, never stored project extents."""
import math
from xml.etree import ElementTree as ET
from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsRectangle

from .snapshot import Rejected


def bounds(project, ids, crs):
    extent = QgsRectangle()
    for mid in ids:
        layer = project.mapLayersByName(mid)[0]
        if layer.featureCount() == 0:
            continue
        transform = QgsCoordinateTransform(layer.crs(), QgsCoordinateReferenceSystem(crs), project)
        rect = layer.extent()
        if rect.isEmpty():
            rect.grow(1e-7)
        extent.combineExtentWith(transform.transformBoundingBox(rect))
    if extent.isNull():
        return -1, -1, 1, 1
    x, y = extent.center().x(), extent.center().y()
    w, h = extent.width(), extent.height()
    if not all(math.isfinite(n) for n in (x, y, w, h)):
        raise Rejected(422)
    if crs == 'EPSG:3857':
        h = max(h, w * 0.625, 1) * 1.2
        w = h * 1.6
    return x - w / 2, y - h / 2, x + w / 2, y + h / 2


def preview(project, ids):
    rect = bounds(project, ids, 'EPSG:3857')
    return dict(SERVICE='WMS', VERSION='1.3.0', FORMAT='image/png', REQUEST='GetMap',
                LAYERS=','.join(ids), STYLES='', CRS='EPSG:3857', WIDTH=1280, HEIGHT=800,
                BBOX=','.join(map(str, rect)))


def capabilities(project, ids):
    # Advertise only supported operations. Never expose provider paths, other
    # services or the private QGIS Server Plugin endpoint in QGIS Server's default response.
    root = ET.Element('WMS_Capabilities', version='1.3.0', xmlns='http://www.opengis.net/wms',
                      attrib={'xmlns:xlink': 'http://www.w3.org/1999/xlink'})
    def link(parent):
        ET.SubElement(parent, 'OnlineResource', {'xlink:type': 'simple',
                                               'xlink:href': 'ONEQGIS_WMS_ENDPOINT'})
    service = ET.SubElement(root, 'Service')
    ET.SubElement(service, 'Name').text = 'WMS'
    ET.SubElement(service, 'Title').text = 'oneQGIS'
    link(service)
    for key, value in (('LayerLimit', '32'), ('MaxWidth', '2048'), ('MaxHeight', '2048')):
        ET.SubElement(service, key).text = value
    cap = ET.SubElement(root, 'Capability')
    request = ET.SubElement(cap, 'Request')
    for op in ('GetCapabilities', 'GetMap', 'GetLegendGraphic'):
        item = ET.SubElement(request, op)
        ET.SubElement(item, 'Format').text = 'text/xml' if op == 'GetCapabilities' else 'image/png'
        link(ET.SubElement(ET.SubElement(ET.SubElement(item, 'DCPType'), 'HTTP'), 'Get'))
    ET.SubElement(ET.SubElement(cap, 'Exception'), 'Format').text = 'XML'
    group = ET.SubElement(cap, 'Layer')
    ET.SubElement(group, 'Title').text = 'oneQGIS'
    for crs in ('EPSG:3857', 'EPSG:4326'):
        ET.SubElement(group, 'CRS').text = crs
    for mid in ids:
        layer = ET.SubElement(group, 'Layer', queryable='0')
        ET.SubElement(layer, 'Name').text = mid
        ET.SubElement(layer, 'Title').text = mid
        box = ET.SubElement(layer, 'EX_GeographicBoundingBox')
        x1, y1, x2, y2 = bounds(project, [mid], 'EPSG:4326')
        for tag, v in zip(('westBoundLongitude', 'eastBoundLongitude',
                           'southBoundLatitude', 'northBoundLatitude'), (x1, x2, y1, y2)):
            ET.SubElement(box, tag).text = str(v)
        rect = bounds(project, [mid], 'EPSG:3857')
        ET.SubElement(layer, 'BoundingBox', dict(zip(('minx', 'miny', 'maxx', 'maxy'),
                                                    map(str, rect))), CRS='EPSG:3857')
    return ET.tostring(root, encoding='utf-8')
