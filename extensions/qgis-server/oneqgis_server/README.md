# QGIS Server Plugin

This experimental server-only plugin adds a private API to QGIS Server 3.40 with Python and WMS support. It runs in the existing QGIS Server process. Each worker must handle one request at a time. Use it only when your oneQGIS project and style authors are trusted with the permissions of that process.

## Installation

1. Extract the ZIP into the directory specified by the QGIS Server worker's `QGIS_PLUGINPATH`. The resulting path should be `$QGIS_PLUGINPATH/oneqgis_server/metadata.txt`. Preserve other plugins and existing search paths. Mount the extracted directory read-only for a containerized server.
2. Generate one dedicated secret with `(umask 077 && openssl rand -hex 32 > plugin.key)`. Put identical copies outside the plugin directory on QGIS Server and oneQGIS. Limit access to the respective service accounts. Set `ONEQGIS_QGIS_SERVER_KEY_FILE` in the **QGIS worker process environment** to its absolute path. Restart the workers. An absent or malformed key disables the render endpoint. Rotate the key on both sides together and restart both services.
3. Configure a private HTTPS listener on your existing reverse proxy. Forward only POST requests for `/oneqgis/render` with no query string to QGIS Server FastCGI. Preserve the URI, JSON body, `HTTP_CONTENT_TYPE` and `HTTP_X_ONEQGIS_SIGNATURE`. Restrict access to the oneQGIS service, disable caching and deny this path on public listeners. Set the body limit to 45 MiB. Keep server clocks synchronized. Do not log request bodies or signature headers.
4. On the oneQGIS side add the `compose.qgis-plugin.yaml` overlay to your existing Compose files. Provide `ONEQGIS_QGIS_SERVER_URL=https://maps.example.org/oneqgis/render` and place the key at `./qgis-server-tls/plugin.key` in the Compose project. For a private CA put its bundle in the same directory and set `ONEQGIS_QGIS_SERVER_CA_FILE=/run/oneqgis/qgis-server/ca.crt`. Recreate the app. No database or user credentials are needed by this plugin.
5. A JSON POST with no signature should return HTTP 403. Test a project with **Open map**, a historical revision and your normal WMS service. Remove this plugin directory and restart the workers to uninstall.

See [deployment instructions and Nginx configuration](https://github.com/orrious/oneQGIS/blob/main/deploy/QGIS-SERVER-PLUGIN.md) for details.
