"""Client routes for finding shows: the directory search and the YouTube source search."""
import re

from flask import request

from api import get_database, json_response
from api.podcast_search import DirectorySearchError, directory_search_response
from api.youtube import youtube_search_response
from client_api import client
from client_api.auth import client_error
from client_api.charts import DEFAULT_COUNTRY, InvalidCategory, top_shows
from client_api.limits import search_limit
from client_api.preview import previews

CATEGORY_RE = re.compile(r'[A-Za-z0-9 _&-]{1,40}')
COUNTRY_RE = re.compile(r'[A-Za-z]{2}')
MAX_CHART_LIMIT = 100


@client.route('/podcast-search', methods=['GET'])
@search_limit
def client_podcast_search():
    return directory_search_response(request.args.get('q', ''), client_error)


@client.route('/youtube/search', methods=['GET'])
@search_limit
def client_youtube_search():
    return youtube_search_response(request.args.get('q', ''), client_error, detail=False)


@client.route('/podcast-search/top', methods=['GET'])
@search_limit
def client_top_podcasts():
    category = request.args.get('category')
    country = request.args.get('country', DEFAULT_COUNTRY)
    limit = request.args.get('limit', '50')
    if category is not None and CATEGORY_RE.fullmatch(category) is None:
        return client_error('category is not valid', 400)
    if COUNTRY_RE.fullmatch(country) is None:
        return client_error('country must be two letters', 400)
    if not (limit.isdecimal() and 1 <= int(limit) <= MAX_CHART_LIMIT):
        return client_error(f'limit must be a whole number from 1 to {MAX_CHART_LIMIT}', 400)
    try:
        rows = top_shows(category or None, country.lower())[:int(limit)]
    except InvalidCategory:
        return client_error('category is not valid for the configured provider', 400)
    except DirectorySearchError as exc:
        return client_error(str(exc), exc.status)
    return json_response({'shows': previews(get_database(), rows)})
