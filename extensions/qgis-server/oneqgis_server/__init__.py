def serverClassFactory(serverIface):
    from .api import ServerPlugin
    return ServerPlugin(serverIface)
