"""Audiobookshelf client: stubbed transport, URL rules, request shapes, never raising."""
import json
import socket
from unittest.mock import patch

import pytest
import requests

import audiobookshelf_client as ac
from utils.sync_http import normalize_server_url

BASE = 'https://abs.example.com'
TOKEN = 'example-token-value'


class FakeResp:
    def __init__(self, status=200, body=b'{}'):
        self.status_code = status
        self._body = body
        self.headers = {}
        self.raw = None

    def iter_content(self, chunk_size=65536):
        yield self._body

    def close(self):
        pass


def _body(obj):
    return json.dumps(obj).encode()


@pytest.fixture
def transport():
    with patch('utils.sync_http.safe_get') as get, patch('utils.sync_http.safe_post') as post, \
            patch('utils.sync_http.safe_patch') as patch_, patch('utils.sync_http.safe_delete') as delete:
        for mock in (get, post, patch_, delete):
            mock.return_value = FakeResp()
        yield {'GET': get, 'POST': post, 'PATCH': patch_, 'DELETE': delete}


def _addrinfo(*addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (a, 80)) for a in addresses]


@pytest.mark.parametrize('url', ['https://abs.example.com', 'https://abs.example.com:13378/base',
                                 'http://localhost:13378', 'http://127.0.0.1', 'http://192.168.1.5:13378',
                                 'http://[::1]:80'])
def test_url_accepts(url):
    assert ac.valid_server_url(url) is None


@pytest.mark.parametrize('url', ['http://8.8.8.8', 'http://169.254.169.254', 'http://224.0.0.1', 'http://240.0.0.1',
                                 'http://0.0.0.0', 'https://u:p@abs.example.com', 'ftp://abs.example.com',
                                 'https://abs.example.com?a=1', 'https://abs.example.com#f', '', 'https://'])
def test_url_refuses(url):
    assert ac.valid_server_url(url)


def test_http_hostname_resolving_only_to_private_addresses_is_accepted():
    with patch('utils.url.resolve_and_check', return_value=_addrinfo('192.168.1.9', '10.0.0.2')):
        assert ac.valid_server_url('http://abs.lan:13378') is None


@pytest.mark.parametrize('addresses', [('8.8.8.8',), ('192.168.1.9', '8.8.8.8'), ('224.0.0.1',)])
def test_http_hostname_resolving_to_any_public_or_multicast_address_is_refused(addresses):
    with patch('utils.url.resolve_and_check', return_value=_addrinfo(*addresses)):
        assert ac.valid_server_url('http://abs.example.com') == ac.HTTP_REASON


def test_http_hostname_resolving_to_metadata_address_is_refused():
    from utils.url import SSRFError
    with patch('utils.url.resolve_and_check', side_effect=SSRFError('Blocked cloud metadata IP')):
        assert ac.valid_server_url('http://abs.example.com') == ac.HTTP_REASON


def test_http_hostname_that_does_not_resolve_is_refused_with_its_own_reason():
    with patch('utils.url.resolve_and_check', side_effect=socket.gaierror(socket.EAI_NONAME, 'x')):
        assert 'resolve' in ac.valid_server_url('http://nowhere.invalid')


def test_resolve_false_skips_the_lookup():
    with patch('utils.url.resolve_and_check') as lookup:
        assert ac.valid_server_url('http://abs.lan', resolve=False) is None
    lookup.assert_not_called()


def test_invalid_url_makes_no_request(transport):
    r = ac.list_podcast_libraries('http://8.8.8.8', TOKEN)
    assert r.kind == 'invalid_url' and not r.ok
    assert not any(m.called for m in transport.values())


def test_token_is_in_the_header_never_the_url_and_redirects_are_off(transport):
    ac.list_podcast_libraries(BASE, TOKEN)
    call = transport['GET'].call_args
    assert call.args[0] == f'{BASE}/api/libraries'
    assert TOKEN not in call.args[0]
    assert call.kwargs['headers']['Authorization'] == f'Bearer {TOKEN}'
    assert call.kwargs['max_redirects'] == 0 and call.kwargs['deadline'] is not None


