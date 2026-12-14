"""oneQGIS container log. Never pass raw paths, headers, payloads or SQL."""
import json
import logging
import sys
from datetime import datetime, timezone
from uuid import uuid4

_STATIC = {'/', '/ready', '/admin/settings', '/admin/devices', '/admin/layers',
           '/admin/plugins', '/admin/events', '/v2/events', '/v2/sync', '/sync',
           '/v2/projects', '/v2/layers', '/tickets', '/projects', '/timeline',
           '/QCloud365.zip'}
_ACTIONS = {'copy','sync','tickets','timeline','publish','resolve'}
_FIELDS = {'request_id','route','method','status','actor','device','target_device',
           'target_actor','editable','grants','reason','enabled','plugin','held',
           'layer','project','session','auth','duration_ms','sqlstate'}


def route(path):
    path = path.partition('?')[0]
    if path in _STATIC:
        return path
    for prefix in ('/download/', '/plugins/', '/admin/plugins/'):
        if path.startswith(prefix):
            return prefix+'*'
    for prefix in ('/v2/projects/', '/v2/layers/'):
        action = path.rsplit('/',1)[-1]
        if path.startswith(prefix) and action in _ACTIONS:
            return prefix+'*/'+action
    return 'unknown'


class JsonLog(logging.Formatter):
    def format(self, record):
        data = dict(time=datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                    level=record.levelname, service="oneQGIS",
                    event=getattr(record, 'event', 'service.message'))
        if hasattr(record, 'fields'):
            data.update({k:v for k,v in record.fields.items() if k in _FIELDS})
        else:
            data['message'] = record.getMessage()
        return json.dumps(data, separators=(',',':'), ensure_ascii=True)


def configure():
    output = logging.StreamHandler(sys.stdout)
    output.setFormatter(JsonLog())
    logging.basicConfig(level=logging.INFO, handlers=[output], force=True)


def emit(event, *, warning=False, **fields):
    logging.getLogger('qc365').log(logging.WARNING if warning else logging.INFO, event,
                                  extra={'event':event,'fields':fields})


def begin(handler):
    handler.context = dict(request_id=uuid4().hex, route=route(handler.path),
                           method=handler.command)
    handler.change = None


def committed(handler):
    if handler.change:
        event, fields = handler.change
        emit(event, **handler.context, **fields)
        handler.change = None
