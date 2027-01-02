"""The exact link shapes the renderer writes for a feed: the one definition of what is a server link."""
import functools
import re

from database.podcasts import RECENTS_SLUG

# No link the renderer writes is longer; a longer one is publisher text and is never scanned further.
MAX_LINK = 2048
ID = r'[^/?#"\'<>&\s]+'
KEY_QUERY = r'(?:\?key=(?:[0-9a-f]{16}\.)?[0-9a-f]{64})?'


@functools.cache
def server_link_re(slug: str) -> re.Pattern:
    """The exact paths the renderer writes for a feed, after the base address: episode, transcript, chapters, artwork, cover.

    The recents feed lists episodes of every feed, so its episode paths take any slug.
    """
    own = ID if slug == RECENTS_SLUG else re.escape(slug)
    return re.compile(
        rf'episodes/{own}/{ID}(?:-v\d+)?\.mp3{KEY_QUERY}'
        rf'|episodes/{own}/{ID}\.vtt{KEY_QUERY}'
        rf'|episodes/{own}/{ID}/chapters\.json{KEY_QUERY}'
        rf'|episodes/{own}/{ID}/artwork{KEY_QUERY}'
        rf'|{re.escape(slug)}/cover-minuspod(?:-[0-9a-f]{{8}})?(?:-[0-9a-f]{{64}})?\.jpg{KEY_QUERY}')


def is_server_link(url: str, prefix: str, slug: str) -> bool:
    """True for a link that is exactly one of the shapes the renderer writes for this feed under this base."""
    return len(url) <= MAX_LINK and url.startswith(prefix) and server_link_re(slug).fullmatch(url[len(prefix):]) is not None
