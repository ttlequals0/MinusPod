"""Votes on AdSieve patterns: local effects first, the server write queued in the outbox."""
import json

import community_consent
import community_hold
from utils.community_tags import DISABLED_DOWNVOTED
from utils.pattern_merge import is_own
from utils.time import utc_now_iso

VOTES = ('up', 'down', 'undo')
VOTE_REASONS = ('false_positive', 'wrong_sponsor', 'not_an_ad', 'contaminated_text', 'other')


class VoteError(Exception):
    """A vote the instance refuses; carries the HTTP status and a stable code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _local_fields(row: dict, vote: str, reason: str | None) -> dict:
    """The ad_patterns columns a vote changes; a downvote switches the pattern off."""
    if vote == 'down':
        fields = {'community_vote': 'down', 'community_vote_reason': reason, 'community_vote_at': utc_now_iso()}
        if row.get('is_active'):
            fields.update(is_active=0, disabled_reason=DISABLED_DOWNVOTED)
        return fields
    if vote == 'up':
        fields = {'community_vote': 'up', 'community_vote_reason': None, 'community_vote_at': utc_now_iso()}
    else:
        fields = {'community_vote': None, 'community_vote_reason': None, 'community_vote_at': None}
    if not row.get('is_active') and row.get('disabled_reason') == DISABLED_DOWNVOTED:
        fields['is_active'] = 1
    return fields


def _votable_row(db, pattern_id) -> dict:
    """The AdSieve row this instance may vote on; raises VoteError otherwise."""
    row = None
    if isinstance(pattern_id, int) and not isinstance(pattern_id, bool):
        row = db.get_ad_pattern_by_id(pattern_id)
    if row is None:
        raise VoteError(404, 'not_found', 'Pattern not found')
    if is_own(row) or not row.get('community_id'):
        raise VoteError(409, 'not_adsieve', 'Only AdSieve patterns can be voted on')
    if not community_consent.is_contributing(db):
        raise VoteError(409, 'consent_required', 'Voting needs Receive and contribute in Settings')
    return row


def _contributing_row(db, pattern_id) -> dict | None:
    """The AdSieve row behind a detection when this instance may vote on it, else None."""
    try:
        return _votable_row(db, pattern_id)
    except VoteError:
        return None


def cast_vote(db, pattern_id: int, vote: str, reason: str | None = None) -> dict:
    """Apply a vote to an AdSieve pattern and queue it; returns the updated row, raises VoteError."""
    if vote not in VOTES:
        raise VoteError(400, 'invalid_vote', f"vote must be one of {', '.join(VOTES)}")
    if reason is not None and (vote != 'down' or reason not in VOTE_REASONS):
        raise VoteError(400, 'invalid_reason', f"reason is only for a downvote and must be one of {', '.join(VOTE_REASONS)}")
    return _apply_vote(db, _votable_row(db, pattern_id), vote, reason)


def _apply_vote(db, row: dict, vote: str, reason: str | None) -> dict:
    pattern_id = row['id']
    body = {'vote': vote} if reason is None else {'vote': vote, 'reason': reason}
    db.apply_vote(pattern_id, row['community_id'], _local_fields(row, vote, reason), json.dumps(body),
                  hold_until=community_hold.active_hold(db)[0])
    return db.get_ad_pattern_by_id(pattern_id)


def upvote_confirmed_match(db, pattern_id) -> None:
    """A confirmed match upvotes its AdSieve pattern once; an earlier up or down vote stays."""
    row = _contributing_row(db, pattern_id)
    if row is not None and row.get('community_vote') is None:
        _apply_vote(db, row, 'up', None)


def downvote_offer(db, pattern_id) -> dict | None:
    """What the UI needs to offer a downvote after a false positive, or None."""
    row = _contributing_row(db, pattern_id)
    if row is None or row.get('community_vote') == 'down':
        return None
    return {'patternId': row['id'], 'communityId': row['community_id'], 'sponsor': row.get('sponsor')}
