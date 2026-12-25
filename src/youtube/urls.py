"""Parse YouTube playlist, channel, handle and video URLs into a source identity."""
import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlparse

Kind = Literal['playlist', 'channel', 'handle', 'user', 'custom', 'video', 'oneoff']
_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be'}
_PLAYLIST_ID = re.compile(r'^(PL|UU|UULF|UUSH|UULV|OLAK5uy_|RD|FL)[A-Za-z0-9_-]{10,}$')
_CHANNEL_ID = re.compile(r'^UC[A-Za-z0-9_-]{22}$')
VIDEO_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
_NAME = re.compile(r'^[A-Za-z0-9._-]{2,64}$')
_RESERVED = {'watch', 'feed', 'results', 'playlist', 'channel', 'shorts', 'embed', 'live', 'c', 'user', 'about'}


@dataclass(frozen=True)
class Source:
    kind: Kind
    id: str


def parse(text: str, *, ignore_playlist: bool = False) -> Source | None:
    text = (text or '').strip()
    if not text:
        return None
    if _CHANNEL_ID.match(text):
        return Source('channel', text)
    if _PLAYLIST_ID.match(text):
        return Source('playlist', text)
    if text.startswith('@') and _NAME.match(text[1:]):
        return Source('handle', text[1:])
    try:
        parsed = urlparse(text if '://' in text else f'https://{text}')
    except ValueError:
        return None
    host = (parsed.hostname or '').lower()
    if parsed.scheme not in ('https', 'http') or host not in _HOSTS:
        return None
    if host == 'youtu.be':
        short_id = parsed.path.strip('/')
        return Source('video', short_id) if VIDEO_ID.match(short_id) else None
    query = parse_qs(parsed.query)
    listed = query.get('list', [''])[0]
    if listed and not ignore_playlist and _PLAYLIST_ID.fullmatch(listed):
        return Source('playlist', listed)
    if listed and not ignore_playlist and parsed.path.strip('/') != 'watch':
        return None
    parts = [p for p in parsed.path.split('/') if p]
    if not parts:
        return None
    head = parts[0]
    if head == 'watch' and len(parts) == 1:
        watched = query.get('v', [''])[0]
        return Source('video', watched) if VIDEO_ID.fullmatch(watched) else None
    if head in ('live', 'shorts') and len(parts) == 2 and VIDEO_ID.fullmatch(parts[1]):
        return Source('video', parts[1])
    if head == 'channel' and len(parts) > 1 and _CHANNEL_ID.match(parts[1]):
        return Source('channel', parts[1])
    if head.startswith('@') and _NAME.match(head[1:]):
        return Source('handle', head[1:])
    if head in ('c', 'user') and len(parts) > 1 and _NAME.match(parts[1]):
        return Source('custom' if head == 'c' else 'user', parts[1])
    if head not in _RESERVED and len(parts) == 1 and _NAME.match(head):
        return Source('custom', head)
    return None


def video_id_of(text: str) -> str | None:
    """Video id from a single-video link; a watch link carrying a playlist still names its video."""
    source = parse(text, ignore_playlist=True)
    return source.id if source and source.kind == 'video' else None


def canonical_source_url(kind: str, source_id: str) -> str:
    return f'youtube://{kind}/{source_id}'


def source_url(source: Source) -> str:
    if source.kind == 'playlist':
        return f'https://www.youtube.com/playlist?list={source.id}'
    if source.kind == 'channel':
        return f'https://www.youtube.com/channel/{source.id}'
    if source.kind == 'handle':
        return f'https://www.youtube.com/@{source.id}'
    if source.kind == 'video':
        return watch_url(source.id)
    if source.kind == 'oneoff':
        return 'https://www.youtube.com/'
    return f'https://www.youtube.com/{"user" if source.kind == "user" else "c"}/{source.id}'


def watch_url(video_id: str) -> str:
    return f'https://www.youtube.com/watch?v={video_id}'


def thumbnail_url(video_id: str) -> str:
    """The video's always-present standard thumbnail, for rows stored without one."""
    return f'https://i.ytimg.com/vi/{video_id}/hqdefault.jpg'


def channel_playlists(channel_id: str, include_shorts: bool) -> list[str]:
    """Candidate upload playlists in listing order; long-form uploads and past live streams are separate."""
    tail = channel_id[2:]
    return ['UU' + tail] if include_shorts else ['UULF' + tail, 'UULV' + tail]
