"""Review at birth: Pattern Cleanup's LLM review of a learned pattern candidate before it is stored.

Off unless pattern_review_at_birth_enabled is set. The review uses cleanup's route, model, prompt, schema and
validators (pattern_cleanup.request_review and validate_review); only the outcome differs. Cleanup turns a
verdict into a suggestion for approval, while here keep learns the candidate, trim learns the kept text, split
learns each piece, and anything else (a contaminated verdict, an unusable answer, a failed call) learns nothing
from the candidate. The recorded category is never replaced, nor is the recorded sponsor of a kept or trimmed
candidate. A call is one request with a bounded timeout, and after a failed call or an unusable answer the rest
of the processing run is declined without calling. See docs/specs/2026-12-03-pattern-review-at-birth-design.md.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace

import run_context
from brand_matchers import count_brand_occurrences, get_sponsor_row_or_stub
from cancel import ProcessingCancelled, ProcessingOwnershipLost
from cleanup_shared import PHASE
from llm_client import ProviderRateLimitedError, llm_disabled
from llm_route import apply_failover, live_route_from, resolve_route
from pattern_cleanup import (
    CONTEXT_SECONDS, UnsupportedCleanupRouteError, cleanup_system_prompt, ensure_cleanup_supported,
    request_review, validate_review)
from pattern_cleanup_hash import review_hash
from rate_limit_hold import hold_queue_for_provider_limit
from sponsor_service import learning_sponsor_blocked, registry_name_set
from text_pattern_matcher import bounded_segment_texts
from utils.constants import canonical_sponsor_key
from utils.language import get_pattern_language

logger = logging.getLogger('podcast.pattern_review_at_birth')

SETTING = 'pattern_review_at_birth_enabled'
# Usage rows get their own label so Stats can tell birth reviews from scheduled cleanup; the route is cleanup's.
PHASE_KEY = 'pattern_review_at_birth'
# Upper bound on one review call's timeout. The call holds the episode before publication, and a decline only
# defers learning to a later episode; a review takes a few seconds.
TIMEOUT_SECONDS = 60.0


@dataclass(frozen=True)
class BirthReviewer:
    """Everything one learning span's reviews share. route None means the cleanup route could not be resolved,
    so every candidate is declined with `route_error`."""
    db: object
    route: object | None
    route_error: str | None
    system_prompt: str
    podcast_id: str | None
    podcast_title: str | None
    episode_id: str | None
    language: str | None
    sponsors: object | None


@dataclass(frozen=True)
class ReviewedPiece:
    """A slice of the candidate text: text == candidate[start:end]. as_reviewed: the piece is stored as the review
    answered, with no sponsor or category correction left out, so it may be stamped cleanup-reviewed."""
    text: str
    start: int
    end: int
    sponsor: str | None
    as_reviewed: bool


@dataclass(frozen=True)
class BirthReview:
    """The reviewed pieces, or none with the reason. keep: the candidate stands as it is (its sponsor may be
    corrected), with one piece covering all of it."""
    pieces: list[ReviewedPiece]
    reason: str | None = None
    keep: bool = False


def birth_reviewer(db, *, podcast_id: str | None, episode_id: str | None,
                   sponsors=None) -> BirthReviewer | None:
    """The reviewer for one learning span, or None while review at birth is off: the setting is false, the LLM
    provider is none, or cleanup's route is System One or another route cleanup does not support."""
    try:
        if not db.get_setting_bool(SETTING, default=False) or llm_disabled():
            return None
    except Exception as e:
        logger.info("Review at birth off: settings unreadable (%s)", e)
        return None
    route, route_error = None, None
    try:
        route = resolve_route(PHASE)
    except Exception as e:
        route_error = f"pattern cleanup route unavailable: {e}"
    try:
        ensure_cleanup_supported(db, route)
    except UnsupportedCleanupRouteError:
        logger.info("Review at birth off: the pattern cleanup route does not support it")
        return None
    except Exception as e:
        route_error = route_error or f"pattern cleanup route unavailable: {e}"
    title, language = None, None
    try:
        podcast = db.get_podcast_by_slug(podcast_id) if podcast_id else None
        title = (podcast or {}).get('title')
        language = get_pattern_language(db, slug=podcast_id) if podcast_id else None
    except Exception as e:
        logger.debug("Review at birth: podcast details unavailable (%s)", e)
    return BirthReviewer(
        db=db, route=route if route_error is None else None, route_error=route_error,
        system_prompt=cleanup_system_prompt(db), podcast_id=podcast_id, podcast_title=title,
        episode_id=episode_id, language=language, sponsors=sponsors)


