"""WebSocket client for container tests."""
import json
import socket
from wsproto import WSConnection, ConnectionType
from wsproto.events import Request, AcceptConnection, TextMessage, CloseConnection, Ping

class Peer:
    def __init__(self,token,**scope):
        self.sock = socket.create_connection(('127.0.0.1',8765),timeout=4)
        self.ws = WSConnection(ConnectionType.CLIENT)
        self.send(Request(host='127.0.0.1:8765',target='/v2/events'))
        self.events = self.read()
        assert isinstance(next(self.events),AcceptConnection)
        self.send(TextMessage(data=json.dumps(dict(scope,token=token))))

    def send(self,event):
        self.sock.sendall(self.ws.send(event))

    def read(self):
        while True:
            data = self.sock.recv(4096)
            assert data,'socket closed unexpectedly'
            self.ws.receive_data(data)
            for event in self.ws.events():
                if isinstance(event,Ping):
                    self.send(event.response())
                else:
                    yield event

    def expect(self,kind,**fields):
        event = next(self.events)
        assert isinstance(event,TextMessage),event
        assert json.loads(event.data)==dict(fields,type=kind),event

    def close(self):
        self.send(CloseConnection(code=1000))
        assert isinstance(next(self.events),CloseConnection)
        self.sock.close()
