def serverClassFactory(serverIface):
    from .plugin import OneQgisServer
    return OneQgisServer(serverIface)
