"""DELETE /episodes/{slug}/{episode_id}/corrections/{correction_id}."""
import os
import tempfile

import pytest

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='del_corr_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')

from main_app import app

SLUG = 'example-podcast'
OTHER_SLUG = 'other-podcast'
EPISODE_ID = 'a1b2c3d4e5f6'
OTHER_EPISODE_ID = 'a1b2c3d4e5f7'


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _url(slug, episode_id, correction_id):
    return f'/api/v1/episodes/{slug}/{episode_id}/corrections/{correction_id}'


@pytest.fixture
def seeded(temp_db):
    for slug in (SLUG, OTHER_SLUG):
        temp_db.create_podcast(slug, f'https://example.com/{slug}.xml', 'Example Podcast')
        for ep in (EPISODE_ID, OTHER_EPISODE_ID):
            temp_db.upsert_episode(slug=slug, episode_id=ep,
                                   original_url='https://example.com/ep.mp3',
                                   title='Episode', original_duration=600.0)
    podcast_id = temp_db.get_podcast_row(SLUG)['id']
    pattern_id = temp_db.create_ad_pattern(scope='global', text_template='Acme sponsor read ' * 5)
    correction_id = temp_db.create_pattern_correction(
        correction_type='confirm', pattern_id=pattern_id, episode_id=EPISODE_ID,
        original_bounds={'start': 10.0, 'end': 15.4}, podcast_id=podcast_id)
    return temp_db, podcast_id, pattern_id, correction_id


def _exists(db, correction_id):
    return db.get_connection().execute(
        'SELECT 1 FROM pattern_corrections WHERE id = ?', (correction_id,)).fetchone() is not None


def test_delete_removes_row_and_keeps_pattern(client, seeded):
    db, podcast_id, pattern_id, cid = seeded
    assert len(db.get_confirmed_corrections(podcast_id, EPISODE_ID)) == 1
    r = client.delete(_url(SLUG, EPISODE_ID, cid))
    assert r.status_code == 200
    assert r.get_json() == {'deleted': True, 'correctionId': cid}
    assert not _exists(db, cid)
    assert db.get_confirmed_corrections(podcast_id, EPISODE_ID) == []
    assert db.get_ad_pattern_by_id(pattern_id) is not None


def test_second_delete_is_404(client, seeded):
    cid = seeded[3]
    assert client.delete(_url(SLUG, EPISODE_ID, cid)).status_code == 200
    assert client.delete(_url(SLUG, EPISODE_ID, cid)).status_code == 404


@pytest.mark.parametrize('slug,episode_id', [
    (SLUG, OTHER_EPISODE_ID), (OTHER_SLUG, EPISODE_ID),
])
def test_other_episode_or_feed_is_404_and_row_remains(client, seeded, slug, episode_id):
    db, _, _, cid = seeded
    assert client.delete(_url(slug, episode_id, cid)).status_code == 404
    assert _exists(db, cid)


def test_unknown_id_slug_and_episode_are_404(client, seeded):
    assert client.delete(_url(SLUG, EPISODE_ID, 99999)).status_code == 404
    assert client.delete(_url('no-such-feed', EPISODE_ID, seeded[3])).status_code == 404
    assert client.delete(_url(SLUG, 'ffffffffffff', seeded[3])).status_code == 404
    assert _exists(seeded[0], seeded[3])
