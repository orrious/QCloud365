"""Example worker. Receives one committed snapshot without database credentials."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer


def export(request):
    if request.get("trigger")=="timeline" and request["entry"]=="snapshot":
        data = request["source"]["data"]
        return dict(at=data["at"],counts={s["id"]:len(s["features"]) for s in data["layers"]})
    if request['api'] != 1 or request['entry'] != 'export' or request['source']['format'] != 'survey-points':
        raise ValueError('Unsupported input')
    features = []
    for row in request['source']['data']:
        if row['deleted']:
            continue
        owner, status, x, y = row['value']
        features.append(dict(type='Feature',id=row['id'],
                             properties=dict(owner=owner,status=status,revision=row['revision']),
                             geometry=dict(type='Point',coordinates=[x,y])))
    return dict(type='FeatureCollection',features=features)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            size = int(self.headers.get('Content-Length','0'))
            if self.path != '/v1/run' or not 0 < size <= 1048576:
                raise ValueError()
            result = export(json.loads(self.rfile.read(size)))
            body = json.dumps(dict(data=result),allow_nan=False).encode()
        except (ValueError, KeyError, TypeError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    HTTPServer(('0.0.0.0',8080),Handler).serve_forever()
