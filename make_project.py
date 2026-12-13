"""Build the demo's seed working copy and project template once, using PyQGIS."""
from pathlib import Path
import sys
from qgis.core import (QgsApplication, QgsGeometry, QgsFeature, QgsProject, QgsVectorFileWriter,
                       QgsVectorLayer, QgsRectangle, QgsReferencedRectangle, QgsEditorWidgetSetup)
app = QgsApplication([], False)
app.initQgis()
root = Path(sys.argv[1]).resolve()
root.mkdir(parents=True, exist_ok=True)
if (root / 'points.gpkg').exists():
    raise SystemExit("Use a new directory, never replace a working copy")
p = QgsProject.instance()
p.setFileName(str(root / 'QCloud365.qgs'))
p.setTitle('QCloud365 demo')
mem = QgsVectorLayer('Point?crs=EPSG:4326&field=uid:string&field=owner:string&field=status:string', 'points', 'memory')
for i in [1,2]:
    f = QgsFeature(mem.fields())
    f.setAttributes([str(i), 'Alex', 'Open'])
    f.setGeometry(QgsGeometry.fromWkt(f'POINT({i} 1)'))
    assert mem.dataProvider().addFeatures([f])[0]
opts = QgsVectorFileWriter.SaveVectorOptions()
opts.layerName = 'points'
result = QgsVectorFileWriter.writeAsVectorFormatV3(mem, str(root / 'points.gpkg'), p.transformContext(), opts)
if result[0]:
    raise RuntimeError(result)
layer = QgsVectorLayer(str(root / 'points.gpkg')+'|layername=points', 'Survey points', 'ogr')
assert layer.isValid()
layer.setId('qcloud365_demo_points')
for name in ['uid','fid']:
    layer.setEditorWidgetSetup(layer.fields().indexOf(name), QgsEditorWidgetSetup('Hidden', {}))
p.addMapLayer(layer)
p.setCrs(layer.crs())
p.viewSettings().setDefaultViewExtent(QgsReferencedRectangle(QgsRectangle(0,0,3,2),layer.crs()))
assert p.write()
p.clear()