@pytest.mark.parametrize('status,kind', [(200, 'ok'), (401, 'auth'), (403, 'auth'), (400, 'bad_request'),
                                         (404, 'not_found'), (301, 'redirect'), (500, 'retry'), (503, 'retry')])
def test_status_kinds(transport, status, kind):
    transport['GET'].return_value = FakeResp(status, _body({'libraries': []}))
    r = ac.list_podcast_libraries(BASE, TOKEN)
    assert r.kind == kind and r.status == status and r.ok == (kind == 'ok')


def test_auth_failure_tells_the_operator_the_token_needs_an_admin_user(transport):
    transport['GET'].return_value = FakeResp(403)
    r = ac.list_podcast_libraries(BASE, TOKEN)
    assert r.kind == 'auth' and 'admin' in r.detail and TOKEN not in r.detail


def test_connection_error_and_timeout_are_retry_without_leaking(transport):
    transport['GET'].side_effect = requests.ConnectionError(f'boom {TOKEN}')
    r = ac.list_podcast_libraries(BASE, TOKEN)
    assert r.kind == 'retry' and r.status is None and TOKEN not in r.detail
    transport['POST'].side_effect = requests.Timeout()
    assert ac.download_episodes(BASE, TOKEN, 'li_1', [{}]).kind == 'retry'


def test_followed_redirect_error_is_redirect(transport):
    transport['GET'].side_effect = requests.TooManyRedirects('Exceeded 0 redirects')
    assert ac.list_podcast_libraries(BASE, TOKEN).kind == 'redirect'


def test_non_json_200_is_ok_with_empty_data(transport):
    transport['GET'].return_value = FakeResp(200, b'<html>')
    r = ac.list_podcast_libraries(BASE, TOKEN)
    assert r.ok and r.data == []


def test_libraries_keep_podcast_libraries_with_their_folders(transport):
    transport['GET'].return_value = FakeResp(200, _body({'libraries': [
        {'id': 'lib_p', 'name': 'Podcasts', 'mediaType': 'podcast',
         'folders': [{'id': 'fol_1', 'fullPath': '/podcasts'}, {'nope': 1}]},
        {'id': 'lib_b', 'name': 'Books', 'mediaType': 'book', 'folders': []}, 'junk']}))
    r = ac.list_podcast_libraries(BASE, TOKEN)
    assert r.data == [{'id': 'lib_p', 'name': 'Podcasts', 'folders': [{'id': 'fol_1', 'path': '/podcasts'}]}]


def test_library_feed_urls_and_matching_ignore_trailing_slash_and_key(transport):
    transport['GET'].return_value = FakeResp(200, _body({'results': [
        {'id': 'li_other', 'media': {'metadata': {'feedUrl': 'https://pods.example.com/other'}}},
        {'id': 'li_1', 'media': {'metadata': {'feedUrl': 'https://Pods.Example.com/example-podcast/?key=old'}}},
        {'id': 'li_2', 'media': {'metadata': {}}}, 'junk']}))
    r = ac.list_library_feed_urls(BASE, TOKEN, 'lib_p')
    assert transport['GET'].call_args.args[0] == f'{BASE}/api/libraries/lib_p/items?limit=0'
    assert [i['id'] for i in r.data] == ['li_other', 'li_1']
    assert ac.item_id_for_feed_url(r.data, 'https://pods.example.com/example-podcast?key=new') == 'li_1'
    assert ac.item_id_for_feed_url(r.data, 'https://pods.example.com/missing') is None


