"""Read-only routes for the cached AdSieve network sponsor list and stats."""
import community_network
from api import api, get_database, json_response, log_request


@api.route('/community-patterns/network-sponsors', methods=['GET'])
@log_request
def list_network_sponsors():
    """The AdSieve sponsor list as last synced, with whether each sponsor is also a local known sponsor."""
    return json_response(community_network.sponsors_view(get_database()))


@api.route('/community-patterns/network-stats', methods=['GET'])
@log_request
def get_network_stats():
    """The AdSieve network totals as last synced."""
    return json_response(community_network.stats_view(get_database()))
