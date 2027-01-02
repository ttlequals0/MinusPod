"""Client routes for finding shows: the directory search and the YouTube source search."""
from flask import request

from api.podcast_search import directory_search_response
from api.youtube import youtube_search_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import search_limit


@client.route('/podcast-search', methods=['GET'])
@search_limit
def client_podcast_search():
    return directory_search_response(request.args.get('q', ''), client_error)


@client.route('/youtube/search', methods=['GET'])
@search_limit
def client_youtube_search():
    return youtube_search_response(request.args.get('q', ''), client_error, detail=False)
