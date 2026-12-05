"""edit_hash and edit_state: whether an AdSieve pattern was changed after the last sync."""
from utils.pattern_edit import edit_hash, edit_state

TEXT = 'This episode is brought to you by Acme. Visit acme.example.com for ten percent off.'


def _row(**overrides):
    row = {'source': 'community', 'text_template': TEXT, 'intro_variants': [], 'outro_variants': []}
    row.update(overrides)
    return row


def test_edit_hash_ignores_case_and_whitespace_and_variant_order():
    a = _row(intro_variants=['Brought to you by Acme', 'Sponsored by Acme'], outro_variants=['Use code SHOW'])
    b = _row(text_template='  this episode is brought to you by ACME.   Visit acme.example.com for ten percent off.',
             intro_variants=['sponsored   by acme', 'BROUGHT to you by Acme'], outro_variants=['use code show'])
    assert edit_hash(a) == edit_hash(b)
    assert edit_hash(a) != edit_hash(_row(text_template=TEXT + ' Extra sentence about widgets.'))
    assert edit_hash(a) != edit_hash(_row(intro_variants=['Brought to you by Acme']))


def test_edit_hash_reads_variants_stored_as_json_text():
    assert edit_hash(_row(intro_variants='["Brought to you by Acme"]')) == edit_hash(
        _row(intro_variants=['Brought to you by Acme']))
    assert edit_hash(_row(intro_variants=None, outro_variants='')) == edit_hash(_row())


def test_edit_state_own_not_synced_unedited_edited():
    assert edit_state(_row(source='local')) == 'own'
    assert edit_state(_row(source='imported', community_synced_hash=edit_hash(_row()))) == 'own'
    assert edit_state(_row()) == 'not_synced'
    assert edit_state(_row(community_synced_hash='')) == 'not_synced'
    synced = edit_hash(_row())
    assert edit_state(_row(community_synced_hash=synced)) == 'unedited'
    assert edit_state(_row(community_synced_hash=synced, text_template=TEXT.upper())) == 'unedited'
    assert edit_state(_row(community_synced_hash=synced, text_template=TEXT + ' More words here.')) == 'edited'