def test_create_podcast_request_shape_and_auto_download_on(transport):
    transport['POST'].return_value = FakeResp(200, _body({'id': 'li_new'}))
    meta = {'title': 'Example Podcast', 'feedUrl': 'https://pods.example.com/example-podcast'}
    r = ac.create_podcast(BASE, TOKEN, 'lib_p', 'fol_1', '/podcasts/Example Podcast', meta, 25)
    assert r.ok and r.data == 'li_new'
    assert transport['POST'].call_args.args[0] == f'{BASE}/api/podcasts'
    body = json.loads(transport['POST'].call_args.kwargs['data'])
    assert body['libraryId'] == 'lib_p' and body['folderId'] == 'fol_1' and body['path'] == '/podcasts/Example Podcast'
    assert body['media']['metadata'] == meta
    assert body['media']['autoDownloadEpisodes'] is True and body['media']['maxEpisodesToKeep'] == 25


def test_create_podcast_without_an_id_is_a_failure(transport):
    transport['POST'].return_value = FakeResp(200, _body({}))
    assert not ac.create_podcast(BASE, TOKEN, 'l', 'f', '/p/x', {}).ok


def test_item_episode_urls_use_the_expanded_item(transport):
    transport['GET'].return_value = FakeResp(200, _body({'media': {'episodes': [
        {'enclosure': {'url': 'https://pods.example.com/episodes/example-podcast/a1b2c3d4e5f6.mp3'}},
        {'enclosure': None}, {'title': 'no enclosure'}]}}))
    r = ac.get_item_episode_urls(BASE, TOKEN, 'li_1')
    assert r.data == ['https://pods.example.com/episodes/example-podcast/a1b2c3d4e5f6.mp3']
    assert transport['GET'].call_args.args[0] == f'{BASE}/api/items/li_1?expanded=1'


def test_queued_downloads_skip_finished_and_failed(transport):
    transport['GET'].return_value = FakeResp(200, _body({'downloads': [
        {'url': 'https://x/queued', 'isFinished': False, 'failed': False},
        {'url': 'https://x/done', 'isFinished': True, 'failed': False},
        {'url': 'https://x/failed', 'isFinished': False, 'failed': True}]}))
    assert ac.get_queued_download_urls(BASE, TOKEN, 'li_1').data == ['https://x/queued']
    assert transport['GET'].call_args.args[0] == f'{BASE}/api/podcasts/li_1/downloads'


def test_download_episodes_posts_the_array(transport):
    payload = [{'title': 'One', 'enclosure': {'url': 'https://x/1.mp3', 'type': 'audio/mpeg', 'length': '5'}}]
    assert ac.download_episodes(BASE, TOKEN, 'li_1', payload).ok
    assert transport['POST'].call_args.args[0] == f'{BASE}/api/podcasts/li_1/download-episodes'
    assert json.loads(transport['POST'].call_args.kwargs['data']) == payload


def test_update_feed_url_patches_media_metadata(transport):
    assert ac.update_feed_url(BASE, TOKEN, 'li_1', 'https://pods.example.com/example-podcast?key=k').ok
    assert transport['PATCH'].call_args.args[0] == f'{BASE}/api/items/li_1/media'
    assert json.loads(transport['PATCH'].call_args.kwargs['data']) == {
        'metadata': {'feedUrl': 'https://pods.example.com/example-podcast?key=k'}}


@pytest.mark.parametrize('limit', [25, 0])
def test_update_max_episodes_patches_the_media_number(transport, limit):
    assert ac.update_max_episodes(BASE, TOKEN, 'li_1', limit).ok
    assert transport['PATCH'].call_args.args[0] == f'{BASE}/api/items/li_1/media'
    assert json.loads(transport['PATCH'].call_args.kwargs['data']) == {'maxEpisodesToKeep': limit}


def test_delete_item_never_asks_for_a_hard_delete(transport):
    assert ac.delete_item(BASE, TOKEN, 'li_1').ok
    assert transport['DELETE'].call_args.args[0] == f'{BASE}/api/items/li_1'
    assert 'hard' not in transport['DELETE'].call_args.args[0]


