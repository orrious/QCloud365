"""Only local feature tables and styles from the authorized snapshot."""
from io import BytesIO
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile


class Rejected(Exception):
    def __init__(self, status):
        self.status = status


UUID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
MAX_PACKAGE = 32 * 1024 * 1024


def materialize(package, selected, directory, preview):
    """Build a minimal read-only QGS using only selected feature tables and styles."""
    filename = 'History.qgs'
    root = ET.Element('qgis')
    layers = ET.SubElement(root, 'projectlayers')
    with ZipFile(BytesIO(package)) as archive:
        names = archive.namelist()
        if (len(names) > 258 or len(names) != len(set(names)) or filename not in names
                or sum(e.file_size for e in archive.infolist()) > 96 * 1024 * 1024
                or any(n not in (filename, 'project.json') and
                       not re.fullmatch(UUID + r'\.gpkg', n) for n in names)):
            raise Rejected(422)
        xml = archive.read(filename)
        if len(xml) > 8 * 1024 * 1024 or b'<!ENTITY' in xml or b'\0' in xml:
            raise Rejected(422)
        source = ET.fromstring(xml)
        root.set('version', source.get('version', '3.40.0'))
        if source.find('projectCrs') is not None:
            root.append(source.find('projectCrs'))
        # The QGIS layer tree is top-first. WMS paints the last layer on top.
        order = []
        def walk(group, visible=True):
            for node in group:
                checked = visible and node.get('checked') != 'Qt::Unchecked'
                if node.tag == 'layer-tree-group':
                    walk(node, checked)
                elif node.tag == 'layer-tree-layer':
                    order.append((node.get('id'), checked))
        group = source.find('layer-tree-group')
        if group is not None:
            walk(group)
        hidden = {mid for mid, checked in order if not checked}
        seen = []
        for item in source.findall('./projectlayers/maplayer'):
            mid = item.findtext('id')
            if selected is not None and mid not in selected:
                continue
            if preview and mid in hidden:
                continue
            if item.findtext('datasource', '').endswith('|layername=oneqgis_events'):
                continue
            match = re.fullmatch(r'\./(' + UUID + r'\.gpkg)\|layername=features',
                                 item.findtext('datasource', ''))
            if (not match or item.findtext('provider') != 'ogr' or mid in seen
                    or match[1] not in names):
                raise Rejected(403)
            if not mid or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,160}', mid):
                raise Rejected(422)
            seen.append(mid)
            path = Path(directory, match[1])
            with path.open('xb') as output:
                output.write(archive.read(match[1]))
            path.chmod(0o400)
            layer = ET.SubElement(layers, 'maplayer', type='vector', readOnly='1')
            for key in ('geometry', 'wkbType', 'labelsEnabled', 'hasScaleBasedVisibilityFlag',
                        'minScale', 'maxScale'):
                if key in item.attrib:
                    layer.set(key, item.get(key))
            ET.SubElement(layer, 'id').text = mid
            ET.SubElement(layer, 'layername').text = mid
            ET.SubElement(layer, 'datasource').text = str(path) + '|layername=features'
            ET.SubElement(layer, 'provider').text = 'ogr'
            # Trusted project authors control symbology. Never import other providers,
            # project macros, joins, actions, private journals or embedded projects.
            for key in ('srs', 'renderer-v2', 'labeling', 'blendMode', 'featureBlendMode',
                        'layerOpacity', 'simplifyDrawingHints', 'diagrams'):
                if item.find(key) is not None:
                    layer.append(item.find(key))
        if selected is not None and set(seen) != set(selected):
            raise Rejected(403)
    if not seen or len(seen) > 32:
        raise Rejected(422)
    ordered = list(dict.fromkeys(mid for mid, _ in order if mid in seen))
    ordered.extend(mid for mid in seen if mid not in ordered)
    dest = Path(directory, 'render.qgs')
    ET.ElementTree(root).write(dest, encoding='utf-8', xml_declaration=True)
    unstyled = {n.findtext('id') for n in layers if n.find('renderer-v2') is None}
    return str(dest), list(reversed(ordered)), unstyled
