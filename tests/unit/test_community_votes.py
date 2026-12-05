"""cast_vote: local effects and the queued body."""
import json

import pytest

import community_consent
import community_votes
import secrets_crypto
from database import Database
from utils.community_tags import DISABLED_DOWNVOTED

CID = '11111111-1111-4111-8111-111111111111'
TEXT = 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off today.'


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-votes')
    secrets_crypto.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    community_consent.apply_consent(instance, 'contribute')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]
    secrets_crypto.reset_cache()


def make(db, **kwargs):
    return db.create_ad_pattern(scope='global', text_template=TEXT, source='community', community_id=CID, **kwargs)


def test_down_then_undo_round_trip(db):
    pid = make(db)
    row = community_votes.cast_vote(db, pid, 'down', 'wrong_sponsor')
    assert (row['is_active'], row['disabled_reason'], row['community_vote_at']) == (0, DISABLED_DOWNVOTED, row['community_vote_at'])
    assert row['community_vote_at']
    row = community_votes.cast_vote(db, pid, 'undo')
    assert row['is_active'] == 1 and row['community_vote'] is None and row['community_vote_at'] is None


def test_down_keeps_an_earlier_disable_reason(db):
    pid = make(db)
    db.update_ad_pattern(pid, is_active=0, disabled_reason='language_filtered')
    row = community_votes.cast_vote(db, pid, 'down', 'other')
    assert row['disabled_reason'] == 'language_filtered' and row['community_vote'] == 'down'


def test_the_queued_body_carries_no_local_identifier(db):
    pid = make(db)
    community_votes.cast_vote(db, pid, 'down', 'not_an_ad')
    queued = db.list_outbox()[0]
    assert json.loads(queued['body']) == {'vote': 'down', 'reason': 'not_an_ad'}
    assert queued['community_id'] == CID
    assert str(pid) not in queued['body']


@pytest.mark.parametrize('vote, reason, code', [('up', 'other', 'invalid_reason'), ('down', 'nope', 'invalid_reason'),
                                                ('left', None, 'invalid_vote')])
def test_bad_input_raises_without_writing(db, vote, reason, code):
    pid = make(db)
    with pytest.raises(community_votes.VoteError) as caught:
        community_votes.cast_vote(db, pid, vote, reason)
    assert caught.value.code == code and db.count_pending_outbox() == 0
