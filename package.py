"""Build plugins for one configured origin, without bundling credentials."""
import hashlib
import io
import os
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from transport import LOCAL, origin

ROOT = Path(__file__).parent
PLUGINS = {
    'oneQGIS-QGIS.zip': ('qgis/oneqgis', ['__init__.py', 'metadata.txt', 'plugin.py', 'outbox.py', 'registered.py', 'design.py', 'timeline.py']),
    'oneQGIS-QField.zip': ('qfield', ['main.qml', 'LayerSync.qml', 'metadata.txt']),
}


def archive(name, public_url):
    endpoint = origin(public_url)
    folder, files = PLUGINS[name]
    stream = io.BytesIO()
    with ZipFile(stream, 'w', ZIP_DEFLATED) as z:
        for filename in files:
            data = (ROOT / folder / filename).read_text()
            if filename in ('main.qml','plugin.py'):
                if data.count(LOCAL) != 1:
                    raise ValueError('Missing or ambiguous client URL')
                data = data.replace(LOCAL, endpoint)
                if endpoint != LOCAL:
                    suffix = '-' + hashlib.sha256(endpoint.encode()).hexdigest()[:16]
                    cache = 'oneqgis-demo' if filename == 'plugin.py' else 'oneQGIS_demo'
                    data = data.replace(cache, cache + suffix)
            z.writestr('oneqgis/' + filename, data)
    return stream.getvalue()


if __name__ == '__main__':
    dist = ROOT / 'dist'
    dist.mkdir(exist_ok=True)
    for name in PLUGINS:
        (dist / name).write_bytes(archive(name, os.getenv('PUBLIC_URL', LOCAL)))
