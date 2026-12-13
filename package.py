"""Generate installable archives in dist/ from the two plugin directories."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).parent
dist = root/'dist'
dist.mkdir(exist_ok=True)
for name, folder, files in [
    ('QGIS', root/'qgis/qcloud365', ['__init__.py','metadata.txt','plugin.py']),
    ('QField', root/'qfield', ['main.qml','metadata.txt'])
]:
    with ZipFile(dist/f'QCloud365-{name}.zip','w',ZIP_DEFLATED) as z:
        for filename in files:
            z.write(folder/filename, 'qcloud365/'+filename)
