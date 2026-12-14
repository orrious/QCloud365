"""Native routing and HTTP host contract."""
import socket
from threading import Thread
from http.client import HTTPResponse
import unittest
from unittest.mock import patch

import _oneqgis
from service import listener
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


class NativeListenerTest(unittest.TestCase):
    def start(self, transport):
        server = listener('127.0.0.1',0,transport)
        self.address = ('127.0.0.1',server.port)
        self.thread = Thread(target=server.serve_forever)
        self.thread.start()
        self.addCleanup(self.thread.join,3)
        self.addCleanup(server.shutdown)
        return server

    def request(self, request):
        with socket.create_connection(self.address,timeout=3) as client:
            client.sendall(request)
            client.shutdown(socket.SHUT_WR)
            with HTTPResponse(client) as response:
                response.begin()
                return response.status,response.read()

    def test_short_upload_never_borrows_connection(self):
        self.start(Transport())
        with patch('layers.pool.requests.borrow') as borrow:
            for resource in (b'projects',b'layers'):
                status,data = self.request(b'POST /v2/'+resource+b'/p/sync HTTP/1.1\r\n'
                    b'Host: 127.0.0.1:8765\r\nContent-Length: 3\r\n\r\n{}')
                self.assertEqual(status,400)
                self.assertIn(b'Incomplete request body',data)
            borrow.assert_not_called()

    def test_proxy_requires_exact_host_and_https(self):
        self.start(Transport('https://GIS.example:443/'))
        head = b'GET /timeline HTTP/1.1\r\nHost: gis.example\r\n'
        self.assertEqual(self.request(head+b'\r\n')[0],403)
        head += b'X-Forwarded-Proto: https\r\n'
        self.assertEqual(self.request(head+b'\r\n')[0],200)
        self.assertEqual(self.request(head+b'Host: another.example\r\n\r\n')[0],403)
        self.assertEqual(self.request(head+b'X-Forwarded-Proto: http\r\n\r\n')[0],403)

    def test_idle_request_does_not_block_accept_or_shutdown(self):
        server = self.start(Transport())
        with socket.create_connection(self.address,timeout=3) as idle:
            idle.sendall(b'GET /timeline ')
            status,body = self.request(b'GET /timeline HTTP/1.1\r\nHost: 127.0.0.1:8765\r\n\r\n')
            self.assertEqual(status,200)
            self.assertIn(b'Timeline',body)
            server.shutdown()
            self.thread.join(3)
            self.assertFalse(self.thread.is_alive())

    def test_invalid_framing_rejected_by_listener(self):
        self.start(Transport())
        for fields in (b'Content-Length: 1\r\nContent-Length: 1',b'Transfer-Encoding: chunked',
                       b'Content-Length: 65537'):
            status,_ = self.request(b'POST /sync HTTP/1.1\r\nHost: 127.0.0.1:8765\r\n'+fields+b'\r\n\r\n')
            self.assertEqual(status,400)
