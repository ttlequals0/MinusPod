"""The client API: device-token routes under /api/v1/client."""
from flask import Blueprint

client = Blueprint('client', __name__, url_prefix='/api/v1/client')

from client_api import auth, discovery, episodes, events, library, listening, prepare, preview, profile_data, resolve, routes, search, share, statistics  # noqa: E402,F401  (register the hook and the routes)
