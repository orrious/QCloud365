"""Use a configured origin, never infer one from forwarded client input."""
import os
import re
import ssl
from urllib.parse import urlsplit

LOCAL = 'http://127.0.0.1:8765'


def origin(value):
    value = value.removesuffix('/')
    if value == LOCAL:
        return value
    if not re.fullmatch(r'https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?', value):
        raise ValueError('PUBLIC_URL must be an HTTPS origin without credentials, path or query')
    url = urlsplit(value)
    if not url.hostname or url.port == 0:
        raise ValueError('Invalid HTTPS origin')
    return 'https://' + url.hostname + (f':{url.port}' if url.port not in (None,443) else '')


class Transport:
    def __init__(self, public_url=LOCAL, cert='', key=''):
        self.origin = origin(public_url)
        self.host = urlsplit(self.origin).netloc
        if bool(cert) != bool(key) or (cert and self.origin == LOCAL):
            raise ValueError('Direct TLS requires an HTTPS PUBLIC_URL, certificate and private key')
        self.proxy = self.origin != LOCAL and not cert
        self.cert, self.key = cert, key

    @classmethod
    def environment(cls):
        return cls(os.getenv('PUBLIC_URL', LOCAL), os.getenv('TLS_CERT',''), os.getenv('TLS_KEY',''))

if __name__ == '__main__':
    # Check the local listener, even when the configured origin resolves elsewhere.
    from http.client import HTTPConnection
    endpoint = Transport.environment()
    client = HTTPConnection('127.0.0.1', 8765, timeout=2)
    client.connect()
    if endpoint.cert:
        check = ssl.create_default_context(cafile=os.environ['TLS_CERT'])
        check.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        client.sock = check.wrap_socket(client.sock, server_hostname=urlsplit(endpoint.origin).hostname)
    headers = {'Host': endpoint.host}
    if endpoint.proxy:
        headers['X-Forwarded-Proto'] = 'https'
    client.request('GET', '/ready', headers=headers)
    if client.getresponse().status != 200:
        raise SystemExit(1)
