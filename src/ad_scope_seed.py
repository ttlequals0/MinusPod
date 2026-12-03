"""Built-in network and DAI platform lists. Read only to seed the ad_scope tables."""

# Bump when a list below changes so existing databases seed again; tests/unit/test_ad_scope_lists.py pins the data hash.
SEED_VERSION = 1

# Built-in DAI platforms and their feed signatures; seed data for ad_scope_platforms.
SEED_PLATFORMS = {
    'megaphone': [
        'megaphone.fm',
        'megaphone.co',
        'traffic.megaphone.fm',
        'cdn.megaphone.fm'
    ],
    'acast': [
        'acast.com',
        'shows.acast.com',
        'open.acast.com'
    ],
    'art19': [
        'art19.com',
        'rss.art19.com',
        'content.art19.com'
    ],
    'omny': [
        'omny.fm',
        'omnycontent.com',
        'omnyfm.com'
    ],
    'simplecast': [
        'simplecast.com',
        'cdn.simplecast.com'
    ],
    'spreaker': [
        'spreaker.com',
        'www.spreaker.com'
    ],
    'podbean': [
        'podbean.com',
        'www.podbean.com'
    ],
    'anchor': [
        'anchor.fm',
        'd3t3ozftmdmh3i.cloudfront.net'  # Anchor CDN
    ],
    'spotify': [
        'spotify.com',
        'spotifyanchor-web.app.link'
    ],
    'triton': [
        'tritondigital.com',
        'tdsdk.com'
    ]
}

# Display names that title-casing the id gets wrong; every other built-in uses the title-cased id.
SEED_DISPLAY_NAMES = {
    'art19': 'ART19', 'twit': 'TWiT', 'relay_fm': 'Relay FM', 'npr': 'NPR', 'nyt': 'NYT', 'iheart': 'iHeart',
}

# Built-in podcast networks and their identifiers; seed data for ad_scope_networks.
SEED_NETWORKS = {
    'twit': ['twit.tv', 'twit.am', 'twit network'],
    'relay_fm': ['relay.fm', 'relay fm'],
    'gimlet': ['gimlet', 'gimletmedia'],
    'the_ringer': ['theringer.com', 'ringer podcast network'],
    'wondery': ['wondery.com', 'wondery'],
    'npr': ['npr.org', 'national public radio'],
    'nyt': ['nytimes.com', 'new york times'],
    'parcast': ['parcast.com', 'parcast network'],
    'pushkin': ['pushkin.fm', 'pushkin industries'],
    'crooked_media': ['crooked.com', 'crooked media'],
    'earwolf': ['earwolf.com', 'earwolf'],
    'maximum_fun': ['maximumfun.org', 'maximum fun'],
    'radiotopia': ['radiotopia.fm', 'radiotopia'],
    'vox': ['vox.com', 'vox media podcast network'],
    'slate': ['slate.com', 'slate podcasts'],
    'iheart': ['iheart.com', 'iheartradio', 'iheartpodcast'],
}
