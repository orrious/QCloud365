"""Test adapter to the native replay binary. No server implementation lives here."""
import json
import os
from pathlib import Path
import subprocess

BINARY = Path(__file__).resolve().parents[1]/'oneqgis-server'


def unit(op, raw=False, public_url=None, **args):
    env = dict(os.environ, PUBLIC_URL=public_url or 'http://127.0.0.1:8765', TLS_CERT='', TLS_KEY='')
    p = subprocess.run([BINARY,'--unit'],input=json.dumps(dict(op=op,**args)).encode(),
                       capture_output=True,env=env,timeout=10)
    if p.returncode:
        raise ValueError(p.stderr.decode())
    return p.stdout if raw else json.loads(p.stdout)
