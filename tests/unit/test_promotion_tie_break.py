"""Candidates tied on created_at and confirmation count promote the newest one, not an unspecified row."""
from pattern_service import PatternService

READ = ("Before you go, Acme makes sleep simple. Try Acme tonight with the "
        "promo code SHOW and get twenty percent off your first order.")
FIXED_TS = '2026-01-01 00:00:00'


def _tied_podcast_patterns(db):
    sponsor_id = db.create_known_sponsor(name='Acme')
    ids = []
    for index, duration in enumerate([20.0, 21.0, 22.0]):
        slug = f'example-podcast-{index}'
        db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
        ids.append(db.create_ad_pattern(
            scope='podcast', text_template=READ, sponsor_id=sponsor_id, podcast_id=slug,
            duration=duration, created_from_episode_id='a1b2c3d4e5f6'))
    conn = db.get_connection()
    conn.execute("UPDATE ad_patterns SET created_at = ?, confirmation_count = 3", (FIXED_TS,))
    conn.commit()
    return ids


def test_get_ad_patterns_breaks_created_at_ties_newest_id_first(temp_db):
    ids = _tied_podcast_patterns(temp_db)
    assert [p['id'] for p in temp_db.get_ad_patterns(scope='podcast')] == sorted(ids, reverse=True)


def test_promotion_template_is_the_newest_of_tied_candidates(temp_db):
    _tied_podcast_patterns(temp_db)
    assert PatternService(db=temp_db).auto_promote_sponsor_patterns('Acme') == 1
    [promoted] = temp_db.get_ad_patterns(scope='global')
    assert promoted['avg_duration'] == 22.0
