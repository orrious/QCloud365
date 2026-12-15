"""Open a dashboard-authored project through the real QGIS Postgres provider."""
import os
from qgis.core import QgsApplication, QgsProject

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
database = os.environ['PGDATABASE']
assert project.read(f'postgresql:///?dbname={database}&schema=oneqgis_projects&project=Managed'), project.error()
assert project.title() == 'Survey routes', project.title()
layer, = project.mapLayersByName('trails')
assert layer.isValid() and layer.featureCount() == 1, layer.error().message()
assert project.layerTreeRoot().findLayer(layer.id())
project.clear()
app.exitQgis()
print('PASS: QGIS opened the dashboard project and its existing PostGIS layer')
