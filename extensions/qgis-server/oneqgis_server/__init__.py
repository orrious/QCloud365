def serverClassFactory(serverIface):
    # Do not install the bundled gateway's global filters on a shared host.
    from .api import ServerPlugin
    return ServerPlugin(serverIface)
