"""Use the same WMS fixtures in the Ubuntu TLS replay and Compose tests."""
import os
import runpy
from replay import service

assert os.environ['PGDATABASE'] == 'oneqgis_maps_test'
with service():
    runpy.run_path('tests/wms_smoke.py')
