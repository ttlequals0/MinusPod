"""Scope gate shared by the text and audio matchers."""

PATTERN_SCOPES = ("global", "network", "platform", "podcast")


def pattern_passes_scope(scope, pattern_network_id, pattern_podcast_id, *,
                         podcast_id, network_id, pattern_platform=None, platform=None):
    """True when a pattern's scope applies to this podcast."""
    if scope == 'platform':
        # A feed with no platform matches no platform pattern.
        if not (platform and pattern_platform == platform):
            return False
    elif scope == 'network':
        if not (network_id and pattern_network_id == network_id):
            return False
    elif scope == 'podcast':
        if not (podcast_id and pattern_podcast_id == podcast_id):
            return False
    elif scope != 'global':
        return False
    return True


def network_for_network_scope(db, pattern):
    """The network a pattern takes on moving to network scope: its own when set at network scope, else its feed's."""
    own = pattern.get('network_id') or None
    if pattern.get('scope') == 'network' and own:
        return own
    feed = db.get_effective_network_id(pattern['podcast_id']) if pattern.get('podcast_id') else None
    return feed or own
