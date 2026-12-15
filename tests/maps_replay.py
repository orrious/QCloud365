"""Use the same WMS fixtures in the Ubuntu TLS replay and Compose tests."""
import os
import runpy
from replay import service
from admin_smoke import call
from io import BytesIO
from zipfile import ZipFile

assert os.environ['PGDATABASE'] == 'oneqgis_maps_test'
with service():
    path = '/plugins/oneqgis_server.zip'
    call(path,401,auth=False)
    with ZipFile(BytesIO(call(path,200))) as download, ZipFile('dist/oneqgis_server.zip') as shipped:
        assert set(download.namelist()) == set(shipped.namelist())
        for name in shipped.namelist():
            assert shipped.read(name) == download.read(name)
    runpy.run_path('tests/wms_smoke.py')