def _podcast_body(**over):
    episode = {'id': 'ep_1', 'title': 'One', 'publishedAt': 1700000000000, 'audioFile': {'metadata': {'path': '/p/1.mp3'}},
               'enclosure': {'url': 'https://x/1.mp3'}}
    body = {'id': 'li_1', 'media': {'maxEpisodesToKeep': 25, 'episodes': [episode]}, 'episodeDownloadsQueued': []}
    return {**body, **over}


def _media(limit=25, **over):
    episode = _podcast_body()['media']['episodes'][0]
    return {'media': {'maxEpisodesToKeep': limit, 'episodes': [{**episode, **over}]}}


def test_podcast_for_trim_reads_the_item_with_its_downloads(transport):
    transport['GET'].return_value = FakeResp(200, _body(_podcast_body()))
    r = ac.get_podcast_for_trim(BASE, TOKEN, 'li_1')
    assert r.data == {'limit': 25, 'downloading': False, 'episodes': [
        {'id': 'ep_1', 'title': 'One', 'published_at': 1700000000000, 'url': 'https://x/1.mp3'}]}
    assert transport['GET'].call_args.args[0] == f'{BASE}/api/items/li_1?expanded=1&include=downloads'


@pytest.mark.parametrize('downloads', [{'episodeDownloadsQueued': [{'id': 'd'}]}, {'episodesDownloading': [{'id': 'd'}]}])
def test_podcast_for_trim_reports_queued_and_running_downloads(transport, downloads):
    transport['GET'].return_value = FakeResp(200, _body(_podcast_body(**downloads)))
    assert ac.get_podcast_for_trim(BASE, TOKEN, 'li_1').data['downloading'] is True


def test_podcast_for_trim_accepts_no_limit_no_date_and_no_enclosure(transport):
    transport['GET'].return_value = FakeResp(200, _body(_podcast_body(**_media(None, publishedAt=None, enclosure=None))))
    r = ac.get_podcast_for_trim(BASE, TOKEN, 'li_1')
    assert r.data['limit'] == 0 and r.data['episodes'][0]['published_at'] is None and r.data['episodes'][0]['url'] == ''


@pytest.mark.parametrize('body', [
    None, [], {}, _podcast_body(id='li_2'), _podcast_body(media=None), _podcast_body(media={'episodes': []}),
    _podcast_body(media={'maxEpisodesToKeep': 5}), _podcast_body(**_media('25')), _podcast_body(**_media(-1)),
    _podcast_body(**_media(True)), _podcast_body(episodeDownloadsQueued=None), _podcast_body(episodesDownloading={}),
    _podcast_body(**_media(id=None)), _podcast_body(**_media(id='')), _podcast_body(**_media(publishedAt='2026-01-01')),
    _podcast_body(**_media(audioFile={'metadata': {'path': ' '}})),
    _podcast_body(**_media(audioFile=None)), _podcast_body(**_media(audioFile={'metadata': {}})),
    _podcast_body(media={'maxEpisodesToKeep': 5, 'episodes': ['x']}),
    _podcast_body(media={'maxEpisodesToKeep': 5, 'episodes': [{'id': 'ep_1', 'audioFile': {'metadata': {'path': '/p'}}}]}),
])
def test_podcast_for_trim_refuses_a_malformed_answer(transport, body):
    transport['GET'].return_value = FakeResp(200, _body(body))
    r = ac.get_podcast_for_trim(BASE, TOKEN, 'li_1')
    assert not r.ok and r.kind == 'malformed' and r.data is None


def test_podcast_for_trim_refuses_a_cut_off_body_and_passes_errors_on(transport):
    transport['GET'].return_value = FakeResp(200, _body(_podcast_body())[:-10])
    assert ac.get_podcast_for_trim(BASE, TOKEN, 'li_1').kind == 'malformed'
    transport['GET'].return_value = FakeResp(404)
    assert ac.get_podcast_for_trim(BASE, TOKEN, 'li_1').kind == 'not_found'