def context_around(segments: list[dict], start: float, end: float, text: str) -> str | None:
    """`text` marked [[ ]] with the transcript CONTEXT_SECONDS either side, as source_context marks a pattern.
    An edge segment contributes only its words outside [start, end]."""
    def outside(lo: float, hi: float) -> str:
        return ' '.join(part.strip() for part in bounded_segment_texts(segments or [], lo, hi) if part.strip())

    before = outside(start - CONTEXT_SECONDS, start)
    after = outside(end, end + CONTEXT_SECONDS)
    if not before and not after:
        return None
    return f"{before} [[{text}]] {after}".strip()


def piece_sponsor(reviewer: BirthReviewer, recorded: str | None, proposed: str | None, text: str) -> str | None:
    """The sponsor a split piece is learned under: the recorded sponsor unless the reviewer's name is read more
    often in the piece (brand matcher counts, registry aliases included) and passes the learning sponsor gates
    the recorded sponsor passed (not a strict prefix of a registry name, not an unknown short word); ties go to
    the recorded sponsor. The reviewer's name gets no own-domain exemption from the short-word gate: a short
    word only the reviewer proposes would otherwise become a new sponsor row and pattern that learning without
    review never makes.

    The learning gates judge a piece by its sponsor's mentions, so a reviewer's variant spelling or wider brand
    name must not decline a piece the recorded sponsor carries. A piece for another advertiser, where the
    recorded sponsor is not read, keeps the reviewer's name."""
    if not proposed or not recorded:
        return recorded
    if canonical_sponsor_key(proposed) == canonical_sponsor_key(recorded):
        return recorded
    db = reviewer.db
    recorded_count = count_brand_occurrences(text, get_sponsor_row_or_stub(db, recorded))
    proposed_count = count_brand_occurrences(text, get_sponsor_row_or_stub(db, proposed))
    if proposed_count <= recorded_count:
        return recorded
    rows = reviewer.sponsors.get_sponsors() if reviewer.sponsors is not None else []
    if learning_sponsor_blocked(proposed, rows, registry_name_set(rows), db.get_active_pattern_sponsors()):
        return recorded
    logger.info("Review at birth: piece learned under %r (recorded %r named %dx, reviewer's %r named %dx)",
                proposed, recorded, recorded_count, proposed, proposed_count)
    return proposed


def _call_failed(reason: str) -> BirthReview:
    """Decline after a failed call and remember it for the rest of the run: a failing provider would otherwise
    cost every remaining candidate its own timeout while the episode waits to be published."""
    ctx = run_context.current()
    if ctx is not None:
        ctx.birth_review_failure = reason
    return BirthReview([], reason=reason)


def _hold_queue(reviewer: BirthReviewer, live, error: ProviderRateLimitedError) -> None:
    """Record the provider's rate-limit hold, as chapter generation does, so the next call waits for it."""
    scope = ({} if getattr(error, 'provider_key', None)
             else {'provider_key': live.provider, 'credential_slot': live.credential_slot})
    try:
        hold_queue_for_provider_limit(
            reviewer.db, error, slug=reviewer.podcast_id, episode_id=reviewer.episode_id,
            podcast_name=reviewer.podcast_title or reviewer.podcast_id, **scope)
    except Exception as e:
        logger.warning("Review at birth: rate-limit hold not recorded: %s", e)


