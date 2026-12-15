"""Check the installed API through HTTPS and the production FastCGI request parser."""
import hmac
import json
import os
from pathlib import Path
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

url = os.environ['ONEQGIS_QGIS_SERVER_URL']
key = Path(os.environ['ONEQGIS_QGIS_SERVER_KEY_FILE']).read_bytes().strip()


def check(status, *, age=0, secret=key, tamper=False, method='POST', query='REQUEST=Preview'):
    body = json.dumps(dict(time=int(time.time())-age, query=query, package='YWJj')).encode()
    headers = {'Content-Type': 'application/json'}
    if secret:
        headers['X-OneQGIS-Signature'] = hmac.digest(secret, body, 'sha256').hex()
    if tamper:
        body += b' '
    req = Request(url, data=body if method=='POST' else None, headers=headers, method=method)
    try:
        response = urlopen(req, timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        assert response.status == status, (response.status, status)
        assert 'no-store' in response.headers.get('Cache-Control', '')
        assert b'YWJj' not in response.read()


check(405, method='GET')
check(403, secret=None)
check(403, secret=b'wrong')
check(403, tamper=True)
check(403, age=90)
check(403, age=-90)
check(403, query='REQUEST=Transaction')
check(400)
print('PASS: QGIS Server Plugin authentication, freshness, body integrity, method and package checks')
