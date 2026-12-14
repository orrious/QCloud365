"""Native routing and HTTP host contract."""
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import _oneqgis
from service import Handler
from transport import Transport


def route(method, path):
    return _oneqgis.route(method, path, ['plugin.zip'])


class RoutingTest(unittest.TestCase):
    def test_methods_and_references(self):
        for method, path, endpoint, ref in [
            ('GET','/v2/projects/p/version/copy','project_copy','p/version'),
            ('POST','/v2/projects/p/version/tickets','project_tickets','p/version'),
            ('POST','/v2/projects/p/resolve','project_resolve','p'),
            ('POST','/v2/layers/l/sync','layer_sync','l'),
            ('GET','/admin/plugins/geojson/export','plugin_result','geojson/export'),
            ('GET','/plugins/plugin.zip','archive','plugin.zip'),
            ('GET','/v2/events','client_events',''),
            ('GET','/admin/events','dashboard_events',''),
        ]:
            with self.subTest(path=path):
                item = route(method,path)
                self.assertEqual((item.endpoint,item.ref),(endpoint,ref))
                self.assertEqual(route('POST' if method=='GET' else 'GET',path).endpoint,'unknown')
        for path in ('/plugins/missing.zip','/v2/layers/l/timeline','/v2/projects//sync',
                     '/v2/projects/p/sync?secret','/ready?secret'):
            for method in ('GET','POST'):
                self.assertEqual(route(method,path).endpoint,'unknown')

    def test_challenges_and_binary_headers(self):
        for path, scheme in [('/','Basic'),('/admin/events','Basic'),('/plugins/plugin.zip','Basic'),
                             ('/v2/projects','Bearer'),('/download/private','Bearer')]:
            item = route('GET',path)
            fields = dict(item.headers(401,'json',2))
            self.assertEqual(fields['WWW-Authenticate'],scheme+' realm="oneQGIS"')
            self.assertEqual(fields['Cache-Control'],'no-store')
        fields = dict(item.headers(200,'zip',456))
        self.assertEqual(fields['Content-Length'],'456')
        self.assertEqual(fields['Content-Type'],'application/zip')
        self.assertNotIn('WWW-Authenticate',fields)

    def test_guarded_uploads(self):
        for path in ('/v2/projects/p/publish','/v2/projects/p/sync','/v2/projects/p/timeline',
                     '/v2/projects/p/resolve','/v2/layers/l/sync','/sync','/v2/sync'):
            item = route('POST',path)
            self.assertTrue(item.guarded)
            self.assertEqual(item.body_size(['65536'],False,[],['demo'],''),65536)
            for lengths in ([],['0'],['-1'],['1x'],['2','2'],['65537']):
                with self.assertRaises(ValueError):
                    item.body_size(lengths,False,[],['demo'],'')
            with self.assertRaises(ValueError):
                item.body_size(['2'],True,[],['demo'],'')
        self.assertFalse(route('POST','/v2/layers/l/tickets').guarded)

    def test_admin_upload_policy(self):
        item = route('POST','/admin/settings')
        self.assertEqual(item.body_size(['2048'],False,['url'],['admin'],'url'),2048)
        for size, origins, markers in [('2049',['url'],['admin']),('2',['url','url'],['admin']),
                                       ('2',['wrong'],['admin']),('2',['url'],['demo'])]:
            with self.assertRaises(ValueError):
                item.body_size([size],False,origins,markers,'url')

    def test_short_upload_never_borrows_connection(self):
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(transport=Transport())
        handler.command = 'POST'
        handler.headers = Message()
        handler.headers['Host'] = handler.server.transport.host
        handler.headers['Content-Length'] = '3'
        handler.send = Mock()
        with patch('layers.pool.requests.borrow') as borrow:
            for handler.path in ('/v2/projects/p/sync','/v2/layers/l/sync'):
                handler.rfile = BytesIO(b'{}')
                handler.dispatch()
                handler.send.assert_called_with(400,{'error':'Incomplete request body'})
            borrow.assert_not_called()
