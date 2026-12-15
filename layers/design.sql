CREATE TABLE IF NOT EXISTS oneqgis.project_history (
        change_id uuid PRIMARY KEY REFERENCES oneqgis.receipt(change_id),
        project uuid NOT NULL, layer_id text NOT NULL, section text NOT NULL,
        before_xml text, after_xml text, held boolean NOT NULL
    )
