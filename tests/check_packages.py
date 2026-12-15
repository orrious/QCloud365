"""The committed local installers must match what the dashboard builds."""
import io
import sys
from zipfile import ZipFile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native_client import unit
ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ('oneQGIS-QGIS.zip','oneQGIS-QField.zip','oneqgis_server.zip')

for name in PLUGINS:
    with ZipFile(ROOT / 'dist' / name) as shipped, ZipFile(io.BytesIO(unit('archive',name=name,raw=True))) as built:
        assert sorted(shipped.namelist()) == sorted(built.namelist()), name
        for member in built.namelist():
            assert shipped.read(member) == built.read(member), (name, member)
print('PASS: local client installers match packaged sources')
