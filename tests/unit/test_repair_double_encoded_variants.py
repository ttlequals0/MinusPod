"""Variants stored encoded more than once are unwrapped by the revisioned repair."""
import json
import logging

from text_pattern_matcher import TextPatternMatcher

STAMP = 'variant_reencode_revision'
PHRASES = ['brought to you by acme', 'this episode is sponsored by acme']
OTHER = ['visit acme.com']


def _row(db, intro, outro, **kw):
    pattern_id = db.create_ad_pattern(scope='global', text_template='Acme read text here.', **kw)
    conn = db.get_connection()
    conn.execute("UPDATE ad_patterns SET intro_variants = ?, outro_variants = ? WHERE id = ?",
                 (intro, outro, pattern_id))
    conn.commit()
    return pattern_id


def _variants(db):
    return {r['id']: (r['intro_variants'], r['outro_variants']) for r in
            db.get_connection().execute(
                "SELECT id, intro_variants, outro_variants FROM ad_patterns")}


def _stamp(db):
    row = db.get_connection().execute("SELECT value FROM settings WHERE key = ?", (STAMP,)).fetchone()
    return row['value'] if row else None


def _run(db, stamp=None):
    conn = db.get_connection()
    conn.execute("DELETE FROM settings WHERE key = ?", (STAMP,))
    if stamp:
        conn.execute("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, '2026-01-01T00:00:00Z')",
                     (STAMP, stamp))
    conn.commit()
    db._repair_double_encoded_variants(conn)


def test_only_double_encoded_values_change_and_decode_to_the_original_list(temp_db, caplog):
    double = _row(temp_db, json.dumps(json.dumps(PHRASES)), json.dumps(OTHER))
    triple = _row(temp_db, json.dumps(json.dumps(json.dumps(OTHER))), json.dumps(OTHER))
    good = _row(temp_db, json.dumps(PHRASES), json.dumps(OTHER))
    null = _row(temp_db, None, None)
    invalid = _row(temp_db, 'not json', '[1, 2')
    not_list = _row(temp_db, json.dumps(json.dumps('plain words')), json.dumps('a string'))
    before = _variants(temp_db)
    with caplog.at_level(logging.INFO, logger='database'):
        _run(temp_db)
    after = _variants(temp_db)
    assert after[double] == (json.dumps(PHRASES), json.dumps(OTHER))
    assert after[triple] == (json.dumps(OTHER), json.dumps(OTHER))
    for untouched in (good, null, invalid, not_list):
        assert after[untouched] == before[untouched]
    assert f'ids [{double}, {triple}]' in caplog.text


def test_a_database_stamped_with_the_old_revision_is_repaired_and_restamped(temp_db):
    pattern_id = _row(temp_db, json.dumps(json.dumps(PHRASES)), json.dumps(json.dumps(OTHER)))
    _run(temp_db, stamp='1')
    assert _variants(temp_db)[pattern_id] == (json.dumps(PHRASES), json.dumps(OTHER))
    assert _stamp(temp_db) == '2'


def test_second_run_changes_nothing(temp_db):
    _row(temp_db, json.dumps(json.dumps(PHRASES)), json.dumps(json.dumps(OTHER)))
    _run(temp_db)
    once = _variants(temp_db)
    late = _row(temp_db, json.dumps(json.dumps(PHRASES)), json.dumps(OTHER))
    before = _variants(temp_db)[late]
    temp_db._repair_double_encoded_variants(temp_db.get_connection())
    assert _variants(temp_db)[late] == before
    assert {k: v for k, v in _variants(temp_db).items() if k != late} == once


def test_fresh_database_is_just_stamped(temp_db):
    _run(temp_db)
    assert _stamp(temp_db) == '2'


def test_repaired_global_row_loads_into_the_matcher(temp_db, caplog):
    sponsor_id = temp_db.create_known_sponsor(name='Acmezon')
    pattern_id = _row(temp_db, json.dumps(json.dumps(PHRASES)), json.dumps(json.dumps(OTHER)),
                      sponsor_id=sponsor_id, source='local')
    with caplog.at_level(logging.WARNING, logger='podcast.textmatch'):
        TextPatternMatcher(db=temp_db).find_matches([], podcast_id='show-d')
    assert 'Skipped' in caplog.text
    caplog.clear()
    _run(temp_db, stamp='1')
    matcher = TextPatternMatcher(db=temp_db)
    with caplog.at_level(logging.WARNING, logger='podcast.textmatch'):
        matcher.find_matches([], podcast_id='show-d')
    assert 'Skipped' not in caplog.text
    assert [p.id for p in matcher._patterns] == [pattern_id]
    assert matcher._patterns[0].intro_variants == PHRASES
