"""Add a transactional change journal to a fresh download, never to a live cache."""
import io
import sqlite3
from zipfile import ZipFile, ZIP_DEFLATED

LAYER = b"""
    <maplayer type="vector" geometry="Point" wkbType="Point" readOnly="1">
      <id>oneqgis_events</id>
      <datasource>./points.gpkg|layername=oneqgis_events</datasource>
      <layername>oneQGIS local journal</layername>
      <provider encoding="UTF-8">ogr</provider>
      <flags><Private>1</Private><Identifiable>0</Identifiable></flags>
    </maplayer>
"""


def augment(package):
    out = io.BytesIO()
    with ZipFile(io.BytesIO(package)) as src, ZipFile(out,'w',ZIP_DEFLATED) as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == 'oneQGIS.qgs' and b'oneqgis_events' not in data:
                data = data.replace(b'</projectlayers>', LAYER + b'</projectlayers>')
            if name == 'points.gpkg':
                db = sqlite3.connect(':memory:')
                try:
                    db.deserialize(data)
                    db.executescript("""
                      CREATE TABLE oneqgis_events (
                        fid INTEGER PRIMARY KEY AUTOINCREMENT, geom POINT, uid TEXT,
                        owner TEXT, status TEXT, kind TEXT, changeid TEXT UNIQUE
                      );
                      INSERT INTO gpkg_contents(table_name,data_type,identifier,srs_id)
                          VALUES ('oneqgis_events','features','oneqgis_events',4326);
                      INSERT INTO gpkg_geometry_columns VALUES ('oneqgis_events','geom','POINT',4326,0,0);
                    """)
                    for action, ref in [('UPDATE','NEW'), ('DELETE','OLD'), ('INSERT','NEW')]:
                        db.execute(f"""CREATE TRIGGER oneqgis_{action} AFTER {action} ON points
                            BEGIN
                            INSERT INTO oneqgis_events(geom,uid,owner,status,kind,changeid)
                            VALUES ({ref}.geom,{ref}.uid,{ref}.owner,{ref}.status,
                                    '{action.lower()}',lower(hex(randomblob(4)) || '-' ||
                                    hex(randomblob(2)) || '-4' || substr(hex(randomblob(2)),2) ||
                                    '-' || substr('89ab', (random() & 3)+1,1) ||
                                    substr(hex(randomblob(2)),2) || '-' || hex(randomblob(6))));
                            END""")
                    data = db.serialize()
                finally:
                    db.close()
            dst.writestr(name,data)
    return out.getvalue()
