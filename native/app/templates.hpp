#pragma once
namespace qc {
constexpr auto layerTemplate=R"tpl(<qgis version="3.40.6" projectname="{title}">
      <title>{title}</title><projectCrs>{crs}</projectCrs>
      <layer-tree-group><layer-tree-layer id="{layer}" name="{title}" checked="Qt::Checked"
         source="./features.gpkg|layername=features" providerKey="ogr"/></layer-tree-group>
      <projectlayers>
        <maplayer type="vector" geometry="{geom}" wkbType="{shape}" readOnly="{ro}">
          <id>{layer}</id><datasource>./features.gpkg|layername=features</datasource>
          <layername>{title}</layername><provider encoding="UTF-8">ogr</provider>
          <srs>{crs}</srs><extent>{bounds}</extent>
          <fieldConfiguration>{config}</fieldConfiguration>
          <aliases><alias field="qc_key" name="{key}"/>{aliases}</aliases>
          <editable>{readonly}</editable>
        </maplayer>
        <maplayer type="vector" geometry="{geom}" wkbType="{shape}" readOnly="1">
          <id>oneqgis_events</id><datasource>./features.gpkg|layername=oneqgis_events</datasource>
          <layername>oneQGIS local journal</layername><provider encoding="UTF-8">ogr</provider>
          <flags><Private>1</Private><Identifiable>0</Identifiable></flags>
        </maplayer>
      </projectlayers>
      <ProjectViewSettings><DefaultViewExtent><spatialrefsys><authid>EPSG:{srid}</authid></spatialrefsys>
          <extent>{bounds}</extent></DefaultViewExtent></ProjectViewSettings>
      <mapcanvas><extent>{bounds}</extent><destinationsrs>{crs}</destinationsrs></mapcanvas>
    </qgis>)tpl";
constexpr auto journalLayer=R"tpl(
    <maplayer type="vector" geometry="Point" wkbType="Point" readOnly="1">
      <id>oneqgis_events</id>
      <datasource>./points.gpkg|layername=oneqgis_events</datasource>
      <layername>oneQGIS local journal</layername>
      <provider encoding="UTF-8">ogr</provider>
      <flags><Private>1</Private><Identifiable>0</Identifiable></flags>
    </maplayer>
)tpl";
constexpr auto journalSQL=R"tpl(
                      CREATE TABLE oneqgis_events (
                        fid INTEGER PRIMARY KEY AUTOINCREMENT, geom POINT, uid TEXT,
                        owner TEXT, status TEXT, kind TEXT, changeid TEXT UNIQUE
                      );
                      INSERT INTO gpkg_contents(table_name,data_type,identifier,srs_id)
                          VALUES ('oneqgis_events','features','oneqgis_events',4326);
                      INSERT INTO gpkg_geometry_columns VALUES ('oneqgis_events','geom','POINT',4326,0,0);
                    )tpl";
constexpr auto uuidSQL=R"tpl(lower(hex(randomblob(4))||'-'||hex(randomblob(2))||'-4'||substr(hex(randomblob(2)),2)||
                  '-'||substr('89ab',(random() & 3)+1,1)||substr(hex(randomblob(2)),2)||'-'||hex(randomblob(6))))tpl";
}
