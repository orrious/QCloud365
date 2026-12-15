"""Seed only disposable validation databases, after verifying empty startup."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
from contextlib import closing
import psycopg2


def load_fixture():
    folder = Path(__file__).parent / 'fixtures'
    package = BytesIO()
    with ZipFile(package, 'w') as archive:
        for name in ('oneQGIS.qgs', 'points.gpkg'):
            archive.write(folder / name, name)
    with closing(psycopg2.connect('')) as db, db, db.cursor() as cursor:
        cursor.execute('SELECT count(*) FROM oneqgis.project')
        if cursor.fetchone() != (0,):
            raise RuntimeError('Expected a fresh validation database')
        cursor.execute("INSERT INTO oneqgis.project(name,package,fixture) VALUES ('oneQGIS demo',%s,true)",
                       (package.getvalue(),))
        cursor.execute((folder / 'points.sql').read_text())


if __name__ == '__main__':
    load_fixture()
