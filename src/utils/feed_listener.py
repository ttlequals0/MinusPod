"""Feed-only listener: a second TCP port that serves just the public podcast-feed paths."""
from flask import has_request_context, request

FEED_LISTENER_KEY = 'minuspod.feed_listener'
CULVERT_KEY = 'minuspod.culvert'


class FeedListenerMiddleware:
    """Outermost WSGI layer: flag requests that arrived on the feed port."""

    def __init__(self, wsgi_app, feed_port):
        self.wsgi_app = wsgi_app
        self.feed_port = feed_port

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
        environ[FEED_LISTENER_KEY] = (
            environ.get(CULVERT_KEY) is True or self._local_port(environ) == self.feed_port)
        return self.wsgi_app(environ, start_response)


def is_feed_listener_request():
    """True when the current Flask request arrived on the feed-only port."""
    return has_request_context() and bool(request.environ.get(FEED_LISTENER_KEY))


def is_culvert_request():
    """True when the current Flask request arrived through the Culvert relay."""
    return has_request_context() and request.environ.get(CULVERT_KEY) is True
