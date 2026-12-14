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
    endpoint = handler.route.endpoint
    if endpoint == 'home':
        return PAGE.read_text()
    if endpoint == 'plugin_result':
        return integrations.result(cursor, handler.route.ref)
    if endpoint == 'unknown':
        raise ValueError('Unknown route')
    if handler.payload:
        payload = json.loads(handler.payload)
        if endpoint == 'admin_devices':
            result = access.manage(cursor, payload)
            if 'token' in result:
                layers.grant(cursor,result['id'],payload.get('layers',[]))
                handler.change = ("credential.issued", dict(target_actor=payload["actor"],
                                  target_device=result["id"], editable=payload["editable"],
                                  grants=payload.get("layers", [])))
            else:
                handler.change = ("credential.revoked", dict(target_device=payload["id"]))
            return result
        if endpoint == 'admin_layers':
            if payload != {'action':'scan'}:
                raise ValueError('Expected a schema scan')
            layers.register(cursor)
            layers.events.watch_projects(cursor)
            handler.change = ("layers.scanned", {})
            return dict(layers=layers.catalog(cursor))
        if endpoint == 'admin_plugins':
            plugins = integrations.control(cursor, payload)
            handler.change = ("plugin."+payload["action"], dict(plugin=payload["key"]))
            return dict(plugins=plugins)
        update(cursor, payload)
        handler.change = ("settings.updated", dict(enabled=payload["enabled"]))
    elif endpoint == 'admin_plugins':
        return dict(plugins=integrations.catalog(cursor))
    return dashboard(cursor)
