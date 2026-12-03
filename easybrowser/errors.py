class EasyBrowserError(Exception):
    """Base exception for lifecycle, navigation, and protocol failures."""


class BrowserNotFoundError(EasyBrowserError):
    pass


class BrowserClosedError(EasyBrowserError):
    pass


class NavigationError(EasyBrowserError):
    pass


class JavaScriptError(EasyBrowserError):
    pass


class ProtocolError(EasyBrowserError):
    def __init__(self, method: str, error: dict):
        self.method = method
        self.code = error.get("code")
        super().__init__(f"{method}: {error.get('message', 'protocol error')} ({self.code})")
