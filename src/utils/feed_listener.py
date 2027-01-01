"""Feed-only listener: a second TCP port that serves just the public podcast-feed paths."""
from flask import has_request_context, request

FEED_LISTENER_KEY = 'minuspod.feed_listener'
CULVERT_KEY = 'minuspod.culvert'
CLIENT_PORT_KEY = 'minuspod.client_port'


class FeedListenerMiddleware:
    """Outermost WSGI layer: flag requests that arrived on the feed port or the client port."""

    def __init__(self, wsgi_app, feed_port, client_port=None):
        self.wsgi_app = wsgi_app
        self.feed_port = feed_port
        self.client_port = client_port

    def _local_port(self, environ):
        sock = environ.get('gunicorn.socket')
        if sock is not None:
            try:
                name = sock.getsockname()
            except OSError:
                name = None
            if isinstance(name, tuple) and len(name) >= 2:
                return name[1]
            if name is not None:
                return None
        try:
            return int(environ.get('SERVER_PORT'))
        except (TypeError, ValueError):
            return None

    def __call__(self, environ, start_response):
        # A Culvert dispatch is always a feed-listener request, whatever port the process has.
        culvert = environ.get(CULVERT_KEY) is True
        port = self._local_port(environ)
        environ[FEED_LISTENER_KEY] = culvert or (self.feed_port is not None and port == self.feed_port)
        environ[CLIENT_PORT_KEY] = (not culvert and self.client_port is not None and port == self.client_port)
        return self.wsgi_app(environ, start_response)


def is_feed_listener_request():
    """True when the current Flask request arrived on the feed-only port."""
    return has_request_context() and bool(request.environ.get(FEED_LISTENER_KEY))


def is_client_port_request():
    """True when the current Flask request arrived on the client port."""
    return has_request_context() and bool(request.environ.get(CLIENT_PORT_KEY))


def is_culvert_request():
    """True when the current Flask request arrived through the Culvert relay."""
    return has_request_context() and request.environ.get(CULVERT_KEY) is True