def review_candidate(reviewer: BirthReviewer, text: str, *, sponsor: str | None, category: str | None,
                     context: str | None, label: str) -> BirthReview:
    """Cleanup's review of one learning candidate: one request, no trim floor. Raises only a cancel or a lost
    ownership of the processing run."""
    if reviewer.route is None:
        return BirthReview([], reason=reviewer.route_error or 'pattern cleanup route unavailable')
    earlier = getattr(run_context.current(), 'birth_review_failure', None)
    if earlier:
        return BirthReview([], reason=f"an earlier review call in this run failed: {earlier}")
    candidate = {
        'id': 'candidate', 'scope': 'podcast', 'text_template': text, 'sponsor': sponsor,
        'category': category, 'podcast_id': reviewer.podcast_id, 'podcast_title': reviewer.podcast_title,
        'source_language': reviewer.language,
    }
    live = None
    try:
        live = live_route_from(apply_failover(reviewer.route))
        live = replace(live, timeout=min(live.timeout, TIMEOUT_SECONDS))
        parsed = request_review(
            candidate, context, live=live, system_prompt=reviewer.system_prompt,
            call_label=f"pattern review at birth {label}", phase_key=PHASE_KEY,
            episode_id=reviewer.episode_id, single_dispatch=True)
    except (ProcessingCancelled, ProcessingOwnershipLost):
        raise
    except ProviderRateLimitedError as e:
        _hold_queue(reviewer, live, e)
        return _call_failed(f"rate limited ({e})")
    except Exception as e:
        return _call_failed(f"review call failed ({e})")
    if parsed is None:
        # A model that answers in prose or runs out of tokens would do so for every candidate.
        return _call_failed('the review was not a JSON object')
    try:
        return _pieces_from_verdict(reviewer, candidate, parsed)
    except Exception as e:
        return BirthReview([], reason=f"the review could not be applied ({e})")


def _pieces_from_verdict(reviewer: BirthReviewer, candidate: dict, parsed: dict) -> BirthReview:
    text, sponsor = candidate['text_template'], candidate['sponsor']
    verdict = validate_review(candidate, parsed, reviewer.sponsors, trim_min_words=0, trim_min_fraction=0.0)
    if verdict is None:
        return BirthReview([], reason='the review failed validation')
    # Whatever the action: scheduled cleanup only flags a contaminated pattern.
    if verdict['contaminated']:
        return BirthReview([], reason='the reviewer judged it not a clean ad read: '
                           + (verdict.get('contamination_reason') or 'contaminated'))

    def piece(start: int, end: int, proposed: str | None, corrects_category: bool,
              split: bool = False) -> ReviewedPiece:
        # The recorded category is always kept: it picks the feed's action, so a correction could turn a kept
        # read into a cut one. A kept or trimmed candidate also keeps its recorded sponsor, so the reviewer's
        # name never takes it past a gate learning without review declines. Left unstamped, the pattern gets
        # cleanup's correction as a suggestion for approval.
        chosen = piece_sponsor(reviewer, sponsor, proposed, text[start:end]) if split else sponsor
        as_reviewed = not corrects_category and (proposed is None or canonical_sponsor_key(proposed) == canonical_sponsor_key(chosen))
        return ReviewedPiece(text[start:end], start, end, chosen, as_reviewed)

    action, corrects_category = verdict['action'], verdict.get('category') is not None
    if action in ('keep', 'rename'):
        return BirthReview([piece(0, len(text), verdict.get('sponsor'), corrects_category)], keep=True)
    if action == 'trim':
        (start, end), = verdict['windows']
        return BirthReview([piece(start, end, verdict.get('sponsor'), corrects_category)])
    return BirthReview([piece(start, end, split['sponsor'], 'category' in split, split=True)
                        for split, (start, end) in zip(verdict['pieces'], verdict['windows'], strict=True)])


def stamp_reviewed(db, pattern_id: int) -> None:
    """Mark a pattern just created from reviewed text as cleanup-reviewed, so scheduled cleanup does not review it
    again while its text, sponsor and category are unchanged."""
    try:
        stored = db.get_ad_pattern_by_id(pattern_id)
        if stored is None:
            return
        db.stamp_pattern_cleanup_reviewed(
            pattern_id, review_hash(stored.get('text_template'), stored.get('sponsor'), stored.get('category')))
    except Exception as e:
        logger.warning("Review at birth: pattern %s not stamped as reviewed: %s", pattern_id, e)
