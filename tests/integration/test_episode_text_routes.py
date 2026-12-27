"""API routes for an episode's chapters, VTT transcript and chapter images."""
from tests.app_bootstrap import bootstrap
_test_data_dir = bootstrap('text_routes_test_')
import json
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

import config
from api import get_database

SLUG = 'text-routes-slug'
EPISODE_ID = 'abcdef012345'
URL = f'/api/v1/feeds/{SLUG}/episodes/{EPISODE_ID}'
IMAGE = 'a1b2c3d4e5f6' * 5 + 'a1b2.jpg'
CHAPTERS = {
    'version': '1.2.0',
    'chapters': [
        {'startTime': 0, 'title': 'Intro', 'img': f'/episodes/{SLUG}/{EPISODE_ID}/chapter-images/{IMAGE}'},
        {'startTime': 60, 'title': 'Main', 'img': 'https://example.com/remote.jpg'},
    ],
}


@pytest.fixture
def seeded(app_client):
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Text Routes')
    db.upsert_episode(slug=SLUG, episode_id=EPISODE_ID,
                      original_url='https://example.com/ep.mp3',
                      title='Episode 42: Hello, World!')
    with patch('api.episodes.media.get_storage') as storage:
        storage.return_value.get_chapters_json.return_value = CHAPTERS
        storage.return_value.get_transcript_vtt.return_value = 'WEBVTT\n\n00:00.000 --> 00:01.000\nHi\n'
        storage.return_value.get_chapter_image.return_value = (b'\xff\xd8\xff', 'image/jpeg')
        yield storage
    db.delete_podcast(SLUG)


def test_chapters_body_points_images_at_the_api_route_without_a_key(app_client, seeded):
    r = app_client.get(f'{URL}/chapters')
    assert r.status_code == 200
    assert r.mimetype == 'application/json+chapters'
    body = json.loads(r.data)
    assert body['chapters'][0]['img'] == f'{URL}/chapter-images/{IMAGE}'
    assert body['chapters'][1]['img'] == 'https://example.com/remote.jpg'
    assert 'key=' not in r.get_data(as_text=True)


def test_chapters_respect_url_prefix(app_client, seeded, monkeypatch):
    monkeypatch.setattr(config, 'URL_PREFIX', '/minuspod')
    r = app_client.get(f'{URL}/chapters')
    assert r.status_code == 200
    body = json.loads(r.data)
    assert body['chapters'][0]['img'] == f'/minuspod{URL}/chapter-images/{IMAGE}'


def test_chapters_download_flag_sets_an_attachment_name(app_client, seeded):
    r = app_client.get(f'{URL}/chapters?download=1')
    assert r.headers['Content-Disposition'] == 'attachment; filename="Episode_42_Hello_World-chapters.json"'
    assert r.headers['X-Content-Type-Options'] == 'nosniff'
    assert 'Content-Disposition' not in app_client.get(f'{URL}/chapters').headers


def test_chapters_404_when_absent(app_client, seeded):
    seeded.return_value.get_chapters_json.return_value = None
    assert app_client.get(f'{URL}/chapters').status_code == 404


def test_vtt_serves_text(app_client, seeded):
    r = app_client.get(f'{URL}/transcript.vtt')
    assert r.status_code == 200
    assert r.mimetype == 'text/vtt'
    assert r.get_data(as_text=True).startswith('WEBVTT')


def test_vtt_download_flag_sets_an_attachment_name(app_client, seeded):
    r = app_client.get(f'{URL}/transcript.vtt?download=1')
    assert r.headers['Content-Disposition'] == 'attachment; filename="Episode_42_Hello_World-transcript.vtt"'
    assert r.headers['X-Content-Type-Options'] == 'nosniff'


def test_vtt_404_when_absent(app_client, seeded):
    seeded.return_value.get_transcript_vtt.return_value = None
    assert app_client.get(f'{URL}/transcript.vtt').status_code == 404


def test_chapter_image_serves_bytes(app_client, seeded):
    r = app_client.get(f'{URL}/chapter-images/{IMAGE}')
    assert r.status_code == 200
    assert r.mimetype == 'image/jpeg'
    assert r.headers['X-Content-Type-Options'] == 'nosniff'


def test_chapter_image_404_when_absent(app_client, seeded):
    seeded.return_value.get_chapter_image.return_value = None
    assert app_client.get(f'{URL}/chapter-images/{IMAGE}').status_code == 404


def test_chapter_image_404_for_a_bad_filename(app_client, seeded):
    assert app_client.get(f'{URL}/chapter-images/not-an-image.txt').status_code == 404


@pytest.mark.parametrize('suffix', ['chapters', 'transcript.vtt', f'chapter-images/{IMAGE}'])
def test_routes_require_auth(app_client, suffix):
    db = get_database()
    db.set_setting('app_password', generate_password_hash('correct-password-123456', method='scrypt'))
    try:
        assert app_client.get(f'{URL}/{suffix}').status_code == 401
    finally:
        db.set_setting('app_password', '')
