"""oneQGIS management HTTP adapter."""
import access
import integrations
import layers.events
import _oneqgis
import json
import os
from pathlib import Path

PAGE = Path(__file__).with_name('web') / 'index.html'


def authorized(header):
    return _oneqgis.admin_authorized(header, os.getenv("ADMIN_PASSWORD", ""))


def update(cursor, payload):
    if not isinstance(payload, dict):
        raise ValueError('Expected project settings')
    name, enabled = payload.get('name'), payload.get('enabled')
    if not isinstance(name, str) or type(enabled) != bool:
        raise ValueError('Enter a project name of 1–64 characters and a sync state.')
    access.run(cursor, _oneqgis.update_settings, name.strip(), enabled)


def dashboard(cursor):
    data = json.loads(access.run(cursor, _oneqgis.dashboard, layers.configured_schemas()))
    data.update(plugins=integrations.catalog(cursor), connected=layers.events.connected())
    return data


def handle(handler, cursor):
    if handler.path == '/' and handler.command == 'GET':
        return PAGE.read_text()
    if handler.command == 'GET' and handler.path.startswith('/admin/plugins/'):
        return integrations.result(cursor, handler.path.removeprefix('/admin/plugins/'))
    if handler.path not in ('/admin/settings', '/admin/plugins', '/admin/devices', '/admin/layers'):
        raise ValueError('Unknown route')
    if handler.command == 'POST':
        size = int(handler.headers.get('Content-Length','0'))
        if (handler.headers.get('Origin') != handler.server.transport.origin
                or handler.headers.get('X-oneQGIS') != 'admin' or not 0 < size <= 2048):
            raise ValueError('Invalid settings request')
        payload = json.loads(handler.rfile.read(size))
        if handler.path == '/admin/devices':
            result = access.manage(cursor, payload)
            if 'token' in result:
                layers.grant(cursor,result['id'],payload.get('layers',[]))
                handler.change = ("credential.issued", dict(target_actor=payload["actor"],
                                  target_device=result["id"], editable=payload["editable"],
                                  grants=payload.get("layers", [])))
            else:
                handler.change = ("credential.revoked", dict(target_device=payload["id"]))
            return result
        if handler.path == '/admin/layers':
            if payload != {'action':'scan'}:
                raise ValueError('Expected a schema scan')
            layers.register(cursor)
            layers.events.watch_projects(cursor)
            handler.change = ("layers.scanned", {})
            return dict(layers=layers.catalog(cursor))
        if handler.path == '/admin/plugins':
            plugins = integrations.control(cursor, payload)
            handler.change = ("plugin."+payload["action"], dict(plugin=payload["key"]))
            return dict(plugins=plugins)
        update(cursor, payload)
        handler.change = ("settings.updated", dict(enabled=payload["enabled"]))
    elif handler.path == '/admin/plugins':
        return dict(plugins=integrations.catalog(cursor))
    return dashboard(cursor)