def test_delete_episode_removes_the_file_too(transport):
    assert ac.delete_episode(BASE, TOKEN, 'li/1', 'ep/1').ok
    assert transport['DELETE'].call_args.args[0] == f'{BASE}/api/podcasts/li%2F1/episode/ep%2F1?hard=1'


def test_path_segments_are_encoded(transport):
    ac.delete_item(BASE + '/', TOKEN, 'li/../x')
    assert transport['DELETE'].call_args.args[0] == f'{BASE}/api/items/li%2F..%2Fx'


@pytest.mark.parametrize('raw,expected', [
    ('https://Abs.Example.com/', 'https://abs.example.com'),
    ('https://abs.example.com:13378/Base//', 'https://abs.example.com:13378/Base'),
])
def test_normalize_server_url(raw, expected):
    assert normalize_server_url(raw) == expected


def test_feed_url_identity_tolerates_a_bad_port():
    assert ac.feed_url_identity('https://x.example.com:bad/path')


def _me(transport, user_type):
    transport['GET'].side_effect = [FakeResp(200, _body({'libraries': []})), FakeResp(200, _body({'type': user_type}))]


@pytest.mark.parametrize('user_type', ['root', 'admin'])
def test_check_connection_accepts_root_and_admin(transport, user_type):
    _me(transport, user_type)
    r = ac.check_connection(BASE, TOKEN)
    assert r.ok and r.data == 0
    assert transport['GET'].call_args.args[0] == f'{BASE}/api/me'


@pytest.mark.parametrize('user_type', ['user', 'guest'])
def test_check_connection_refuses_a_non_admin_user(transport, user_type):
    _me(transport, user_type)
    r = ac.check_connection(BASE, TOKEN)
    assert not r.ok and r.kind == 'auth' and 'admin' in r.detail and r.status == 200


def test_check_connection_does_not_ask_for_the_user_when_the_library_list_fails(transport):
    transport['GET'].return_value = FakeResp(401)
    assert ac.check_connection(BASE, TOKEN).kind == 'auth'
    assert transport['GET'].call_count == 1


def test_check_connection_tolerates_an_unreadable_me_answer(transport):
    transport['GET'].side_effect = [FakeResp(200, _body({'libraries': []})), FakeResp(500)]
    assert ac.check_connection(BASE, TOKEN).ok
    transport['GET'].side_effect = [FakeResp(200, _body({'libraries': []})), FakeResp(200, _body({}))]
    assert ac.check_connection(BASE, TOKEN).ok


def test_get_user_type_reads_the_type_field(transport):
    transport['GET'].return_value = FakeResp(200, _body({'id': 'root', 'type': 'root'}))
    assert ac.get_user_type(BASE, TOKEN).data == 'root'


def test_every_request_checks_the_server_url_with_dns_before_sending(transport):
    calls = []
    with patch('audiobookshelf_client.valid_server_url', side_effect=lambda url, resolve=True: calls.append(resolve)):
        ac.list_podcast_libraries(BASE, TOKEN)
        ac.list_library_feed_urls(BASE, TOKEN, 'l')
        ac.create_podcast(BASE, TOKEN, 'l', 'f', '/p/x', {})
        ac.get_item_episode_urls(BASE, TOKEN, 'i')
        ac.get_queued_download_urls(BASE, TOKEN, 'i')
        ac.download_episodes(BASE, TOKEN, 'i', [{}])
        ac.update_feed_url(BASE, TOKEN, 'i', 'https://x/y')
        ac.update_max_episodes(BASE, TOKEN, 'i', 5)
        ac.delete_item(BASE, TOKEN, 'i')
        ac.get_user_type(BASE, TOKEN)
        ac.get_podcast_for_trim(BASE, TOKEN, 'i')
        ac.delete_episode(BASE, TOKEN, 'i', 'e')
    assert calls == [True] * 12
