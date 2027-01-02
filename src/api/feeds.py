"""Feed routes: /feeds/* endpoints."""
import json
import math
import sqlite3
import logging
import re
import shutil
import threading
import time
from urllib.parse import urlparse

import defusedxml.ElementTree as DefusedET

from flask import request, Response

from api import (
    api, limiter, log_request, json_response, error_response, coded_error_response, image_response,
    get_database, get_storage, get_feed_auth_key, get_status_service, public_path,
    _serialize_auto_process, _deserialize_auto_process,
    _serialize_nullable_bool, _deserialize_nullable_bool,
    _normalize_nullable_finite_float,
)
from cancel import request_cancellation, wait_for_cancellation
from database.ad_scope import UnknownPlatform, validate_platform_override
from database.error_text import redact_error
import feed_problems
from base_url import served_base_url
from processing_queue import ProcessingQueue
from config import (
    resolve_dormant_feed_days,
    AUTO_PROCESS_MAX_AGE_ERROR,
    valid_auto_process_max_age,
    DETECTION_NOTES_MAX_CHARS,
    CHAPTERS_IN_NOTES_VALUES,
    USER_AGENT_MAX_LENGTH, validate_user_agent,
    FEED_REFRESH_FAILURE_ALERT_THRESHOLD,
    PODPING_HOST_ACTIVE_DAYS,
    VALID_CHAPTERS_MODES, SETTING_CONSTRAINTS,
    SEGMENT_CATEGORIES, SEGMENT_ACTIONS, segment_override_actions_error,
    differential_fetch_effective,
    apply_ad_chapter_compat, ad_chapter_compat_view,
    resolve_differential_fetch_mode, resolve_show_notes_chapters,
    resolve_feed_processing_mode, skip_transcription_error,
    resolve_max_ad_duration_confirmed,
    resolve_segment_category_actions_map,
    PROCESSING_MODE_STANDARD,
    PROCESSING_MODE_CUE_ONLY,
    PROCESSING_MODE_COLUMN_UPDATES,
    PROCESSING_MODE_DIRECT,
    CUE_ONLY_SAFETY_VALUES,
    LOW_AD_YIELD_ACTIONS,
    EPISODE_LOGS_VALUES,
    cue_only_missing_roles_for_feed,
)
from description_chapters import TO_END, TRIM_MODES
from differential_fetcher import is_likely_dai_feed
from positional_prior import compute_ad_distribution
from llm_capabilities import chapters_capability_error
# Module import (not `from rss_parser import RSSParser`) so tests patching
# rss_parser.RSSParser take effect at call time.
import rss_parser
import run_context
import streaming_jit
import run_log
import webhook_service
from storage import _detect_image_mime
from utils.constants import EpisodeStatus
from utils.feed_guid import compute_feed_guid
from utils.http import log_ssrf_failure, safe_url_for_log
from utils.language import LANGUAGE_CODE_RE
from culvert_urls import remote_address, remote_feed_url_for
from utils.opml import build_opml_xml, modified_feed_url, podcast_title
from utils.paths import RECENTS_ARTWORK_PATH
from utils.text import truncate
from api.episodes.core import _episode_base_json
from api.episodes.common import _job_state
from database.podcasts import (EPISODE_STATUSES, display_dai_platform, BUILTIN_FEED_SLUGS, MAX_NETWORK_ID_CHARS, RECENTS_SLUG, PodcastMixin, normalize_network_id, direct_mode_allowed, has_upstream, has_upstream_audio, is_local_feed,
                               is_oneoffs_feed, is_recents_feed, oneoffs_title_prefix_enabled,
                               owns_episode_rows, bulk_delete_removes_episodes, is_youtube_feed, recents_cutoff)
import local_feed_builder
import recents_feed
from youtube import settings as yt_settings, urls as yt_urls
from youtube.feed import source_link as youtube_source_link
from youtube.settings import enabled as youtube_enabled, validate_yt_int
from podping_listener import feed_url_domain
from utils.safe_http import validate_feed_source_url
from utils.url import reject_url_whitespace, SSRFError, ssrf_reject_text
from utils.validation import is_valid_slug

from slugify import slugify as make_slug


# 10 years. High enough that nobody hits it by accident, low enough that a
# fat-fingered value cannot overflow the date arithmetic in the sweep.
MAX_RETENTION_DAYS_OVERRIDE = 3650


def _validate_retention_override(value):
    """Validate the per-feed retention override; returns (db_value, error).

    None clears the override (global setting applies), 0 archives the feed (nothing is
    ever deleted), and a positive value is a day count.
    """
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, 'retentionDaysOverride must be an integer'
    try:
        days = int(value)
    except (ValueError, TypeError):
        return None, 'retentionDaysOverride must be an integer'
    if days < 0:
        return None, 'retentionDaysOverride cannot be negative'
    if days > MAX_RETENTION_DAYS_OVERRIDE:
        return None, (f'retentionDaysOverride cannot exceed '
                      f'{MAX_RETENTION_DAYS_OVERRIDE} days')
    return days, None


# Local feeds have no upstream RSS and no 500-item clamp; this ceiling only bounds abuse
# (an absurd value costing render time and response size).
LOCAL_MAX_EPISODES_CEILING = 10000


def _normalize_max_episodes(value, is_local: bool):
    """Validate a maxEpisodes write; returns (db_value, error).

    Subscribed feeds keep the 10-500 clamp. Local feeds accept 0 (uncapped, same as unset)
    or a positive int up to LOCAL_MAX_EPISODES_CEILING; NULL/0 serves every episode.
    """
    if value is None:
        return None, None
    try:
        n = int(value)
    except (ValueError, TypeError):
        return None, 'maxEpisodes must be an integer'
    if not is_local:
        return max(10, min(n, 500)), None
    if n < 0:
        return None, 'maxEpisodes cannot be negative'
    if n > LOCAL_MAX_EPISODES_CEILING:
        return None, f'maxEpisodes cannot exceed {LOCAL_MAX_EPISODES_CEILING}'
    return n, None


def _normalize_language_override(value):
    """Validate the per-feed language override; returns (db_value, error).

    None or '' clears it, 'auto' pins auto-detect for this feed, otherwise an ISO-639-1-ish
    code matching the global whisperLanguage regex.
    """
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, "languageOverride must be a string, 'auto', or null"
    val = value.strip().lower()
    if not val:
        return None, None
    if val != 'auto' and not LANGUAGE_CODE_RE.match(val):
        return None, "languageOverride must be 'auto' or a 2-3 letter language code (e.g. 'en', 'de', 'pt')"
    return val, None


def _normalize_user_agent_override(value, field_name):
    """Null or blank inherits the matching global UA."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, f'{field_name} must be a string or null'
    value = value.strip()
    if value and not validate_user_agent(value):
        return None, (f'{field_name} must be printable ASCII on a single line, '
                      f'at most {USER_AGENT_MAX_LENGTH} characters')
    return value or None, None


def _normalize_download_user_agent_override(value):
    return _normalize_user_agent_override(value, 'downloadUserAgentOverride')


def _normalize_feed_user_agent_override(value):
    return _normalize_user_agent_override(value, 'feedUserAgentOverride')


_TITLE_OVERRIDE_MAX = 500
FOLLOWERS_NONE = 'none'  # the one ?followers= value: feeds nobody follows
_DESCRIPTION_OVERRIDE_MAX = 10000
# C0 control characters that XML 1.0 forbids even when escaped (everything
# below 0x20 except tab/LF/CR), plus DEL. Left in a title they make the served
# feed not-well-formed and every subscriber's app rejects it.
_XML_FORBIDDEN_CONTROLS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def _normalize_text_override(value, field, max_len, *, multiline):
    """Shared override validation; None or blank clears. Single-line collapses all whitespace."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, f"{field} must be a string or null"
    val = _XML_FORBIDDEN_CONTROLS.sub('', value)
    if multiline:
        val = re.sub(r'[ \t]+', ' ', val.replace('\r\n', '\n').replace('\r', '\n')).strip()
    else:
        val = re.sub(r'\s+', ' ', val).strip()
    if not val:
        return None, None
    if len(val) > max_len:
        return None, f"{field} must be {max_len} characters or fewer"
    return val, None


def _normalize_title_override(value):
    """Per-feed display title override (#375): single line, capped."""
    return _normalize_text_override(value, 'titleOverride', _TITLE_OVERRIDE_MAX, multiline=False)


def _normalize_description_override(value):
    """Per-feed description override: newlines kept, capped."""
    return _normalize_text_override(value, 'descriptionOverride', _DESCRIPTION_OVERRIDE_MAX, multiline=True)


def _normalize_notes(value, field):
    """None or blank clears; otherwise trimmed text up to the cap."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, f"{field} must be a string or null"
    text = value.strip()
    if not text:
        return None, None
    if len(text) > DETECTION_NOTES_MAX_CHARS:
        return None, f"{field} must be {DETECTION_NOTES_MAX_CHARS} characters or fewer"
    return text, None


def _normalize_chapter_notes(value):
    return _normalize_notes(value, 'chapterNotes')


def _normalize_detection_notes(value):
    return _normalize_notes(value, 'detectionNotes')


def _fetch_feed_content(url, timeout=30, podcast=None):
    """Fetch a feed body with one retry, shared by add_feed and the sourceUrl PATCH.

    Some hosts 403 the first fetch from a new client but serve the retry; the circuit
    breaker inside fetch_feed still gates broken feeds. Returns (parser, content-or-None).
    """
    parser = rss_parser.RSSParser()
    content = None
    for attempt in (1, 2):
        content = parser.fetch_feed(url, timeout=timeout, podcast=podcast)
        if content:
            break
        if attempt == 1:
            time.sleep(0.5)
    return parser, content


def _validate_source_url(value, podcast=None):
    """Validate a replacement source feed URL (#484); returns (url, error).

    Fetches and parses the URL first so a typo cannot silently break the feed. The column
    is NOT NULL, so null/empty is rejected.
    """
    if not isinstance(value, str):
        return None, 'sourceUrl must be a non-empty string'
    url = value.strip()
    if not url:
        return None, 'sourceUrl must be a non-empty string'
    try:
        reject_url_whitespace(url)
        validate_feed_source_url(url, podcast)
    except SSRFError as e:
        log_ssrf_failure(logger, 'update_feed', e, url)
        return None, ssrf_reject_text(e, 'feed URL')
    # 15s per attempt so a slow host cannot hang the PATCH toward the worker
    # timeout; the shared retry keeps 403-on-first-fetch hosts working here
    # the same way they do in add_feed.
    parser, content = _fetch_feed_content(url, timeout=15, podcast=podcast)
    if not content:
        return None, 'Could not fetch a valid RSS feed from this URL'
    parsed = parser.parse_feed(content, source=safe_url_for_log(url))
    # parse_feed returns a feedparser object even for bozo input; requiring a
    # channel title or entries is what rejects HTML pages while still
    # accepting a legitimate zero-episode feed.
    if not (parsed and parsed.feed and (parsed.feed.get('title') or parsed.entries)):
        return None, 'URL did not return a parseable RSS feed'
    return url, None


def _normalize_detection_mode(value):
    """Validate the per-feed ad-detection mode (#350); returns (db_value, error).

    None, '' and 'blacklist' clear the override (stored NULL, default ad removal);
    'keep_content' is stored; anything else is rejected.
    """
    from config import DETECTION_MODES, DETECTION_MODE_BLACKLIST
    if value in (None, '', DETECTION_MODE_BLACKLIST):
        return None, None
    if value in DETECTION_MODES:
        return value, None
    return None, f"detectionMode must be one of: {', '.join(DETECTION_MODES)}"


def _normalize_processing_mode(value):
    """Validate a writable processingMode and return its column updates."""
    if value in (None, ''):
        value = PROCESSING_MODE_STANDARD
    if isinstance(value, str) and value in PROCESSING_MODE_COLUMN_UPDATES:
        return dict(PROCESSING_MODE_COLUMN_UPDATES[value]), None
    return None, (f"processingMode must be one of: "
                  f"{', '.join(sorted(PROCESSING_MODE_COLUMN_UPDATES))}")


_DIRECT_SUBSCRIBED_ONLY = 'processingMode direct is only for subscribed feeds with an upstream RSS'


def _normalize_create_processing_mode(value):
    """Validate processingMode for feed creation; cue_only needs templates a new feed lacks."""
    if value == PROCESSING_MODE_CUE_ONLY:
        return None, ("processingMode cue_only cannot be set when adding a feed; "
                      "add the feed, then enable it from its cue templates")
    mode_updates, err = _normalize_processing_mode(value)
    if err:
        return None, err
    # A new row already has standard's column values.
    return mode_updates if value not in (None, '', PROCESSING_MODE_STANDARD) else {}, None


def _cue_only_templates_ok(db, podcast):
    """Cue-only needs one enabled start-role and one end-role template."""
    rows = db.list_cue_templates_for_feed_ui(podcast['id'])
    if not cue_only_missing_roles_for_feed(db, podcast['id'], rows):
        return True, None
    return False, ("cue_only needs at least one enabled 'ad-break start' and one "
                   "'ad-break end' template on this feed; boundary-only cues "
                   "cannot pair safely without the LLM pass")


def _normalize_cue_only_safety(value):
    """Validate the per-feed cueOnlySafety override; returns (db_value, error).

    None or '' clears it (stored NULL); any of CUE_ONLY_SAFETY_VALUES is stored; else rejected.
    """
    if value in (None, ''):
        return None, None
    if value in CUE_ONLY_SAFETY_VALUES:
        return value, None
    return None, f"cueOnlySafety must be one of: {', '.join(CUE_ONLY_SAFETY_VALUES)}"


def _normalize_chapters_mode(value):
    """Validate the per-feed chapters mode (#560); returns (db_value, error).

    None or '' clears the override to the default 'auto' (stored NULL), like
    _normalize_detection_mode; any of VALID_CHAPTERS_MODES is stored; else rejected.
    """
    if value in (None, ''):
        return None, None
    if value in VALID_CHAPTERS_MODES:
        return value, None
    return None, f"chaptersMode must be one of: {', '.join(sorted(VALID_CHAPTERS_MODES))}"


# API queuePriority -> DB queue_priority column (#625). 'normal' stores NULL
# (not 0) to keep unset rows clean; both read back as 'normal' downstream.
QUEUE_PRIORITY_DB_VALUES = {'high': 10, 'low': -10}
_QUEUE_PRIORITY_API_VALUES = {v: k for k, v in QUEUE_PRIORITY_DB_VALUES.items()}


def _normalize_low_ad_yield_action(value):
    """Validate the per-feed lowAdYieldAction override; returns (db_value, error).
    None clears it (stored NULL = use the global setting)."""
    if value is None:
        return None, None
    if value in LOW_AD_YIELD_ACTIONS:
        return value, None
    return None, f"lowAdYieldAction must be one of: {', '.join(LOW_AD_YIELD_ACTIONS)}"


def _normalize_override(value, allowed, key):
    """Enum-or-null per-feed override: None clears it (stored NULL)."""
    if value is None:
        return None, None
    if value in allowed:
        return value, None
    return None, f"{key} must be one of: {', '.join(allowed)}"


def _normalize_episode_logs(value):
    """Validate the per-feed episodeLogs override (#660); returns (db_value, error).
    None clears it (stored NULL = follow the global setting)."""
    if value is None:
        return None, None
    if value in EPISODE_LOGS_VALUES:
        return value, None
    return None, f"episodeLogs must be one of: {', '.join(EPISODE_LOGS_VALUES)}"


def _normalize_queue_priority(value):
    """Validate the per-feed queuePriority override (#625); returns (db_value, error).
    None or 'normal' clears it (stored NULL); 'high'/'low' map to +-10; else rejected."""
    if value is None or value == 'normal':
        return None, None
    if value in QUEUE_PRIORITY_DB_VALUES:
        return QUEUE_PRIORITY_DB_VALUES[value], None
    return None, 'queuePriority must be one of: high, normal, low'


def _serialize_queue_priority(raw) -> str:
    """DB queue_priority column back to the API's three-value enum."""
    return _QUEUE_PRIORITY_API_VALUES.get(raw, 'normal')


_TITLE_SKIP_PATTERN_MAX_LEN = 200
_TITLE_SKIP_PATTERNS_MAX_COUNT = 50


def _normalize_duration_limit(value, field):
    """Validate an optional finite, nonnegative duration in seconds."""
    if value is None:
        return None, None
    error = f'{field} must be a finite nonnegative number or null'
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, error
    try:
        seconds = float(value)
    except OverflowError:
        return None, error
    if not math.isfinite(seconds) or seconds < 0:
        return None, error
    return seconds, None


def _validate_duration_range(podcast):
    minimum = podcast.get('min_duration_seconds')
    maximum = podcast.get('max_duration_seconds')
    if minimum is not None and maximum is not None and minimum > maximum:
        return 'minDurationSeconds must not exceed maxDurationSeconds'
    return None


def _normalize_skip_patterns(value, field):
    """Validate and serialize a bounded per-feed glob-pattern list."""
    if value is None:
        return None, None
    if not isinstance(value, list):
        return None, f'{field} must be an array of strings or null'
    if len(value) > _TITLE_SKIP_PATTERNS_MAX_COUNT:
        return None, f'{field} must have at most {_TITLE_SKIP_PATTERNS_MAX_COUNT} patterns'
    for p in value:
        if not isinstance(p, str) or not (1 <= len(p) <= _TITLE_SKIP_PATTERN_MAX_LEN):
            return None, f'{field} entries must be strings of 1-{_TITLE_SKIP_PATTERN_MAX_LEN} characters'
    if not value:
        return None, None
    return json.dumps(value), None


def _normalize_title_skip_patterns(value):
    return _normalize_skip_patterns(value, 'titleSkipPatterns')


def _normalize_title_include_patterns(value):
    return _normalize_skip_patterns(value, 'titleIncludePatterns')


def _normalize_description_skip_patterns(value):
    return _normalize_skip_patterns(value, 'descriptionSkipPatterns')


def _normalize_description_trim_pattern(value):
    """Validate descriptionTrimPattern: a single glob string or null (cleared)."""
    if value is None:
        return None, None
    if (not isinstance(value, str) or not value.strip()
            or len(value) > _TITLE_SKIP_PATTERN_MAX_LEN):
        return None, (f'descriptionTrimPattern must be a string of '
                      f'1-{_TITLE_SKIP_PATTERN_MAX_LEN} characters or null')
    return value.strip(), None


def _normalize_description_trim_mode(value):
    if value in TRIM_MODES:
        return value, None
    return None, f"descriptionTrimMode must be one of: {', '.join(TRIM_MODES)}"


def _normalize_title_skip_action(value):
    """Validate the per-feed titleSkipAction (served-RSS visibility); returns (db_value, error).
    None or 'serve_original' clears it (stored NULL, the default); 'hide' is stored."""
    if value in (None, 'serve_original'):
        return None, None
    if value == 'hide':
        return value, None
    return None, "titleSkipAction must be one of: serve_original, hide"


def _normalize_segment_category_actions(value):
    """Validate a per-feed segmentCategoryActions override (#565).

    None clears it (stored NULL). Keys must be known categories and values known actions;
    the partial map is stored as-is and unresolved keys fall through to the global setting.
    """
    if value is None:
        return None, None
    if not isinstance(value, dict):
        return None, 'segmentCategoryActions must be an object or null'
    for cat, action in value.items():
        if cat not in SEGMENT_CATEGORIES:
            return None, f"segmentCategoryActions: unknown category '{cat}'"
        if action not in SEGMENT_ACTIONS:
            return None, f"segmentCategoryActions: unknown action '{action}' for '{cat}'"
    return json.dumps(value), None


def _normalize_segment_override_actions(value):
    """Validate a per-feed segmentOverrideActions override.

    None clears it (stored NULL). Keys must be known override rows and values known override
    actions; the partial map is stored as-is and unset rows fall through to the global setting.
    """
    if value is None:
        return None, None
    if not isinstance(value, dict):
        return None, 'segmentOverrideActions must be an object or null'
    issue = segment_override_actions_error(value)
    if issue:
        return None, f'segmentOverrideActions: {issue}'
    return json.dumps(value), None


def _deserialize_json_map(raw):
    """Nullable JSON object column back to a dict, or None if unset/unparsable."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _translate_ad_chapter_compat_for_feed(db, pending_override_raw, data):
    """Translate adChaptersEnabled/adChapterCategories into the feed's
    segment_category_actions override (spec 1.4). (json_or_None, error);
    null for either field is a no-op, matching the old per-feed contract."""
    if 'adChaptersEnabled' not in data and 'adChapterCategories' not in data:
        return None, None

    global_resolved = resolve_segment_category_actions_map(
        db.get_setting('segment_category_actions'))
    resolved = resolve_segment_category_actions_map(
        pending_override_raw, baseline=global_resolved)
    override = dict(_deserialize_json_map(pending_override_raw) or {})

    changes, error = apply_ad_chapter_compat(resolved, data, allow_null=True)
    if error:
        return None, error
    override.update(changes)
    return json.dumps(override), None


def _deserialize_skip_patterns(raw):
    """Parse stored skip patterns, returning an empty list for invalid values."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _deserialize_categories(raw):
    """Parse the stored `categories` JSON for API responses; None when unset or unparsable.
    Mirrors _validate_local_categories (null clears to NULL, not [])."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, list) else None


# p20_channel_json is a nullable JSON object column like the rest.
_deserialize_p20_channel = _deserialize_json_map


from config import AUDIO_CUE_SCORE_MAX, AUDIO_CUE_SCORE_MIN

_CUE_SCORE_MIN = AUDIO_CUE_SCORE_MIN
_CUE_SCORE_MAX = AUDIO_CUE_SCORE_MAX

# (json_key, db_col, lo, hi) for the nullable-float per-feed override fields
# (cue knobs plus the Phase C held-for-review max-ad-duration cap; None = no cap).
_CUE_FLOAT_OVERRIDE_FIELDS = [
    ('cueTemplateScoreOverride',       'cue_template_score_override',          _CUE_SCORE_MIN, _CUE_SCORE_MAX),
    ('cuePairMinBreakOverride',        'cue_pair_min_break_override',          1.0, 600.0),
    ('cuePairMaxBreakOverride',        'cue_pair_max_break_override',          1.0, 3600.0),
    ('cuePairMaxBreakFractionOverride','cue_pair_max_break_fraction_override', 0.0, 1.0),
    ('cueSnapConfidenceOverride',      'cue_snap_confidence_override',         0.0, 1.0),
    ('cueSnapLeadOverride',            'cue_snap_lead_override',               0.5, 30.0),
    ('cueSnapLagOverride',             'cue_snap_lag_override',                0.5, 30.0),
    ('cueBlockReachOverride',          'cue_block_reach_override',             0.0, 600.0),
    ('maxAdDurationOverride',          'max_ad_duration_override',             1.0, 3600.0),
    ('adDetectionExcludeStartOverride', 'ad_detection_exclude_start_override', 0.0, 600.0),
    ('maxAdDurationRejectOverride',    'max_ad_duration_reject_override',      30.0, 3600.0),
]


def _normalize_cue_bool_override(value, field_name):
    """Validate a tri-state boolean override (null/false/true); returns (db_value, error).
    None clears it; True/False are stored as INTEGER 1/0; other values are rejected."""
    if not isinstance(value, bool) and value is not None:
        return None, f"{field_name} must be true, false, or null"
    return _serialize_nullable_bool(value), None


def _normalize_cue_float_override(value, field_name, lo, hi):
    """Validate a nullable float override within [lo, hi] (also rejects bools, NaN and inf)."""
    return _normalize_nullable_finite_float(value, field_name, lo, hi)


# (json_key, db_col) for the nullable-bool per-feed toggles (boundary-snap, held-review,
# differential, pass-through, skip-detection, serving opt-ins). NULL/0 read as off.
# Pass-through/skip-detection/keep-content are independent columns (#537) for legacy
# per-field writes; a processingMode preset write canonicalizes all three.
_NULLABLE_BOOL_FIELDS = [
    ('audioReplacementSoundOverride', 'audio_replacement_sound_override'),
    ('audioMp3StreamCopyOverride', 'audio_mp3_stream_copy_override'),
    ('audioNormalizeOverride',     'audio_normalize_override'),
    ('vadGapCutSpeechlessOverride', 'vad_gap_cut_speechless_override'),
    ('streamJitOverride',          'stream_jit_override'),
    ('streamFollowupOverride',     'stream_followup_override'),
    ('mediaAddressOverride',       'media_address_override'),
    ('silenceSnapEnabled',       'silence_snap_enabled'),
    ('transitionSnapEnabled',    'transition_snap_enabled'),
    ('spliceVetoEnabled',        'splice_veto_enabled'),
    ('cueGatedApproval',         'cue_gated_approval'),
    ('differentialFetchEnabled', 'differential_fetch_enabled'),
    ('passthroughEnabled', 'passthrough_enabled'),
    ('skipAdDetection', 'skip_ad_detection'),
    ('detectShowSegments', 'detect_show_segments'),
    ('snipShortAsks', 'snip_short_asks'),
    ('holdForReview', 'hold_for_review'),
    ('ownEpisodeGuids', 'own_episode_guids'),
    ('skipSecondPass', 'skip_second_pass'),
    ('skipTranscription', 'skip_transcription'),
    ('transcriptDifferential', 'transcript_differential'),
    ('requireManualApproval', 'require_manual_approval'),
]

def _cue_override_fields(podcast) -> dict:
    """Cue override + boundary-snap flag + held-review slice of a feed response."""
    return {
        json_key: podcast.get(db_col)
        for json_key, db_col, _, _ in _CUE_FLOAT_OVERRIDE_FIELDS
        if json_key != 'cueTemplateScoreOverride'
    } | {
        'cueTemplateScoreOverride': podcast.get('cue_template_score_override'),
        'cueCreateFromPairsOverride': _deserialize_nullable_bool(
            podcast.get('cue_create_from_pairs_override')),
        'cueCutMatchesOverride': _deserialize_nullable_bool(
            podcast.get('cue_cut_matches_override')),
    } | {
        json_key: _deserialize_nullable_bool(podcast.get(db_col))
        for json_key, db_col in _NULLABLE_BOOL_FIELDS
    }


def _status_counts(podcast) -> dict:
    """Per-status episode counts of a feed response (#466).

    Keys match the frontend EPISODE_STATUS_COLORS: DB status 'processed' is exposed as
    'completed' (as in api/episodes/core.py). LEFT JOIN SUMs are NULL for a feed with no
    episodes, hence the `or 0`.
    """
    counts = {s: podcast.get(f'status_{s}') or 0 for s in EPISODE_STATUSES}
    counts['completed'] = podcast.get('processed_count') or 0
    return counts


def _refresh_error_fields(podcast) -> dict:
    """Refresh-failure fields for a feed response (#516).

    Exposed only once consecutive failures reach the alert threshold, so the UI's
    "Refresh failing" marker matches the webhook/email alert semantics.
    """
    failing = (podcast.get('refresh_failure_count') or 0) \
        >= FEED_REFRESH_FAILURE_ALERT_THRESHOLD
    return {
        'lastRefreshError': redact_error(podcast.get('last_refresh_error')) if failing else None,
        'lastRefreshErrorAt': podcast.get('last_refresh_error_at') if failing else None,
    }


def _refresh_schedule_fields(podcast) -> dict:
    """When the background loop will next fetch this feed, how long it waits and why (upstream feeds only)."""
    scheduled = has_upstream(podcast)
    return {
        'nextRefreshAt': podcast.get('next_refresh_at') if scheduled else None,
        'refreshIntervalSeconds': podcast.get('refresh_interval_seconds') if scheduled else None,
        'refreshIntervalReason': podcast.get('refresh_interval_reason') if scheduled else None,
        'consecutiveRefreshFailures': podcast.get('refresh_failure_count') or 0,
        'lastRefreshOkAt': (podcast.get('last_refresh_ok_at') or podcast.get('last_checked_at'))
        if scheduled else None,
    }


def _refresh_state_fields(podcast) -> dict:
    """Raw scheduler inputs for the single-feed response, passed through as stored."""
    return {
        'lastRefreshAttemptAt': podcast.get('last_refresh_attempt_at'),
        'lastRefreshFailureAt': podcast.get('last_refresh_failure_at'),
        'retryAfterUntil': podcast.get('retry_after_until'),
        'httpHintSeconds': podcast.get('http_hint_seconds'),
        'updateHintSeconds': podcast.get('update_hint_seconds'),
        'feedComplete': bool(podcast.get('feed_complete')),
        'parseFailureCount': podcast.get('parse_failure_count') or 0,
        'lastParseFailureAt': podcast.get('last_parse_failure_at'),
        'channelMetadataAt': podcast.get('channel_metadata_at'),
        'artworkFailureState': podcast.get('artwork_failure_state'),
    }


def _slug_from_url_path(source_url: str) -> str | None:
    # Final-resort slug when neither an OPML title nor an RSS <title> exists. Strips
    # ``.xml``/``.rss`` suffixes; returns None if the URL has no usable path or hostname.
    parsed = urlparse(source_url)
    slug_base = parsed.path.strip('/').split('/')[-1] or parsed.netloc
    slug_base = slug_base.replace('.xml', '').replace('.rss', '')
    candidate = make_slug(slug_base) if slug_base else None
    # A purely-numeric path segment (e.g. a feed id like /1411126.rss) makes a
    # meaningless slug; return None so the caller asks the user for one rather
    # than committing a numeric slug (feeds-api-1).
    if candidate and candidate.isdigit():
        return None
    return candidate


# Local feed p20_channel_json validation. Tag -> allowed attr keys, taken from
# local_feed_builder's own whitelist so this never invents a shape the builder doesn't render.
def _p20_tag_attrs() -> dict:
    return {
        'funding': local_feed_builder._FUNDING_ATTRS,
        'person': local_feed_builder._PERSON_ATTRS,
        'license': local_feed_builder._LICENSE_ATTRS,
        'location': local_feed_builder._LOCATION_ATTRS,
        'txt': local_feed_builder._TXT_ATTRS,
    }


_P20_URL_ATTRS = ('url', 'href')
_P20_URL_RE = re.compile(r'^https?://', re.IGNORECASE)

# podcast:podroll remoteItem entries. feedGuid is the only required attr
# (podcastindex namespace); standard 8-4-4-4-12 hex UUID shape, case
# insensitive since the spec doesn't mandate lowercase.
_P20_PODROLL_MAX = 50
_P20_FEED_GUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE)

# Scalar (non-list-tag) p20 keys: medium and locked (with optional owner email) are
# editable; guid is minted once at creation and rejected outright with 400 rather than
# silently dropped, so a client relying on a guid write finds out.
_P20_MEDIUM_VALUES = ('podcast', 'music', 'video', 'film', 'audiobook',
                      'newsletter', 'blog')
_P20_LOCKED_VALUES = ('yes', 'no')
_P20_LOCKED_OWNER_MAX = 200
# Basic shape check, not full RFC 5322 validation; enough to catch fat-finger input
# (podcast:locked's owner attribute is a contact email).
# Dot-free domain labels keep the match linear (CodeQL py/polynomial-redos).
_P20_EMAIL_RE = re.compile(r'^[^@\s]+@(?:[^@\s.]+\.)+[^@\s.]+$')
_P20_SCALAR_KEYS = ('medium', 'locked', 'locked_owner')


def _validate_p20_scalar(key, value):
    """Validate one scalar p20 key; returns (cleaned_value_or_None, error).

    A cleaned None with no error is a delete sentinel, not "omit this key": medium/locked
    always need a valid whitelisted string, but a blank/null locked_owner means "clear the
    stored owner". Callers must keep None in the cleaned dict and strip it at merge time;
    dropping it here would look the same as the client not sending the key.
    """
    if key == 'medium':
        if not isinstance(value, str) or value not in _P20_MEDIUM_VALUES:
            return None, f"p20.medium must be one of: {', '.join(_P20_MEDIUM_VALUES)}"
        return value, None
    if key == 'locked':
        if not isinstance(value, str) or value not in _P20_LOCKED_VALUES:
            return None, "p20.locked must be 'yes' or 'no'"
        return value, None
    # locked_owner
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, 'p20.locked_owner must be a string'
    owner = value.strip()
    if not owner:
        return None, None
    if len(owner) > _P20_LOCKED_OWNER_MAX:
        return None, f'p20.locked_owner must be {_P20_LOCKED_OWNER_MAX} characters or fewer'
    if not _P20_EMAIL_RE.match(owner):
        return None, 'p20.locked_owner must look like an email address'
    return owner, None


def _validate_p20_items(tag, items, allowed_attrs):
    """Validate one podcast:{tag} item list against the ``{'text': str, <attr>: str}``
    shape build_local_feed_xml expects; returns (cleaned_items, error).
    """
    if not isinstance(items, list):
        return None, f'p20.{tag} must be a list'
    cleaned = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            return None, f'p20.{tag}[{i}] must be an object'
        cleaned_item = {}
        text = item.get('text')
        if text is not None:
            if not isinstance(text, str):
                return None, f'p20.{tag}[{i}].text must be a string'
            cleaned_item['text'] = text
        for attr in allowed_attrs:
            if attr not in item:
                continue
            val = item[attr]
            if not isinstance(val, str):
                return None, f'p20.{tag}[{i}].{attr} must be a string'
            if attr in _P20_URL_ATTRS and val and not _P20_URL_RE.match(val):
                return None, f'p20.{tag}[{i}].{attr} must start with http:// or https://'
            cleaned_item[attr] = val
        if tag == 'funding' and not cleaned_item.get('url'):
            return None, f'p20.funding[{i}] requires a url'
        if tag == 'person' and not cleaned_item.get('text'):
            return None, f'p20.person[{i}] requires a name (text)'
        cleaned.append(cleaned_item)
    return cleaned, None


def _validate_p20_podroll(items):
    """Validate a podcast:podroll remoteItem list; returns (cleaned_items, error).

    Items are ``{feedGuid, feedUrl?, itemGuid?, medium?}``. feedGuid is required and must
    look like a UUID; feedUrl must start http(s):// when present; medium must be in
    _P20_MEDIUM_VALUES. Unknown keys are dropped, as in _validate_p20_items.
    """
    if not isinstance(items, list):
        return None, 'p20.podroll must be a list'
    if len(items) > _P20_PODROLL_MAX:
        return None, f'p20.podroll must have at most {_P20_PODROLL_MAX} entries'
    cleaned = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            return None, f'p20.podroll[{i}] must be an object'
        feed_guid = item.get('feedGuid')
        if not isinstance(feed_guid, str) or not _P20_FEED_GUID_RE.match(feed_guid.strip()):
            return None, f'p20.podroll[{i}].feedGuid must be a valid UUID'
        cleaned_item = {'feedGuid': feed_guid.strip()}

        feed_url = item.get('feedUrl')
        if feed_url is not None:
            if not isinstance(feed_url, str):
                return None, f'p20.podroll[{i}].feedUrl must be a string'
            feed_url = feed_url.strip()
            # Blank-after-strip counts as "not sent" (dropped, not an error), like
            # feedGuid/itemGuid, so a blank optional field never stores an empty string.
            if feed_url:
                if not _P20_URL_RE.match(feed_url):
                    return None, f'p20.podroll[{i}].feedUrl must start with http:// or https://'
                cleaned_item['feedUrl'] = feed_url

        item_guid = item.get('itemGuid')
        if item_guid is not None:
            if not isinstance(item_guid, str):
                return None, f'p20.podroll[{i}].itemGuid must be a string'
            item_guid = item_guid.strip()
            if item_guid:
                cleaned_item['itemGuid'] = item_guid

        medium = item.get('medium')
        if medium is not None:
            if medium not in _P20_MEDIUM_VALUES:
                return None, (f"p20.podroll[{i}].medium must be one of: "
                              f"{', '.join(_P20_MEDIUM_VALUES)}")
            cleaned_item['medium'] = medium

        cleaned.append(cleaned_item)
    return cleaned, None


def _validate_p20(value):
    """Validate a client-supplied p20 channel-extras object; returns (cleaned_dict, error).

    None/absent clears to {}. Accepts the list-tag keys (funding/person/license/location/
    txt), the podroll list (validated separately; its shape differs), and the scalars
    medium/locked/locked_owner. 'guid' is minted at creation and never client-settable.

    A None under 'locked_owner' is a delete sentinel (blank or null clears the stored
    owner): merge with `_apply_p20_merge`, since a bare dict-merge would store a JSON null.
    """
    if value is None:
        return {}, None
    if not isinstance(value, dict):
        return None, 'p20 must be an object'
    tag_attrs = _p20_tag_attrs()
    cleaned = {}
    for key, val in value.items():
        if key == 'guid':
            return None, 'p20.guid is immutable and cannot be set'
        if key in _P20_SCALAR_KEYS:
            cleaned_val, err = _validate_p20_scalar(key, val)
            if err:
                return None, err
            # None is the delete sentinel (see _validate_p20_scalar): kept in `cleaned` so the
            # merge sites can tell "clear this key" from "the client never sent this key".
            cleaned[key] = cleaned_val
            continue
        if key == 'podroll':
            cleaned_items, err = _validate_p20_podroll(val)
            if err:
                return None, err
            cleaned[key] = cleaned_items
            continue
        if key not in tag_attrs:
            return None, f"p20: unknown tag '{key}'"
        cleaned_items, err = _validate_p20_items(key, val, tag_attrs[key])
        if err:
            return None, err
        cleaned[key] = cleaned_items
    return cleaned, None


def _apply_p20_merge(base: dict, cleaned: dict) -> dict:
    """Merge a `_validate_p20` result onto a base p20_channel_json dict, resolving delete sentinels.

    A plain `{**base, **cleaned}` would store JSON `null` for a cleared key; this drops any
    key whose merged value is None so the feed builder never sees a stray null.
    """
    merged = {**base, **cleaned}
    return {k: v for k, v in merged.items() if v is not None}


# PATCH fields that only make sense on a local feed (no upstream RSS to
# derive title/author/explicit/categories/p20 extras from).
_LOCAL_ONLY_FIELDS = ('title', 'author', 'explicit', 'categories', 'p20')
_YT_EDITABLE = frozenset({'author', 'explicit', 'categories'})


def _validate_local_categories(value):
    """Validate a local feed's categories list; returns (json_str_or_None, error).
    None clears categories (stored NULL)."""
    if value is None:
        return None, None
    if not isinstance(value, list) or not all(isinstance(c, str) for c in value):
        return None, 'categories must be an array of strings or null'
    return json.dumps(value), None


logger = logging.getLogger('podcast.api')


# ========== Feed Endpoints ==========

def _reserved_slug_text(slug):
    return f'"{slug}" is reserved for the {slug} feed'


def _public_feed_url(slug, key):
    """Subscribable feed URL, carrying ?key= while feed auth is enabled."""
    return modified_feed_url(served_base_url(allow_loopback=False), slug, key)


def _podcast_base_json(podcast, feed_url, db, feed_auth_key, global_actions=None) -> dict:
    """Build shared feed response fields, optionally reusing global actions."""
    resolved_actions = db.resolve_segment_actions(podcast['slug'], podcast, global_actions=global_actions)
    ad_chapters_enabled, ad_chapter_categories = ad_chapter_compat_view(resolved_actions)
    return {
        'slug': podcast['slug'],
        'feedType': podcast.get('feed_type', 'subscribed'),
        'ownsEpisodeRows': owns_episode_rows(podcast),
        'bulkDeleteRemovesEpisodes': bulk_delete_removes_episodes(podcast),
        'audiobookshelfSyncExcluded': bool(podcast.get('abs_sync_excluded')),
        'title': podcast['title'] or podcast['slug'],
        'titleOverride': podcast.get('title_override'),
        'descriptionOverride': podcast.get('description_override'),
        'downloadUserAgentOverride': podcast.get('download_user_agent_override'),
        'feedUserAgentOverride': podcast.get('feed_user_agent_override'),
        'detectionNotes': podcast.get('detection_notes'),
        'chapterNotes': podcast.get('chapter_notes'),
        # Local-only metadata (_LOCAL_ONLY_FIELDS gates PATCH writes to local feeds; a
        # subscribed feed just never has them set). Echoed back so a client that reseeds its
        # edit form from a refetched feed does not see saved values revert to blank.
        'author': podcast.get('author'),
        'explicit': _deserialize_nullable_bool(podcast.get('explicit')),
        'categories': _deserialize_categories(podcast.get('categories')),
        'p20': _deserialize_p20_channel(podcast.get('p20_channel_json')),
        'detectionMode': podcast.get('detection_mode'),
        'chaptersMode': podcast.get('chapters_mode'),
        'showNotesChapters': resolve_show_notes_chapters(podcast),
        'differentialFetchMode': (
            podcast.get('differential_fetch_mode')
            if podcast.get('differential_fetch_mode') in ('auto', 'on', 'off')
            else 'inherit'),
        'chaptersInNotes': podcast.get('chapters_in_notes'),
        'reviewLinksInNotes': podcast.get('review_links_in_notes'),
        'processingSummaryInNotes': podcast.get('processing_summary_in_notes'),
        'usePublisherAssets': podcast.get('use_publisher_assets'),
        # Compatibility fields (spec 1.4): derived from the feed's resolved
        # segment actions, not the retired ad_chapters_enabled_override /
        # ad_chapter_categories_override columns.
        'adChaptersEnabled': ad_chapters_enabled,
        'adChapterCategories': ad_chapter_categories,
        'queuePriority': _serialize_queue_priority(podcast.get('queue_priority')),
        'queueOrder': podcast.get('queue_order'),
        'lowAdYieldAction': podcast.get('low_ad_yield_action'),
        'episodeLogs': podcast.get('episode_logs'),
        'titleSkipPatterns': _deserialize_skip_patterns(podcast.get('title_skip_patterns')),
        'titleIncludePatterns': _deserialize_skip_patterns(podcast.get('title_include_patterns')),
        'descriptionSkipPatterns': _deserialize_skip_patterns(podcast.get('description_skip_patterns')),
        'descriptionTrimPattern': podcast.get('description_trim_pattern'),
        'descriptionTrimMode': podcast.get('description_trim_mode') or TO_END,
        'titleSkipAction': podcast.get('title_skip_action') or 'serve_original',
        'minDurationSeconds': podcast.get('min_duration_seconds'),
        'maxDurationSeconds': podcast.get('max_duration_seconds'),
        'segmentCategoryActions': _deserialize_json_map(
            podcast.get('segment_category_actions')),
        'segmentOverrideActions': _deserialize_json_map(
            podcast.get('segment_override_actions')),
        'processingMode': resolve_feed_processing_mode(podcast),
        'directModeAllowed': direct_mode_allowed(podcast),
        'cueOnlySafety': podcast.get('cue_only_safety'),
        **_cue_override_fields(podcast),
        'sourceUrl': podcast['source_url'],
        'feedUrl': feed_url,
        'remoteFeedUrl': remote_feed_url_for(db, podcast['slug'], feed_auth_key),
        'statusCounts': _status_counts(podcast),
        'awaitingApprovalCount': podcast.get('awaiting_approval_count') or 0,
        'networkId': podcast.get('network_id'),
        'daiPlatform': podcast.get('dai_platform') or None,
        'daiPlatformHint': podcast.get('dai_platform_hint') or None,
        'daiPlatformOverride': podcast.get('dai_platform_override') or None,
        'sourceGuid': podcast.get('source_guid'),
        'sourceGuidStatus': podcast.get('source_guid_status'),
        'maxEpisodes': podcast.get('max_episodes'),
        'onlyExposeProcessedEpisodes': _deserialize_nullable_bool(podcast.get('only_expose_processed_episodes')),
        'retentionDaysOverride': podcast.get('retention_days_override'),
        'keepOriginalAudioOverride': _deserialize_nullable_bool(podcast.get('keep_original_audio_override')),
        'youtubeSourceKind': podcast.get('youtube_source_kind'),
        'prefixTitlesWithChannel': oneoffs_title_prefix_enabled(podcast) if is_oneoffs_feed(podcast) else None,
        'youtubeSourceId': podcast.get('youtube_source_id'),
        'youtubeSourceUrl': youtube_source_link(podcast) if is_youtube_feed(podcast) else None,
        'youtubeIncludeShorts': _deserialize_nullable_bool(podcast.get('youtube_include_shorts')),
        'ytProcessDelayMinutesOverride': podcast.get('yt_process_delay_minutes_override'),
        'ytProbeAttemptsOverride': podcast.get('yt_probe_attempts_override'),
        'ytProbeIntervalMinutesOverride': podcast.get('yt_probe_interval_minutes_override'),
        'ytLlmFallbackOverride': _deserialize_nullable_bool(podcast.get('yt_llm_fallback_override')),
        'ytCeilingLlmFallbackOverride': _deserialize_nullable_bool(podcast.get('yt_ceiling_llm_fallback_override')),
        'ytLlmOnTopOverride': _deserialize_nullable_bool(podcast.get('yt_llm_on_top_override')),
        'ytCaptionsOverride': _deserialize_nullable_bool(podcast.get('yt_captions_override')),
        'ytHidePrivateOverride': _deserialize_nullable_bool(podcast.get('yt_hide_private_override')),
        'ytTranscribeOverride': _deserialize_nullable_bool(podcast.get('yt_transcribe_override')),
    }


def _podping_context(db):
    """(enabled, is-this-domain-active) for a whole list of feeds. One set load
    amortizes over every feed."""
    if not db.get_setting_bool('podping_enabled', False):
        return False, lambda domain: False
    active = db.get_active_podping_domains(PODPING_HOST_ACTIVE_DAYS)
    return True, lambda domain: domain in active


def _podping_context_for_feed(db):
    """Same for one feed: an indexed lookup rather than the whole active set."""
    if not db.get_setting_bool('podping_enabled', False):
        return False, lambda domain: False
    return True, lambda domain: db.is_podping_domain_active(
        domain, PODPING_HOST_ACTIVE_DAYS)


def _podping_coverage(podcast, enabled, host_is_active):
    """Why this feed is or is not covered by podping, most specific first.

    None when the listener is off instance-wide (a global setting, not a fact about this
    feed) or the feed has no upstream that could ping. The UI only distinguishes received
    from everything else; the finer states serve API consumers and diagnostics.
    """
    if not enabled or not has_upstream_audio(podcast):
        return None
    if podcast.get('podping_uses') == 0:
        return 'declined'
    if podcast.get('last_podping_at'):
        return 'received'
    if podcast.get('podping_uses') == 1:
        return 'declared'
    domain = feed_url_domain(podcast.get('source_url') or '')
    return 'host_active' if domain and host_is_active(domain) else 'unseen'


def _feed_artwork_url(podcast) -> str:
    """Versioned proxy path when we hold the file, else an https publisher URL."""
    proxied = public_path(f"/api/v1/feeds/{podcast['slug']}/artwork")
    version = get_storage().artwork_mtime_ns(podcast['slug'])
    if version is not None:
        return f"{proxied}?v={version}"
    upstream = podcast.get('artwork_url') or ''
    return upstream if upstream.startswith('https://') else proxied


def _podcast_listing_fields(podcast, podping, dormant_days=None) -> dict:
    """Extra fields shared by the feed list and detail responses (not PATCH)."""
    enabled, host_is_active = podping
    # The recents row owns no episodes; its counts are its membership.
    recents_total = (get_database().count_recent_processed_episodes(recents_cutoff(podcast))
                     if is_recents_feed(podcast) else None)
    declaration = PodcastMixin._podping_declaration_from_row(podcast)
    return {
        # The proxy whenever we hold the file. A cover rejected at cache time has nothing
        # to serve, so fall back to the publisher's URL, but only over https (an http:// image
        # in an https page is blocked and renders as a placeholder).
        'artworkUrl': _feed_artwork_url(podcast),
        # Explicit "do we hold a file" signal: artworkUrl is never falsy (it falls back to
        # the proxy path), so clients had no reliable field and resorted to a HEAD probe.
        'hasArtwork': get_storage().has_artwork(podcast['slug']),
        'episodeCount': recents_total if recents_total is not None else podcast.get('episode_count', 0),
        'processedCount': recents_total if recents_total is not None else podcast.get('processed_count', 0),
        'lastRefreshed': podcast.get('last_checked_at'),
        'lastFeedRequestAt': podcast.get('last_feed_request_at'),
        'dormant': get_database().is_feed_dormant(podcast, dormant_days),
        'lastPodpingAt': podcast.get('last_podping_at'),
        'podpingCoverage': _podping_coverage(podcast, enabled, host_is_active),
        'podpingUses': declaration['uses_podping'],
        'podpingHiveAccounts': declaration['hive_accounts'],
        'podpingCheckedAt': podcast.get('podping_checked_at'),
        **_refresh_error_fields(podcast),
        **_refresh_schedule_fields(podcast),
        'createdAt': podcast.get('created_at'),
    }


def get_feeds_export_list(db) -> list[dict]:
    """All feeds with override fields, unpaginated, for GET /system/config-export."""
    feed_auth_key = get_feed_auth_key(db)
    podping = _podping_context(db)
    global_actions = db.resolve_global_segment_actions()
    dormant_days = resolve_dormant_feed_days(db)
    feeds = []
    for podcast in db.get_all_podcasts():
        feed_url = _public_feed_url(podcast['slug'], feed_auth_key)
        entry = {
            **_podcast_base_json(podcast, feed_url, db, feed_auth_key, global_actions=global_actions),
            **_podcast_listing_fields(podcast, podping, dormant_days),
            'lastEpisodeDate': podcast.get('last_episode_date'),
            # Upstream RSS URL the instance polls, explicit for bug reports
            # about a host serving bad RSS (redact_config strips credentials).
            'sourceFeedUrl': podcast.get('source_url'),
        }
        # author/p20 are identity metadata (Podcasting 2.0 owner/lock), not config.
        entry.pop('author', None)
        entry.pop('p20', None)
        feeds.append(entry)
    return feeds


_FEEDS_DEFAULT_LIMIT = 50
_FEEDS_MAX_LIMIT = 200
_LATEST_EPISODES_DEFAULT_PER_FEED = 3
_LATEST_EPISODES_MAX_PER_FEED = 20

# Dashboard sort options, with the direction each one reads as by default.
_FEEDS_SORT_DEFAULT_DIR = {'recent': 'desc', 'title': 'asc'}
_FEEDS_SORT_DIRS = ('asc', 'desc')


def _feed_sort_title(podcast: dict) -> str:
    """The name the UI renders, so the order matches the visible list."""
    return (podcast.get('title_override') or podcast.get('title')
            or podcast['slug']).casefold()


def _sort_podcasts(podcasts: list[dict], sort_by: str, sort_dir: str) -> list[dict]:
    """Order the whole feed list so a page is a slice of the sorted list.
    Slug breaks every tie, so paging cannot duplicate or skip a feed."""
    reverse = sort_dir == 'desc'
    if sort_by == 'title':
        return sorted(podcasts, key=lambda p: (_feed_sort_title(p), p['slug']), reverse=reverse)
    return sorted(podcasts, key=lambda p: (p.get('last_episode_date') or '', p['slug']),
                  reverse=reverse)


def _episode_summary_json(ep, *, slug, is_local, storage, job_states,
                          filters=None) -> dict:
    """Bounded per-feed episode projection for the /feeds listing.

    Reuses the episode-list serializer so the dashboard matches /feeds/<slug>/episodes.
    Trimmed to what the card renders, plus the hold, pass-through and error signals.
    """
    base = _episode_base_json(
        ep, slug=slug, is_local=is_local, storage=storage,
        filters=filters)
    description = ep.get('description')
    return {
        'id': base['id'],
        'title': base['title'],
        'author': base['author'],
        'published': base['published'],
        'createdAt': base['createdAt'],
        'processedAt': base['processedAt'],
        'duration': base['duration'],
        'status': base['status'],
        'jobState': _job_state(ep['status'], job_states.get((slug, ep['episode_id']))),
        'artworkUrl': base['artworkUrl'],
        'artworkThumbUrl': base['artworkThumbUrl'],
        'error': base['error'],
        'pendingReviewCount': base['pendingReviewCount'],
        'titleSkipped': base['titleSkipped'],
        'descriptionSkipped': base['descriptionSkipped'],
        'durationSkipped': base['durationSkipped'],
        'passthroughEnabled': base['passthroughEnabled'],
        'processedMode': base['processedMode'],
        **({'transcriptAvailable': base['transcriptAvailable']}
           if 'transcriptAvailable' in base else {}),
        'hasBeenProcessed': base['hasBeenProcessed'],
        'audioRemoved': base['audioRemoved'],
        'description': truncate(description, 200) if description else None,
    }


@api.route('/feeds/problems', methods=['GET'])
@log_request
def get_feed_problems():
    """Feeds whose refresh keeps failing, with a plain-language reason and a host-only address."""
    rows = get_database().get_feed_problems(FEED_REFRESH_FAILURE_ALERT_THRESHOLD)
    problems = []
    for row in rows:
        stored = row.get('last_refresh_error_kind')
        kind = (stored if stored not in (None, 'unknown')
                else feed_problems.classify_text(row.get('last_refresh_error')))
        problems.append({
            'slug': row['slug'],
            'title': row.get('title') or row['slug'],
            'host': safe_url_for_log(row.get('source_url') or ''),
            'consecutiveFailures': row.get('refresh_failure_count') or 0,
            'errorKind': kind,
            'message': feed_problems.KIND_MESSAGES.get(kind, feed_problems.KIND_MESSAGES['unknown']),
            'detail': feed_problems.scrub_detail(row.get('last_refresh_error')),
            'failingSince': row.get('last_refresh_error_at'),
            'lastSuccessAt': row.get('last_refresh_ok_at') or row.get('last_checked_at'),
            'nextRetryAt': row.get('next_refresh_at'),
        })
    return json_response({'problems': problems, 'count': len(problems),
                          'threshold': FEED_REFRESH_FAILURE_ALERT_THRESHOLD})


@api.route('/feeds', methods=['GET'])
@log_request
def list_feeds():
    """List all podcast feeds with metadata.

    Bare (no page/limit) stays unbounded for all-feeds consumers. includeLatestEpisodes
    adds a per-feed episode projection via one windowed query. sortBy orders the whole
    list before slicing.
    """
    db = get_database()

    sort_by = request.args.get('sortBy')
    if sort_by is not None and sort_by not in _FEEDS_SORT_DEFAULT_DIR:
        return error_response(
            f"sortBy must be one of {', '.join(sorted(_FEEDS_SORT_DEFAULT_DIR))}", 400)
    sort_dir = request.args.get('sortDir') or (
        _FEEDS_SORT_DEFAULT_DIR.get(sort_by or '', 'desc'))
    if sort_dir not in _FEEDS_SORT_DIRS:
        return error_response("sortDir must be 'asc' or 'desc'", 400)

    followers = request.args.get('followers')
    if followers not in (None, FOLLOWERS_NONE):
        return error_response("followers must be 'none'", 400)

    def whole_list():
        podcasts = db.get_all_podcasts()
        if followers:
            unfollowed = db.get_unfollowed_podcast_ids()
            podcasts = [p for p in podcasts if p['id'] in unfollowed]
        return _sort_podcasts(podcasts, sort_by, sort_dir) if sort_by else podcasts

    limit_param = request.args.get('limit', type=int)
    page_param = request.args.get('page', type=int)
    if limit_param is None and page_param is None:
        podcasts = whole_list()
        total = len(podcasts)
        limit = total
        page = 1
    else:
        limit = min(max(1, limit_param or _FEEDS_DEFAULT_LIMIT), _FEEDS_MAX_LIMIT)
        page = max(1, page_param or 1)
        offset = (page - 1) * limit
        if sort_by or followers:
            # The paged query orders by created_at only, so an explicit sort or a filter
            # is applied to the full list and the page taken from that.
            ordered = whole_list()
            total = len(ordered)
            podcasts = ordered[offset:offset + limit]
        else:
            podcasts, total = db.get_podcasts_page(limit, offset)
    follower_counts = db.get_follower_counts([p['id'] for p in podcasts])

    feed_auth_key = get_feed_auth_key(db)
    podping = _podping_context(db)
    global_actions = db.resolve_global_segment_actions()

    include_latest = request.args.get('includeLatestEpisodes', '').lower() == 'true'
    episodes_per_feed = min(
        max(1, request.args.get('episodesPerFeed', _LATEST_EPISODES_DEFAULT_PER_FEED, type=int)),
        _LATEST_EPISODES_MAX_PER_FEED)
    latest_by_podcast = {}
    job_states = {}
    storage = None
    if include_latest and podcasts:
        storage = get_storage()
        podcast_ids = [p['id'] for p in podcasts]
        latest_by_podcast = db.get_latest_episodes_for_podcasts(podcast_ids, episodes_per_feed)
        all_episode_ids = [ep['episode_id'] for eps in latest_by_podcast.values() for ep in eps]
        job_states = db.get_episode_job_states(all_episode_ids)

    dormant_days = resolve_dormant_feed_days(db)
    feeds = []
    for podcast in podcasts:
        feed_url = _public_feed_url(podcast['slug'], feed_auth_key)

        feed_json = {
            **_podcast_base_json(podcast, feed_url, db, feed_auth_key, global_actions=global_actions),
            **_podcast_listing_fields(podcast, podping, dormant_days),
            'lastEpisodeDate': podcast.get('last_episode_date'),
            'followerCount': follower_counts[podcast['id']],
        }
        if include_latest:
            feed_json['latestEpisodes'] = [
                _episode_summary_json(
                    ep, slug=podcast['slug'], is_local=is_local_feed(podcast),
                    storage=storage, job_states=job_states,
                    filters=podcast)
                for ep in latest_by_podcast.get(podcast['id'], [])
            ]
        feeds.append(feed_json)

    total_pages = math.ceil(total / limit) if total and limit else 1
    return json_response({
        'feeds': feeds,
        'total': total,
        'totalPages': total_pages,
        'page': page,
        'limit': limit,
        'offset': (page - 1) * limit,
        # "All feeds fresh as of T": the oldest last_checked_at across
        # subscribed feeds, or null while any has never been refreshed.
        'lastRefreshCompletedAt': db.get_feeds_min_last_checked_at(),
    })


def _add_recents_feed(data, db):
    title = data.get('title')
    if title is not None and not isinstance(title, str):
        return error_response('title must be a string', 400)
    title = (title or 'Recents').strip() or 'Recents'
    description = data.get('description')
    if description is not None and not isinstance(description, str):
        return error_response('description must be a string', 400)
    try:
        db.create_podcast(RECENTS_SLUG, 'recents://', title, feed_type='recents')
    except sqlite3.IntegrityError:
        return error_response('A recents feed already exists', 409)
    if description:
        db.update_podcast(RECENTS_SLUG, description=description)
    if RECENTS_ARTWORK_PATH.exists():
        get_storage().save_artwork(RECENTS_SLUG, RECENTS_ARTWORK_PATH.read_bytes(), 'image/png')
    from main_app.feeds import invalidate_feed_cache, rebuild_served_rss
    rebuild_served_rss(RECENTS_SLUG)
    invalidate_feed_cache()
    key = get_feed_auth_key(db)
    return json_response({
        'slug': RECENTS_SLUG, 'feedType': 'recents',
        'feedUrl': _public_feed_url(RECENTS_SLUG, key),
        'remoteFeedUrl': remote_feed_url_for(db, RECENTS_SLUG, key),
        'message': 'Recents feed created',
    }, 201)


def _add_local_feed(data, db):
    """Create a local (imported-archive) feed: no upstream URL or fetch, metadata comes
    from the request body."""
    title = data.get('title')
    if not isinstance(title, str) or not title.strip():
        return error_response('title is required', 400)
    title = title.strip()

    slug = (data.get('slug') or '').strip() or make_slug(title)
    if not slug:
        return error_response(
            "Could not derive a slug from the title. Provide a 'slug' in the request.",
            400,
        )
    if not is_valid_slug(slug):
        return error_response(
            f'Invalid slug "{slug}": use lowercase letters, digits and hyphens '
            '(max 200 chars), not a reserved word.',
            400,
        )

    if slug in BUILTIN_FEED_SLUGS:
        return error_response(_reserved_slug_text(slug), 400)
    existing = db.get_podcast_row(slug)
    if existing:
        return error_response(f'Feed with slug "{slug}" already exists', 409)

    p20_val, p20_err = _validate_p20(data.get('p20'))
    if p20_err:
        return error_response(p20_err, 400)

    author = data.get('author')
    if author is not None and not isinstance(author, str):
        return error_response('author must be a string', 400)

    explicit_val = None
    if 'explicit' in data:
        explicit_val, explicit_err = _normalize_cue_bool_override(data['explicit'], 'explicit')
        if explicit_err:
            return error_response(explicit_err, 400)

    categories_val = None
    if 'categories' in data:
        categories_val, cat_err = _validate_local_categories(data['categories'])
        if cat_err:
            return error_response(cat_err, 400)

    description = data.get('description')
    if description is not None and not isinstance(description, str):
        return error_response('description must be a string', 400)

    max_ep_val = None
    if 'maxEpisodes' in data:
        max_ep_val, max_ep_err = _normalize_max_episodes(data['maxEpisodes'], True)
        if max_ep_err:
            return error_response(max_ep_err, 400)

    try:
        db.create_podcast(slug, f'local://{slug}', title, feed_type='local')

        feed_auth_key = get_feed_auth_key(db)
        feed_url = _public_feed_url(slug, feed_auth_key)
        # guid is minted once here and never regenerated (see compute_feed_guid on why the
        # algorithm must never change). medium/locked default here, but a validated
        # client-supplied p20 is layered on top and wins ("accept these keys at create too,
        # merged over the minted defaults"); guid is applied last so nothing overrides it.
        minted_guid = compute_feed_guid(feed_url)
        channel_json = _apply_p20_merge({'medium': 'podcast', 'locked': 'yes'}, p20_val)
        channel_json['guid'] = minted_guid
        db.update_podcast(slug, p20_channel_json=json.dumps(channel_json))

        if author is not None:
            db.update_podcast(slug, author=author)
        if 'explicit' in data:
            db.update_podcast(slug, explicit=explicit_val)
        if categories_val is not None:
            db.update_podcast(slug, categories=categories_val)
        if description is not None:
            db.update_podcast(slug, description=description)
        if 'maxEpisodes' in data:
            db.update_podcast(slug, max_episodes=max_ep_val)

        from main_app.feeds import invalidate_feed_cache
        invalidate_feed_cache()

        local_feed_builder.rebuild_local_feed(slug)

        logger.info(f"Created new local feed: {slug}")
        webhook_service.fire_feed_library_event(
            webhook_service.EVENT_FEED_ADDED, slug, title or slug, 'local', None)
        return json_response({
            'slug': slug,
            'feedType': 'local',
            'feedUrl': feed_url,
            'remoteFeedUrl': remote_feed_url_for(db, slug, feed_auth_key),
            'message': 'Local feed created successfully',
        }, 201)
    except Exception:
        logger.exception("Failed to add local feed")
        return error_response('Failed to add local feed', 500)


def youtube_channel_json(feed_url):
    return json.dumps({'medium': 'podcast', 'locked': 'yes', 'guid': compute_feed_guid(feed_url)})


def _add_youtube_feed(data, db):
    """Create a YouTube playlist, channel or video feed; its first listing runs in the background after the response."""
    if not youtube_enabled(db):
        return error_response('YouTube feeds are disabled in Settings', 400)
    kind = data.get('sourceKind')
    source_id = str(data.get('sourceId') or '').strip()
    if kind == 'video':
        valid = bool(yt_urls.VIDEO_ID.match(source_id))
    else:
        parsed = yt_urls.parse(source_id)
        valid = kind in ('playlist', 'channel') and parsed is not None and (parsed.kind, parsed.id) == (kind, source_id)
    if not valid:
        return error_response('sourceKind must be playlist, channel or video with a valid sourceId', 400)
    title = data.get('title')
    if not isinstance(title, str) or not title.strip():
        return error_response('title is required', 400)
    title = title.strip()
    slug = (data.get('slug') or '').strip() or make_slug(title)
    if not slug or not is_valid_slug(slug) or slug in BUILTIN_FEED_SLUGS:
        return error_response(f'Invalid slug "{slug}"', 400)
    if db.get_podcast_row(slug):
        return error_response(f'Feed with slug "{slug}" already exists', 409)
    canonical = yt_urls.canonical_source_url(kind, source_id)
    if any(p['source_url'] == canonical for p in db.get_podcast_feed_urls()):
        return error_response('This YouTube source is already added', 409)
    include_shorts = None
    if 'includeShorts' in data:
        include_shorts, err = _normalize_cue_bool_override(data['includeShorts'], 'includeShorts')
        if err:
            return error_response(err, 400)
    description = data.get('description')
    if description is not None and not isinstance(description, str):
        return error_response('description must be a string', 400)
    author = data.get('author')
    if author is not None and not isinstance(author, str):
        return error_response('author must be a string', 400)
    max_ep = None
    if 'maxEpisodes' in data:
        max_ep, err = _normalize_max_episodes(data['maxEpisodes'], False)
        if err:
            return error_response(err, 400)
    mode_updates = {}
    if 'processingMode' in data:
        mode_updates, err = _normalize_create_processing_mode(data['processingMode'])
        if err:
            return error_response(err, 400)
        if data['processingMode'] == PROCESSING_MODE_DIRECT:
            return error_response(_DIRECT_SUBSCRIBED_ONLY, 400)
    try:
        feed_auth_key = get_feed_auth_key(db)
        feed_url = _public_feed_url(slug, feed_auth_key)
        updates = {'youtube_source_kind': kind, 'youtube_source_id': source_id,
                   'youtube_include_shorts': include_shorts, 'p20_channel_json': youtube_channel_json(feed_url)}
        if description is not None:
            updates['description'] = description
        if author and author.strip():
            updates['author'] = author.strip()
        auto_process = _serialize_auto_process(data.get('autoProcessOverride'))
        if auto_process is not None:
            updates['auto_process_override'] = auto_process
        if max_ep is not None:
            updates['max_episodes'] = max_ep
        if 'onlyExposeProcessedEpisodes' in data:
            updates['only_expose_processed_episodes'] = _serialize_nullable_bool(
                data['onlyExposeProcessedEpisodes'])
        updates.update(mode_updates)
        with db.transaction() as conn:
            db.create_podcast(slug, canonical, title, feed_type='youtube', conn=conn,
                              backfill_pending=True)
            db.update_podcast(slug, conn=conn, **updates)
        if data.get('artworkUrl'):
            get_storage().download_artwork(slug, [data['artworkUrl']])
        from main_app.feeds import invalidate_feed_cache, refresh_single_feed
        invalidate_feed_cache()
        threading.Thread(target=run_context.run_in_worker_thread(refresh_single_feed), args=(slug,),
                         daemon=True).start()
        logger.info(f"Created new YouTube feed: {slug}")
        webhook_service.fire_feed_library_event(
            webhook_service.EVENT_FEED_ADDED, slug, title or slug, 'youtube', canonical)
        return json_response({'slug': slug, 'feedType': 'youtube', 'feedUrl': feed_url,
                              'remoteFeedUrl': remote_feed_url_for(db, slug, feed_auth_key),
                              'message': 'YouTube feed created successfully'}, 201)
    except Exception:
        logger.exception("Failed to add YouTube feed")
        return error_response('Failed to add YouTube feed', 500)


@api.route('/feeds', methods=['POST'])
@limiter.limit("3 per minute")
@log_request
def add_feed():
    """Add a new podcast feed (OPML bulk import has its own endpoint and limiter)."""
    data = request.get_json()
    if not isinstance(data, dict):
        return error_response('Expected a JSON object', 400)
    if data.get('slug') is not None and not isinstance(data['slug'], str):
        return error_response('slug must be a string', 400)

    if data.get('feedType') in ('recents', 'local') and 'processingMode' in data:
        return error_response(
            'processingMode applies to subscribed and YouTube feeds only', 400)
    if data.get('feedType') == 'recents':
        return _add_recents_feed(data, get_database())
    if data.get('feedType') == 'local':
        return _add_local_feed(data, get_database())
    if data.get('feedType') == 'youtube':
        return _add_youtube_feed(data, get_database())

    if not data or 'sourceUrl' not in data:
        logger.warning("Missing sourceUrl in POST /feeds request")
        return error_response('sourceUrl is required', 400)

    if not isinstance(data['sourceUrl'], str):
        return error_response('sourceUrl must be a string', 400)
    source_url = data['sourceUrl'].strip()
    if not source_url:
        return error_response('sourceUrl cannot be empty', 400)

    feed_ua_override, error = _normalize_feed_user_agent_override(
        data.get('feedUserAgentOverride'))
    if error:
        return error_response(error, 400)

    # SSRF protection: validate URL before any outbound request
    try:
        reject_url_whitespace(source_url)
        validate_feed_source_url(source_url)
    except SSRFError as e:
        log_ssrf_failure(logger, 'add_feed', e, source_url)
        return error_response(ssrf_reject_text(e, 'feed URL'), 400)

    # Generate slug from podcast name or use provided slug
    slug = (data.get('slug') or '').strip()
    if not slug:
        parser, feed_content = _fetch_feed_content(
            source_url, podcast={'feed_user_agent_override': feed_ua_override})

        if feed_content:
            parsed_feed = parser.parse_feed(
                feed_content, source=safe_url_for_log(source_url))
            if parsed_feed and parsed_feed.feed:
                title = parsed_feed.feed.get('title', '')
                if title:
                    slug = make_slug(title)

        # URL-path fallback so a feed whose host blocks the initial fetch or has an empty
        # <title> does not force the user to invent a slug (OPML import has the same fallback).
        if not slug:
            slug = _slug_from_url_path(source_url)

    if not slug:
        return error_response(
            "Could not derive a slug from the feed URL. "
            "Provide a 'slug' in the request.",
            400,
        )

    # Validate the final slug. A client may supply one directly, bypassing the
    # derivation path; is_valid_slug rejects reserved words, uppercase, spaces,
    # path-traversal characters, and over-length values (feeds-api-1).
    if not is_valid_slug(slug):
        return error_response(
            f'Invalid slug "{slug}": use lowercase letters, digits and hyphens '
            '(max 200 chars), not a reserved word.',
            400,
        )
    if slug in BUILTIN_FEED_SLUGS:
        return error_response(_reserved_slug_text(slug), 400)

    db = get_database()

    # Check if slug already exists
    existing = db.get_podcast_row(slug)
    if existing:
        return error_response(f'Feed with slug "{slug}" already exists', 409)

    # Validate optional fields before creating the row so a bad value cannot
    # leave an orphaned, unrefreshed feed that then blocks retry with 409.
    max_ep = data.get('maxEpisodes')
    if max_ep is not None:
        try:
            max_ep = max(10, min(int(max_ep), 500))
        except (ValueError, TypeError):
            return error_response('maxEpisodes must be an integer', 400)

    lang_val = None
    if 'languageOverride' in data:
        lang_val, lang_err = _normalize_language_override(data['languageOverride'])
        if lang_err:
            return error_response(lang_err, 400)

    download_ua_override = None
    if 'downloadUserAgentOverride' in data:
        download_ua_override, error = _normalize_download_user_agent_override(
            data['downloadUserAgentOverride'])
        if error:
            return error_response(error, 400)

    retention_override = None
    if 'retentionDaysOverride' in data:
        retention_override, retention_err = _validate_retention_override(
            data['retentionDaysOverride'])
        if retention_err:
            return error_response(retention_err, 400)

    keep_original_override = None
    if 'keepOriginalAudioOverride' in data:
        keep_original_override, keep_err = _normalize_cue_bool_override(
            data['keepOriginalAudioOverride'], 'keepOriginalAudioOverride')
        if keep_err:
            return error_response(keep_err, 400)

    audio_output_overrides = {}
    for json_key, db_key in (
            ('audioReplacementSoundOverride', 'audio_replacement_sound_override'),
            ('audioMp3StreamCopyOverride', 'audio_mp3_stream_copy_override'),
            ('audioNormalizeOverride', 'audio_normalize_override'),
            ('vadGapCutSpeechlessOverride', 'vad_gap_cut_speechless_override'),
            ('streamJitOverride', 'stream_jit_override'),
            ('streamFollowupOverride', 'stream_followup_override'),
            ('mediaAddressOverride', 'media_address_override')):
        if json_key in data:
            value, error = _normalize_cue_bool_override(data[json_key], json_key)
            if error:
                return error_response(error, 400)
            audio_output_overrides[db_key] = value

    mode_updates = {}
    if 'processingMode' in data:
        mode_updates, mode_err = _normalize_create_processing_mode(data['processingMode'])
        if mode_err:
            return error_response(mode_err, 400)

    # Create podcast
    try:
        db.create_podcast(slug, source_url, backfill_pending=True)
        logger.info(f"Created new feed: {slug} -> {safe_url_for_log(source_url)}")
        if 'downloadUserAgentOverride' in data:
            db.update_podcast(slug, download_user_agent_override=download_ua_override)
        if 'feedUserAgentOverride' in data:
            db.update_podcast(slug, feed_user_agent_override=feed_ua_override)
        if audio_output_overrides:
            db.update_podcast(slug, **audio_output_overrides)

        # Apply auto-process override if provided (before initial refresh)
        auto_process_override = data.get('autoProcessOverride')
        db_value = _serialize_auto_process(auto_process_override)
        if db_value is not None:
            db.update_podcast(slug, auto_process_override=db_value)

        # Apply max_episodes if provided (validated above)
        if max_ep is not None:
            db.update_podcast(slug, max_episodes=max_ep)

        # Apply language override if provided (validated above)
        if lang_val is not None:
            db.update_podcast(slug, language_override=lang_val)

        if 'onlyExposeProcessedEpisodes' in data:
            db.update_podcast(
                slug,
                only_expose_processed_episodes=_serialize_nullable_bool(
                    data['onlyExposeProcessedEpisodes']),
            )

        if 'retentionDaysOverride' in data:
            db.update_podcast(slug, retention_days_override=retention_override)

        if 'keepOriginalAudioOverride' in data:
            db.update_podcast(
                slug, keep_original_audio_override=keep_original_override)

        if mode_updates:
            db.update_podcast(slug, **mode_updates)

        # Invalidate feed cache since we added a new feed
        from main_app.feeds import invalidate_feed_cache
        invalidate_feed_cache()

        # Trigger initial refresh in background
        try:
            from main_app.feeds import refresh_rss_feed
            refresh_rss_feed(slug, source_url)
        except Exception as e:
            logger.warning(f"Initial refresh failed for {slug}: {e}")

        added = db.get_podcast_by_slug(slug)
        webhook_service.fire_feed_library_event(
            webhook_service.EVENT_FEED_ADDED, slug, podcast_title(added) if added else slug,
            'subscribed', source_url)
        feed_auth_key = get_feed_auth_key(db)
        return json_response({
            'slug': slug,
            'sourceUrl': source_url,
            'feedUrl': _public_feed_url(slug, feed_auth_key),
            'remoteFeedUrl': remote_feed_url_for(db, slug, feed_auth_key),
            'message': 'Feed added successfully'
        }, 201)

    except Exception:
        logger.exception("Failed to add feed")
        return error_response('Failed to add feed', 500)


@api.route('/feeds/import-opml', methods=['POST'])
@limiter.limit("5 per minute")
@log_request
def import_opml():
    """Import podcast feeds from an OPML file.
    Takes a multipart upload with an 'opml' file field; returns imported and failed counts."""
    if 'opml' not in request.files:
        return error_response('No OPML file provided', 400)

    opml_file = request.files['opml']
    if not opml_file.filename:
        return error_response('Empty file name', 400)

    # Check file extension
    if not opml_file.filename.lower().endswith(('.opml', '.xml')):
        return error_response('File must be .opml or .xml', 400)

    try:
        content = opml_file.read().decode('utf-8')
        root = DefusedET.fromstring(content)
    except DefusedET.ParseError as e:
        logger.error(f"OPML parse error: {e}")
        return error_response('Invalid OPML file format', 400)
    except UnicodeDecodeError as e:
        logger.error(f"OPML encoding error: {e}")
        return error_response('File must be UTF-8 encoded', 400)

    # Find all outline elements with xmlUrl (RSS feeds). Cap the count so a huge
    # OPML can't tie up a worker doing thousands of synchronous DNS lookups and
    # feed creations in one request (feeds-api-4).
    MAX_OPML_FEEDS = 500
    feeds_found = []
    for outline in root.iter('outline'):
        xml_url = outline.get('xmlUrl')
        if xml_url:
            title = outline.get('text') or outline.get('title') or ''
            feeds_found.append({'url': xml_url, 'title': title})
            if len(feeds_found) >= MAX_OPML_FEEDS:
                logger.warning("OPML import truncated at %d feeds", MAX_OPML_FEEDS)
                break

    if not feeds_found:
        return error_response('No RSS feeds found in OPML file', 400)

    # Import feeds
    db = get_database()
    from rss_parser import RSSParser

    imported = []
    created = []
    failed = []
    skipped = []

    for feed_info in feeds_found:
        source_url = feed_info['url'].strip()
        title = feed_info['title'].strip()

        # SSRF protection: validate each feed URL
        try:
            reject_url_whitespace(source_url)
            validate_feed_source_url(source_url)
        except SSRFError as e:
            log_ssrf_failure(logger, 'OPML import', e, source_url)
            failed.append({'url': source_url, 'error': ssrf_reject_text(e, 'URL')})
            continue

        # Generate slug
        slug = make_slug(title) if title else None

        # If no title, try to fetch from RSS
        if not slug:
            rss_parser = RSSParser()
            try:
                feed_content = rss_parser.fetch_feed(source_url)
                if feed_content:
                    parsed_feed = rss_parser.parse_feed(
                        feed_content, source=safe_url_for_log(source_url))
                    if parsed_feed and parsed_feed.feed:
                        fetched_title = parsed_feed.feed.get('title', '')
                        if fetched_title:
                            slug = make_slug(fetched_title)
            except Exception:
                pass

        # Fallback to URL-based slug (shared with single-add endpoint).
        if not slug:
            slug = _slug_from_url_path(source_url)

        if not slug:
            failed.append({'url': source_url, 'error': 'Could not generate slug'})
            continue
        if slug in BUILTIN_FEED_SLUGS:
            failed.append({'url': source_url, 'error': _reserved_slug_text(slug)})
            continue

        # Check if slug already exists
        existing = db.get_podcast_row(slug)
        if existing:
            skipped.append({'url': source_url, 'slug': slug, 'reason': 'Already exists'})
            continue

        # Create podcast
        try:
            db.create_podcast(slug, source_url, title or None, backfill_pending=True)
            imported.append({'url': source_url, 'slug': slug})
            logger.info(f"OPML import: Created feed {slug}")
            created.append(webhook_service.imported_feed_entry(slug, title or slug, 'subscribed', source_url))
        except Exception as e:
            failed.append({'url': source_url, 'error': 'import failed'})
            logger.error(f"OPML import failed for {safe_url_for_log(source_url)}: {e}")

    webhook_service.fire_feeds_imported_event('opml', created)

    # Invalidate feed cache
    if imported:
        from main_app.feeds import invalidate_feed_cache
        invalidate_feed_cache()

        # Trigger refresh for imported feeds
        try:
            from main_app.feeds import refresh_rss_feed
            for feed in imported[:5]:  # Limit to first 5 to avoid overload
                podcast = db.get_podcast_row(feed['slug'])
                if podcast:
                    refresh_rss_feed(feed['slug'], podcast['source_url'])
        except Exception as e:
            logger.warning(f"OPML import: Failed to trigger refreshes: {e}")

    logger.info(
        f"OPML import complete: {len(imported)} imported, "
        f"{len(skipped)} skipped, {len(failed)} failed"
    )

    return json_response({
        'imported': len(imported),
        'skipped': len(skipped),
        'failed': len(failed),
        'feeds': {
            'imported': imported,
            'skipped': skipped,
            'failed': failed
        }
    }, 201 if imported else 200)


@api.route('/feeds/export-opml', methods=['GET', 'POST'])
@log_request
def export_opml():
    """Export podcast feeds as an OPML 2.0 download (admin UI)."""
    mode = request.args.get('mode', 'original')
    if mode not in ('original', 'modified'):
        return error_response('mode must be "original" or "modified"', 400)
    address = request.args.get('address', 'local')
    if address not in ('local', 'remote'):
        return error_response('address must be "local" or "remote"', 400)
    if address == 'remote' and mode != 'modified':
        return error_response('address "remote" applies to mode "modified" only', 400)
    remote = remote_address(get_database()) if address == 'remote' else None
    if address == 'remote' and remote is None:
        return coded_error_response('Culvert is not active, so remote addresses are not available', 409, 'culvert_not_active')

    if request.method == 'POST':
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return error_response('request body must be a JSON object', 400)
        slugs_param = payload.get('slugs')
        if not isinstance(slugs_param, list) or any(not isinstance(slug, str) for slug in slugs_param):
            return error_response('slugs must be an array of strings', 400)
        wanted = {slug.strip() for slug in slugs_param if slug.strip()}
    else:
        slugs_param = request.args.get('slugs')
        wanted = {slug.strip() for slug in slugs_param.split(',') if slug.strip()} if slugs_param is not None else None

    db = get_database()
    podcasts = db.get_all_podcast_rows()
    if wanted is not None:
        podcasts = [p for p in podcasts if p['slug'] in wanted]
        if not podcasts:
            return error_response('slugs matched no feeds', 400)
    # Keyed while feed auth is enabled, so a re-import after enable or
    # rotation subscribes apps with working URLs.
    xml_output = build_opml_xml(podcasts, mode, remote.base if remote else served_base_url(), get_feed_auth_key(db),
                                slug_key=remote.slug_key if remote else None)

    filename = 'minuspod-feeds.opml' if mode == 'original' else 'minuspod-feeds-modified.opml'
    if remote:
        filename = 'minuspod-feeds-remote.opml'
    logger.info(f"Exported {len(podcasts)} feeds as OPML (mode={mode}, address={address})")

    return Response(
        xml_output,
        # octet-stream, not application/xml: iOS Safari/Files rewrites the extension to match
        # a recognized MIME type (.xml) and drops .opml from Content-Disposition.
        mimetype='application/octet-stream',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'Cache-Control': 'private, no-cache',
        }
    )


@api.route('/feeds/subscriber-keys', methods=['GET'])
@log_request
def list_all_feed_subscriber_keys():
    return json_response({'keys': get_database().list_all_feed_subscriber_keys()})


@api.route('/feeds/<slug>/subscriber-keys', methods=['GET'])
@log_request
def list_feed_subscriber_keys(slug):
    db = get_database()
    if not db.get_podcast_row(slug):
        return error_response('Feed not found', 404)
    return json_response({'keys': db.list_feed_subscriber_keys(slug)})


@api.route('/feeds/<slug>/subscriber-keys', methods=['POST'])
@limiter.limit('10 per hour')
@log_request
def create_feed_subscriber_key(slug):
    data = request.get_json(silent=True) or {}
    label = data.get('label', '')
    if not isinstance(label, str) or len(label.strip()) > 100:
        return error_response('label must be at most 100 characters', 400)
    db = get_database()
    try:
        created = db.create_feed_subscriber_key(slug, label)
    except ValueError:
        return error_response('Feed not found', 404)
    created['feedUrl'] = _public_feed_url(slug, created['token'])
    created['remoteFeedUrl'] = remote_feed_url_for(db, slug, created['token'])
    return json_response(created, 201)


@api.route('/feeds/<slug>/subscriber-keys/<key_id>', methods=['DELETE'])
@limiter.limit('30 per hour')
@log_request
def revoke_feed_subscriber_key(slug, key_id):
    if not re.fullmatch(r'[0-9a-f]{16}', key_id):
        return error_response('Subscriber key not found', 404)
    if not get_database().revoke_feed_subscriber_key(slug, key_id):
        return error_response('Subscriber key not found', 404)
    return json_response({'revoked': True})


@api.route('/feeds/<slug>/subscriber-keys/<key_id>/record', methods=['DELETE'])
@limiter.limit('30 per hour')
@log_request
def delete_revoked_feed_subscriber_key(slug, key_id):
    if not re.fullmatch(r'[0-9a-f]{16}', key_id):
        return error_response('Subscriber key not found', 404)
    result = get_database().delete_revoked_feed_subscriber_key(slug, key_id)
    if result == 'missing':
        return error_response('Subscriber key not found', 404)
    if result == 'active':
        return error_response('Revoke the subscriber key before deleting its record', 409)
    return json_response({'deleted': True})


@api.route('/feeds/<slug>', methods=['GET'])
@log_request
def get_feed(slug):
    """Get a single podcast feed by slug."""
    db = get_database()

    podcast = db.get_podcast_by_slug(slug)
    if not podcast:
        return error_response('Feed not found', 404)

    feed_auth_key = get_feed_auth_key(db)
    feed_url = _public_feed_url(slug, feed_auth_key)

    # Convert auto_process_override from string to boolean/null
    auto_process_override_result = _deserialize_auto_process(podcast.get('auto_process_override'))

    # DAI-likelihood hint from recent enclosure URLs (Layer 3). Prefix
    # services embed the chain in the URL, so no network round trip needed.
    recent_episodes, _ = db.get_episodes(slug, limit=5)
    dai_likely = is_likely_dai_feed(
        [e.get('original_url') for e in recent_episodes])

    return json_response({
        **_podcast_base_json(podcast, feed_url, db, feed_auth_key),
        **_podcast_listing_fields(podcast, _podping_context_for_feed(db)),
        'followerCount': db.get_follower_counts([podcast['id']])[podcast['id']],
        'description': podcast.get('description'),
        'daiLikely': dai_likely,
        'refreshState': _refresh_state_fields(podcast),
        'ytCeilingLlmFallbackApplies': (
            yt_settings.resolve_feed(db, podcast).ceiling_applies if is_youtube_feed(podcast) else None),
        'websiteUrl': podcast.get('website_url'),
        'networkIdOverride': podcast.get('network_id_override'),
        'autoProcessOverride': auto_process_override_result,
        'autoProcessMaxAgeHoursOverride': podcast.get('auto_process_max_age_hours_override'),
        'languageOverride': podcast.get('language_override'),
        # Same rule as the differential stage gate, applied to the feed's
        # recent episodes (#519). The pipeline evaluates each new episode's
        # own enclosure URL, so this is a prediction, not a guarantee.
        'differentialFetchEffective': differential_fetch_effective(
            resolve_differential_fetch_mode(db, podcast['id']),
            dai_platform=display_dai_platform(podcast),
            dai_likely=dai_likely,
        ),
    })


_YT_INT_OVERRIDES = (
    ('ytProcessDelayMinutesOverride', 'yt_process_delay_minutes_override', 'processDelayMinutes'),
    ('ytProbeAttemptsOverride', 'yt_probe_attempts_override', 'sbProbeAttempts'),
    ('ytProbeIntervalMinutesOverride', 'yt_probe_interval_minutes_override', 'sbProbeIntervalMinutes'),
)
_YT_BOOL_OVERRIDES = (
    ('ytLlmFallbackOverride', 'yt_llm_fallback_override'),
    ('ytCeilingLlmFallbackOverride', 'yt_ceiling_llm_fallback_override'),
    ('ytLlmOnTopOverride', 'yt_llm_on_top_override'),
    ('ytCaptionsOverride', 'yt_captions_override'),
    ('ytHidePrivateOverride', 'yt_hide_private_override'),
    ('ytTranscribeOverride', 'yt_transcribe_override'),
    ('youtubeIncludeShorts', 'youtube_include_shorts'),
)


def _youtube_override_updates(podcast, data, updates):
    """Validate YouTube-only PATCH fields into updates; returns an error string or None."""
    keys = {f[0] for f in _YT_INT_OVERRIDES} | {f[0] for f in _YT_BOOL_OVERRIDES}
    present = keys & set(data)
    if not present:
        return None
    if not is_youtube_feed(podcast):
        return f"{', '.join(sorted(present))} only editable on YouTube feeds"
    staged = {}
    for api_field, db_field, bound_key in _YT_INT_OVERRIDES:
        if api_field not in data:
            continue
        value = data[api_field]
        err = validate_yt_int(api_field, value, bound_key)
        if err:
            return err
        staged[db_field] = value
    for api_field, db_field in _YT_BOOL_OVERRIDES:
        if api_field in data:
            staged[db_field], err = _normalize_cue_bool_override(data[api_field], api_field)
            if err:
                return err
    updates.update(staged)
    return None


def _platform_override_update(db, podcast, data, updates) -> str | None:
    """Put the validated platform override in `updates`; returns an error message, else None.

    The legacy `daiPlatform` body field sets the override when it differs from the detected platform
    and clears it when it equals the detected platform or is empty.
    """
    field = 'daiPlatformOverride' if 'daiPlatformOverride' in data else 'daiPlatform'
    value = data[field]
    if field == 'daiPlatform' and (value is None or (isinstance(value, str) and (
            not value.strip() or value.strip() == podcast.get('dai_platform')))):
        updates['dai_platform_override'] = None
        return None
    try:
        updates['dai_platform_override'] = validate_platform_override(db, value)
    except UnknownPlatform:
        if not isinstance(value, str):
            return f'{field} must be a string or null'
        return f"{field} '{value.strip()}' is not a known ad platform"
    return None


@api.route('/feeds/<slug>', methods=['PATCH'])
@log_request
def update_feed(slug):
    """Update podcast feed settings (network, DAI platform, etc.)."""
    db = get_database()

    podcast = db.get_podcast_by_slug(slug)
    if not podcast:
        return error_response('Feed not found', 404)

    data = request.get_json()
    if not data:
        return error_response('No data provided', 400)

    if is_recents_feed(podcast):
        extra = set(data) - {'title', 'description'}
        if extra:
            return error_response(
                f"The recents feed only accepts title and description, not: {', '.join(sorted(extra))}", 400)

    # Map API field names to database field names. Note: the source `title` is
    # RSS-managed (a refresh overwrites it), so intentionally not editable
    # here; user renames go through `titleOverride` below (#375).
    field_map = {
        'networkId': 'network_id',
        'networkIdOverride': 'network_id_override',
        'description': 'description'
    }

    updates = {}
    for api_field, db_field in field_map.items():
        if api_field in data:
            updates[db_field] = data[api_field]

    if 'daiPlatformOverride' in data or 'daiPlatform' in data:
        platform_error = _platform_override_update(db, podcast, data, updates)
        if platform_error:
            return error_response(platform_error, 400)

    if 'network_id_override' in updates:
        network_override = updates['network_id_override']
        if network_override is not None and not isinstance(network_override, str):
            return error_response('networkIdOverride must be a string or null', 400)
        changed = normalize_network_id(network_override) != normalize_network_id(podcast.get('network_id_override'))
        if changed and len((network_override or '').strip()) > MAX_NETWORK_ID_CHARS:
            return error_response(f'networkIdOverride must be at most {MAX_NETWORK_ID_CHARS} characters', 400)

    # Local-only metadata fields: title/author/explicit/categories/p20 only make sense for
    # a local feed (no upstream RSS), so a subscribed feed 400s rather than silently
    # accepting a value a refresh would overwrite.
    youtube_editable = _YT_EDITABLE if is_youtube_feed(podcast) else frozenset()
    for field in _LOCAL_ONLY_FIELDS:
        if field in data and has_upstream(podcast) and field not in youtube_editable:
            return error_response(
                f'field {field} is only editable on local feeds', 400)

    yt_error = _youtube_override_updates(podcast, data, updates)
    if yt_error:
        return error_response(yt_error, 400)

    if 'prefixTitlesWithChannel' in data:
        if not is_oneoffs_feed(podcast):
            return error_response('prefixTitlesWithChannel is only editable on the one-offs feed', 400)
        if not isinstance(data['prefixTitlesWithChannel'], bool):
            return error_response('prefixTitlesWithChannel must be a boolean', 400)
        updates['title_prefix_author'] = int(data['prefixTitlesWithChannel'])

    if 'title' in data:
        title_val = data['title']
        if not isinstance(title_val, str) or not title_val.strip():
            return error_response('title must be a non-empty string', 400)
        updates['title'] = title_val.strip()

    if 'author' in data:
        author_val = data['author']
        if author_val is not None and not isinstance(author_val, str):
            return error_response('author must be a string', 400)
        updates['author'] = author_val

    if 'explicit' in data:
        explicit_val, explicit_err = _normalize_cue_bool_override(data['explicit'], 'explicit')
        if explicit_err:
            return error_response(explicit_err, 400)
        updates['explicit'] = explicit_val

    if 'categories' in data:
        categories_val, categories_err = _validate_local_categories(data['categories'])
        if categories_err:
            return error_response(categories_err, 400)
        updates['categories'] = categories_val

    if 'p20' in data:
        try:
            existing_channel_json = json.loads(podcast.get('p20_channel_json') or '{}')
        except (TypeError, ValueError):
            existing_channel_json = {}
        if not isinstance(existing_channel_json, dict):
            existing_channel_json = {}

        if data['p20'] is None:
            # p20: null clears the list tags, podroll and any locked_owner but keeps the
            # minted guid and medium/locked ("clear everything operator-editable"). A per-tag
            # clear ({"p20": {"funding": []}}) already works via the merge below.
            for tag in (*_p20_tag_attrs(), 'podroll'):
                existing_channel_json.pop(tag, None)
            existing_channel_json.pop('locked_owner', None)
            updates['p20_channel_json'] = json.dumps(existing_channel_json)
        else:
            p20_val, p20_err = _validate_p20(data['p20'])
            if p20_err:
                return error_response(p20_err, 400)
            # Merge onto the stored object so unspecified tags (and the guid, which
            # _validate_p20 never accepts) survive a partial PATCH; _apply_p20_merge turns
            # the locked_owner delete sentinel into a key removal instead of a JSON null.
            updates['p20_channel_json'] = json.dumps(
                _apply_p20_merge(existing_channel_json, p20_val))

    # Handle auto-process override specially (can be null, true, or false).
    # None passes through to DB as NULL (clears the override), unlike add_feed
    # which guards with `if db_value is not None` since there's nothing to clear yet.
    if 'autoProcessOverride' in data:
        updates['auto_process_override'] = _serialize_auto_process(data['autoProcessOverride'])

    if 'audiobookshelfSyncExcluded' in data:
        if not isinstance(data['audiobookshelfSyncExcluded'], bool):
            return error_response('audiobookshelfSyncExcluded must be a boolean', 400)
        updates['abs_sync_excluded'] = int(data['audiobookshelfSyncExcluded'])

    if 'autoProcessMaxAgeHoursOverride' in data:
        hours = data['autoProcessMaxAgeHoursOverride']
        if hours is not None and not valid_auto_process_max_age(hours):
            return error_response(
                f'autoProcessMaxAgeHoursOverride {AUTO_PROCESS_MAX_AGE_ERROR} or null', 400)
        updates['auto_process_max_age_hours_override'] = hours

    if 'languageOverride' in data:
        lang_val, lang_err = _normalize_language_override(data['languageOverride'])
        if lang_err:
            return error_response(lang_err, 400)
        updates['language_override'] = lang_val

    if 'downloadUserAgentOverride' in data:
        value, error = _normalize_download_user_agent_override(data['downloadUserAgentOverride'])
        if error:
            return error_response(error, 400)
        updates['download_user_agent_override'] = value

    if 'feedUserAgentOverride' in data:
        value, error = _normalize_feed_user_agent_override(data['feedUserAgentOverride'])
        if error:
            return error_response(error, 400)
        updates['feed_user_agent_override'] = value

    if 'titleOverride' in data:
        title_val, title_err = _normalize_title_override(data['titleOverride'])
        if title_err:
            return error_response(title_err, 400)
        updates['title_override'] = title_val

    if 'descriptionOverride' in data:
        desc_val, desc_err = _normalize_description_override(data['descriptionOverride'])
        if desc_err:
            return error_response(desc_err, 400)
        updates['description_override'] = desc_val

    if 'chapterNotes' in data:
        chapter_notes_val, chapter_notes_err = _normalize_chapter_notes(data['chapterNotes'])
        if chapter_notes_err:
            return error_response(chapter_notes_err, 400)
        updates['chapter_notes'] = chapter_notes_val

    if 'detectionNotes' in data:
        notes_val, notes_err = _normalize_detection_notes(data['detectionNotes'])
        if notes_err:
            return error_response(notes_err, 400)
        updates['detection_notes'] = notes_val

    if 'processingMode' in data:
        legacy = [k for k in ('passthroughEnabled', 'skipAdDetection',
                              'detectionMode') if k in data]
        if legacy:
            return error_response(
                f"processingMode cannot be combined with {', '.join(legacy)}; "
                f"send one or the other", 400)
        mode_updates, mode_err = _normalize_processing_mode(data['processingMode'])
        if mode_err:
            return error_response(mode_err, 400)
        if data['processingMode'] == PROCESSING_MODE_CUE_ONLY:
            ok, why = _cue_only_templates_ok(db, podcast)
            if not ok:
                return error_response(why, 400)
        if data['processingMode'] == PROCESSING_MODE_DIRECT and not direct_mode_allowed(podcast):
            return error_response(_DIRECT_SUBSCRIBED_ONLY, 400)
        updates.update(mode_updates)

    if 'cueOnlySafety' in data:
        safety_val, safety_err = _normalize_cue_only_safety(data['cueOnlySafety'])
        if safety_err:
            return error_response(safety_err, 400)
        updates['cue_only_safety'] = safety_val

    if 'detectionMode' in data:
        mode_val, mode_err = _normalize_detection_mode(data['detectionMode'])
        if mode_err:
            return error_response(mode_err, 400)
        updates['detection_mode'] = mode_val

    if 'chaptersMode' in data:
        chapters_val, chapters_err = _normalize_chapters_mode(data['chaptersMode'])
        if chapters_err:
            return error_response(chapters_err, 400)
        global_enabled = db.get_setting_bool('chapters_enabled', True)
        effective_mode = chapters_val
        if effective_mode is None:
            effective_mode = db.get_setting('chapters_mode') or 'auto'
        if global_enabled and effective_mode != 'off':
            chapters_error = chapters_capability_error(db)
            if chapters_error:
                return error_response(chapters_error, 400)
        updates['chapters_mode'] = chapters_val

    if 'showNotesChapters' in data:
        if not isinstance(data['showNotesChapters'], bool):
            return error_response('showNotesChapters must be a boolean', 400)
        updates['show_notes_chapters'] = 1 if data['showNotesChapters'] else 0

    for key, column in (('chaptersInNotes', 'chapters_in_notes'),
                        ('reviewLinksInNotes', 'review_links_in_notes'),
                        ('processingSummaryInNotes', 'processing_summary_in_notes'),
                        ('usePublisherAssets', 'use_publisher_assets')):
        if key in data:
            val, err = _normalize_override(data[key], CHAPTERS_IN_NOTES_VALUES, key)
            if err:
                return error_response(err, 400)
            updates[column] = val

    if 'queuePriority' in data:
        qp_val, qp_err = _normalize_queue_priority(data['queuePriority'])
        if qp_err:
            return error_response(qp_err, 400)
        updates['queue_priority'] = qp_val

    if 'queueOrder' in data:
        qo_val, qo_err = _normalize_override(
            data['queueOrder'], SETTING_CONSTRAINTS['queue_order'].options, 'queueOrder')
        if qo_err:
            return error_response(qo_err, 400)
        updates['queue_order'] = qo_val

    if 'lowAdYieldAction' in data:
        ly_val, ly_err = _normalize_low_ad_yield_action(data['lowAdYieldAction'])
        if ly_err:
            return error_response(ly_err, 400)
        updates['low_ad_yield_action'] = ly_val

    if 'episodeLogs' in data:
        logs_val, logs_err = _normalize_episode_logs(data['episodeLogs'])
        if logs_err:
            return error_response(logs_err, 400)
        updates['episode_logs'] = logs_val

    for field, column in (('minDurationSeconds', 'min_duration_seconds'),
                          ('maxDurationSeconds', 'max_duration_seconds')):
        if field in data:
            value, error = _normalize_duration_limit(data[field], field)
            if error:
                return error_response(error, 400)
            updates[column] = value
    range_error = _validate_duration_range({**podcast, **updates})
    if range_error:
        return error_response(range_error, 400)

    if 'titleSkipPatterns' in data:
        patterns_val, patterns_err = _normalize_title_skip_patterns(data['titleSkipPatterns'])
        if patterns_err:
            return error_response(patterns_err, 400)
        updates['title_skip_patterns'] = patterns_val

    if 'titleIncludePatterns' in data:
        include_val, include_err = _normalize_title_include_patterns(data['titleIncludePatterns'])
        if include_err:
            return error_response(include_err, 400)
        updates['title_include_patterns'] = include_val

    if 'descriptionSkipPatterns' in data:
        desc_patterns_val, desc_patterns_err = _normalize_description_skip_patterns(
            data['descriptionSkipPatterns'])
        if desc_patterns_err:
            return error_response(desc_patterns_err, 400)
        updates['description_skip_patterns'] = desc_patterns_val

    if 'descriptionTrimPattern' in data:
        trim_val, trim_err = _normalize_description_trim_pattern(data['descriptionTrimPattern'])
        if trim_err:
            return error_response(trim_err, 400)
        updates['description_trim_pattern'] = trim_val

    if 'descriptionTrimMode' in data:
        mode_val, mode_err = _normalize_description_trim_mode(data['descriptionTrimMode'])
        if mode_err:
            return error_response(mode_err, 400)
        updates['description_trim_mode'] = mode_val

    if 'titleSkipAction' in data:
        action_val, action_err = _normalize_title_skip_action(data['titleSkipAction'])
        if action_err:
            return error_response(action_err, 400)
        updates['title_skip_action'] = action_val

    if 'segmentCategoryActions' in data:
        actions_val, actions_err = _normalize_segment_category_actions(
            data['segmentCategoryActions'])
        if actions_err:
            return error_response(actions_err, 400)
        updates['segment_category_actions'] = actions_val

    if 'segmentOverrideActions' in data:
        overrides_val, overrides_err = _normalize_segment_override_actions(
            data['segmentOverrideActions'])
        if overrides_err:
            return error_response(overrides_err, 400)
        updates['segment_override_actions'] = overrides_val

    # Compatibility fields (spec 1.4): translate against whatever override
    # this request is about to store (the segmentCategoryActions write
    # above if present, else the feed's current override).
    pending_override_raw = updates.get(
        'segment_category_actions', podcast.get('segment_category_actions'))
    ad_chapter_override, ad_chapter_err = _translate_ad_chapter_compat_for_feed(
        db, pending_override_raw, data)
    if ad_chapter_err:
        return error_response(ad_chapter_err, 400)
    if ad_chapter_override is not None:
        updates['segment_category_actions'] = ad_chapter_override

    for json_key, db_col, lo, hi in _CUE_FLOAT_OVERRIDE_FIELDS:
        if json_key in data:
            v, err = _normalize_cue_float_override(data[json_key], json_key, lo, hi)
            if err:
                return error_response(err, 400)
            if (json_key == 'adDetectionExcludeStartOverride'
                    and v is not None and 0 < v < 1):
                return error_response(
                    'adDetectionExcludeStartOverride must be 0 or between 1 and 600', 400)
            if json_key == 'maxAdDurationRejectOverride' and v is not None:
                # Above the global hard ceiling the validator would clamp it
                # back, so the feed would show a value it never uses.
                ceiling = resolve_max_ad_duration_confirmed(db)
                if v > ceiling:
                    return error_response(
                        f'maxAdDurationRejectOverride cannot exceed the global '
                        f'maxAdDurationConfirmedSeconds ({ceiling:.0f})', 400)
            updates[db_col] = v

    if 'cueCreateFromPairsOverride' in data:
        v, err = _normalize_cue_bool_override(data['cueCreateFromPairsOverride'],
                                               'cueCreateFromPairsOverride')
        if err:
            return error_response(err, 400)
        updates['cue_create_from_pairs_override'] = v

    if 'cueCutMatchesOverride' in data:
        v, err = _normalize_cue_bool_override(data['cueCutMatchesOverride'],
                                               'cueCutMatchesOverride')
        if err:
            return error_response(err, 400)
        updates['cue_cut_matches_override'] = v

    if data.get('skipTranscription'):
        # Effective mode and pattern after this PATCH: in-flight writes win.
        effective = data.get('processingMode') if 'processingMode' in data else \
            resolve_feed_processing_mode(podcast)
        pattern = updates['description_trim_pattern'] if 'description_trim_pattern' in updates \
            else (podcast or {}).get('description_trim_pattern')
        skip_error = skip_transcription_error(effective, pattern)
        if skip_error:
            return error_response(f'skipTranscription {skip_error}', 400)

    for json_key, db_col in _NULLABLE_BOOL_FIELDS:
        if json_key in data:
            v, err = _normalize_cue_bool_override(data[json_key], json_key)
            if err:
                return error_response(err, 400)
            updates[db_col] = v

    if 'differentialFetchMode' in data:
        mode = data['differentialFetchMode']
        if mode is None:
            mode = 'inherit'
        if mode not in ('inherit', 'auto', 'on', 'off'):
            return error_response(
                'differentialFetchMode must be inherit, auto, on, or off', 400)
        updates['differential_fetch_mode'] = None if mode == 'inherit' else mode
        updates['differential_fetch_enabled'] = {
            'inherit': None, 'auto': None, 'on': 1, 'off': 0,
        }[mode]
    elif 'differentialFetchEnabled' in data:
        legacy = updates.get('differential_fetch_enabled')
        updates['differential_fetch_mode'] = (
            'on' if legacy else 'off') if legacy is not None else 'auto'

    # Handle maxEpisodes
    if 'maxEpisodes' in data:
        max_ep, max_ep_err = _normalize_max_episodes(data['maxEpisodes'], is_local_feed(podcast))
        if max_ep_err:
            return error_response(max_ep_err, 400)
        updates['max_episodes'] = max_ep

    if 'onlyExposeProcessedEpisodes' in data:
        updates['only_expose_processed_episodes'] = _serialize_nullable_bool(
            data['onlyExposeProcessedEpisodes'])

    if 'retentionDaysOverride' in data:
        days, days_err = _validate_retention_override(data['retentionDaysOverride'])
        if days_err:
            return error_response(days_err, 400)
        updates['retention_days_override'] = days

    if 'keepOriginalAudioOverride' in data:
        v, err = _normalize_cue_bool_override(
            data['keepOriginalAudioOverride'], 'keepOriginalAudioOverride')
        if err:
            return error_response(err, 400)
        updates['keep_original_audio_override'] = v

    # Validated last so cheap field validation can 400 before the network fetch in
    # _validate_source_url. An unchanged URL is a no-op, skipping the fetch, the validator
    # clear and the forced refresh for retried or blind-PUT requests.
    if 'sourceUrl' in data and not (
            isinstance(data['sourceUrl'], str)
            and data['sourceUrl'].strip() == podcast['source_url']):
        if is_youtube_feed(podcast):
            return error_response('sourceUrl is fixed for YouTube feeds', 400)
        new_url, url_err = _validate_source_url(
            data['sourceUrl'], podcast={**podcast, **updates, 'device_added': 0})
        if url_err:
            return error_response(url_err, 400)
        # An administrator who sets the address takes the feed over from the device that added it.
        updates['source_url'] = new_url
        updates['device_added'] = 0

    if not updates:
        return error_response('No valid fields to update', 400)

    try:
        if 'network_id_override' in updates or 'network_id' in updates:
            # Same transaction: a failed retag must not leave the feed on
            # the new network with stranded templates.
            with db.transaction(immediate=True) as conn:
                db.update_podcast(slug, conn=conn, **updates)
                fresh = db.get_podcast_row(slug)
                effective_network = fresh.get('network_id_override') or fresh.get('network_id') or None
                db.retag_network_cue_templates(fresh['id'], effective_network, conn=conn)
        else:
            db.update_podcast(slug, **updates)
        logger.info(f"Updated feed {slug}: {updates}")
        if 'stream_jit_override' in updates:
            streaming_jit.release_unrunnable_streams(db)

        # A priority change re-stamps still-pending queue rows so it takes
        # effect immediately instead of waiting for their next re-enqueue.
        # Skipped when the PATCH resent the current value (no-op retry).
        if 'queue_priority' in updates and updates['queue_priority'] != podcast.get('queue_priority'):
            db.restamp_pending_priorities(podcast['id'], updates['queue_priority'] or 0)

        # Invalidate feed cache since we modified a feed
        from main_app.feeds import invalidate_feed_cache
        invalidate_feed_cache()

        before_row = podcast
        podcast = db.get_podcast_by_slug(slug)
        _fire_feed_updated(before_row, podcast)
        from main_app.feeds import on_feed_mode_changed
        try:
            mode_refreshed = on_feed_mode_changed(slug, before_row, podcast) is not None
        except Exception as e:
            mode_refreshed = False
            logger.warning(f"Feed refresh after mode change failed for {slug}: {e}")

        # Settings that alter the served RSS body must regenerate it. Clearing etag and
        # last_modified first means a failed force-refresh cannot be followed by a 304.
        # Covers title_override and description (channel <title>/<description>, #375),
        # source_url (#484: old-host validators could false-304), own_episode_guids (#598)
        # and local-feed metadata (routed to rebuild_local_feed, not an upstream fetch).
        if (not mode_refreshed and ('max_episodes' in updates or 'only_expose_processed_episodes' in updates
                or 'title_override' in updates or 'description_override' in updates
                or 'source_url' in updates
                or 'own_episode_guids' in updates or 'title_skip_patterns' in updates
                or 'title_include_patterns' in updates
                or 'description_skip_patterns' in updates
                or 'title_skip_action' in updates
                or 'min_duration_seconds' in updates or 'max_duration_seconds' in updates
                or 'title' in updates or 'author' in updates
                or 'explicit' in updates or 'categories' in updates
                or 'p20_channel_json' in updates or 'description' in updates
                or 'title_prefix_author' in updates
                or 'chapters_in_notes' in updates
                or 'review_links_in_notes' in updates
                or 'processing_summary_in_notes' in updates)):
            db.update_podcast_etag(slug, None, None)
            try:
                from main_app.feeds import refresh_rss_feed
                refresh_rss_feed(slug, podcast['source_url'], force=True)
            except Exception as e:
                logger.warning(f"Feed refresh after settings change failed for {slug}: {e}")
            if ('chapters_in_notes' in updates or 'review_links_in_notes' in updates
                    or 'processing_summary_in_notes' in updates):
                try:
                    recents_feed.rebuild_recents_feed()
                except Exception as e:
                    logger.warning(f"Recents rebuild after settings change failed for {slug}: {e}")
        elif (not mode_refreshed and 'stream_jit_override' in updates
              and updates['stream_jit_override'] != before_row.get('stream_jit_override')):
            # Clear cached validators so the next refresh re-renders declared sizes; local feeds rebuild immediately.
            db.update_podcast_etag(slug, None, None)
            if podcast.get('feed_type') == 'local':
                try:
                    from main_app.feeds import refresh_rss_feed
                    refresh_rss_feed(slug, podcast['source_url'], force=True)
                except Exception as e:
                    logger.warning(f"Local feed rebuild after streaming override failed for {slug}: {e}")

        feed_auth_key = get_feed_auth_key(db)
        return json_response({
            **_podcast_base_json(podcast, _public_feed_url(slug, feed_auth_key), db, feed_auth_key),
            'networkIdOverride': podcast.get('network_id_override'),
            'languageOverride': podcast.get('language_override'),
        })
    except Exception:
        logger.exception(f"Failed to update feed {slug}")
        return error_response('Failed to update feed', 500)


def _fire_feed_updated(before, after):
    """Emit Feed Updated when the title, description or source URL changed value."""
    if not after or after['slug'] in BUILTIN_FEED_SLUGS:
        return
    changed = [name for name, cols in (
        ('title', ('title_override', 'title')),
        ('description', ('description_override', 'description')),
        ('source_url', ('source_url',)),
    ) if any(before.get(c) != after.get(c) for c in cols)]
    if not changed:
        return
    name = podcast_title(after)
    previous = podcast_title(before)
    webhook_service.fire_feed_library_event(
        webhook_service.EVENT_FEED_UPDATED, after['slug'], name,
        after.get('feed_type') or 'subscribed', after.get('source_url'), changed=changed,
        previous_name=previous if 'title' in changed else None)


def _best_effort_rmtree(slug: str, path) -> None:
    """Remove ``path`` and everything under it, tolerating a stubborn entry.

    Tries one ``shutil.rmtree``; if that fails (typically a busy bind-mount point that
    refuses to remove itself but lets its contents go), removes each child individually and
    logs a warning naming anything left. A missing path is not an error.
    """
    if not path.exists():
        return
    try:
        shutil.rmtree(path)
        return
    except OSError:
        pass
    remaining = []
    try:
        children = list(path.iterdir())
    except OSError:
        logger.warning(f"[{slug}] could not list {path} to clean it up")
        return
    for child in children:
        try:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        except OSError:
            remaining.append(child.name)
    if remaining:
        logger.warning(f"[{slug}] could not remove {path}: left {remaining}")


def _clear_deletion_fence(db, podcast_id) -> None:
    """Drop the delete marker after an aborted delete; it fences the feed out
    of acquisition, so leaving it set makes the feed unprocessable forever."""
    try:
        conn = db.get_connection()
        conn.execute('UPDATE podcasts SET deletion_requested_at = NULL WHERE id = ?',
                     (podcast_id,))
        db.bump_gpodder_change(conn)  # a pass inside the window dropped the feed's URL
        conn.commit()
    except Exception:
        logger.exception(f"Could not clear the deletion marker for podcast {podcast_id}")


# How long a delete waits for a cancelled run to stop before deleting anyway.
_DELETE_CANCEL_WAIT_SECONDS = 2.0
# Coarser than the default poll: this wait runs for seconds, and each poll
# queries processing_runs.
_DELETE_CANCEL_POLL_SECONDS = 0.2


@api.route('/feeds/<slug>', methods=['DELETE'])
@log_request
def delete_feed(slug):
    """Delete a podcast feed and all associated data."""
    db = get_database()
    storage = get_storage()

    podcast = db.get_podcast_row(slug)
    if not podcast:
        return error_response('Feed not found', 404)

    try:
        # Persist intent before asking owners to stop. Acquisition checks this
        # marker inside its admission transaction, closing the delete race.
        conn = db.get_connection()
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            "UPDATE podcasts SET deletion_requested_at = "
            "COALESCE(deletion_requested_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
            "WHERE id = ?", (podcast['id'],)
        )
        conn.commit()

        status_service = get_status_service()
        queue = ProcessingQueue()
        cancelled_runs = []
        for current_slug, current_episode_id in queue.get_current():
            if current_slug != slug:
                continue
            run_id = request_cancellation(slug, current_episode_id)
            if not run_id:
                # None also means the run ended between the listing above and
                # this call; only a run still active is a real failure.
                if not queue.active_run_id(slug, current_episode_id):
                    continue
                _clear_deletion_fence(db, podcast['id'])
                return error_response(
                    'Could not record cancellation; feed was not deleted', 503)
            cancelled_runs.append((current_episode_id, run_id))

        # Bounded window for the owner to stop before its rows and files are
        # torn down (#745); a wedged run is deleted anyway, since the podcast
        # delete cascades and the processing-side fence blocks recreation.
        deadline = time.monotonic() + _DELETE_CANCEL_WAIT_SECONDS
        for episode_id, run_id in cancelled_runs:
            if not wait_for_cancellation(
                    run_id, timeout=max(0.0, deadline - time.monotonic()),
                    poll_interval=_DELETE_CANCEL_POLL_SECONDS):
                logger.warning(
                    f"[{slug}:{episode_id}] run {run_id} did not acknowledge "
                    f"cancellation in {_DELETE_CANCEL_WAIT_SECONDS:.0f}s; "
                    f"deleting anyway")

        if db.active_upload_reservations(podcast['id']):
            return json_response({
                'message': 'Feed deletion is waiting for uploads to finish',
                'slug': slug,
            }, 202)
        status_service.remove_feed_from_queue(slug)      # drop queued display entries for this feed
        status_service.remove_feed_refresh(slug)         # drop any in-progress refresh badge

        # Serialize the last upload check with acquisition. A later acquire
        # sees no podcast and fails closed.
        conn = db.get_connection()
        conn.execute('BEGIN IMMEDIATE')
        active_upload = conn.execute(
            "SELECT 1 FROM upload_reservations WHERE podcast_id = ? "
            "AND state IN ('reserved', 'prepared', 'publishing') LIMIT 1",
            (podcast['id'],),
        ).fetchone()
        if active_upload:
            conn.rollback()
            return json_response({
                'message': 'Feed deletion is waiting for uploads to finish',
                'slug': slug,
            }, 202)
        # processing_runs, auto_process_queue, episodes, and
        # upload_reservations all cascade away with the podcast row; a run
        # still 'running' at this instant is torn down here, not waited on.
        if not db.delete_podcast(slug, commit=False):
            conn.rollback()
            return error_response('Feed not found', 404)
        conn.commit()
        webhook_service.fire_feed_library_event(
            webhook_service.EVENT_FEED_REMOVED, slug,
            podcast_title(podcast),
            podcast.get('feed_type') or 'subscribed', podcast.get('source_url'))

        # Clear the live status display for any run cancelled above: its
        # worker may never get a chance to observe the cancellation and
        # clear it itself, since its row and podcast are already gone.
        for episode_id, run_id in cancelled_runs:
            status_service.clear_if_matches(slug, episode_id, run_id=run_id)

        # Invalidate feed cache since we deleted a feed
        from main_app.feeds import invalidate_feed_cache
        invalidate_feed_cache()

        # Delete files
        storage.cleanup_podcast_dir(slug)
        run_log.delete_feed_logs(storage.data_dir, slug)

        # A local feed's import staging dir and import directory live outside podcasts_dir,
        # so cleanup_podcast_dir never touches them. Best-effort: a busy bind-mount point
        # (the import dir is commonly a host mount) must not fail a delete that already
        # succeeded in the DB; _best_effort_rmtree empties what it can and logs the rest.
        if is_local_feed(podcast):
            _best_effort_rmtree(slug, storage.import_staging_dir(slug, create=False))
            _best_effort_rmtree(slug, storage.import_source_dir(slug))
            # The per-feed import job state/lock files (local_import.py's
            # <data>/.import-jobs/<slug>.{json,lock}) also live outside podcasts_dir; leaving
            # them would let a feed recreated under the same slug read the stale import
            # report or lock. Best-effort, same rationale as above.
            try:
                from local_import import clear_job_files
                clear_job_files(storage, slug)
            except Exception as e:
                logger.warning(f"[{slug}] could not clear import job files: {e}")

        recents_feed.rebuild_recents_feed()
        logger.info(f"Deleted feed: {slug}")
        message = ('Feed deleted; in-progress processing was cancelled'
                   if cancelled_runs else 'Feed deleted')
        return json_response({
            'message': message,
            'slug': slug,
            'cancelledJobs': len(cancelled_runs),
        })

    except Exception:
        db.rollback_open_transaction()
        _clear_deletion_fence(db, podcast['id'])
        logger.exception(f"Failed to delete feed {slug}")
        return error_response('Failed to delete feed', 500)


def _refresh_message(outcome) -> str:
    """What actually happened on a refresh, for the UI toast."""
    if outcome.status == 'coalesced':
        return 'Refresh already completed recently'
    if outcome.status == 'parse_backoff':
        return redact_error(outcome.error) or 'Feed is backing off after an unreadable body'
    return 'Feed refreshed'


@api.route('/feeds/<slug>/refresh', methods=['POST'])
@limiter.limit("10 per minute")
@log_request
def refresh_feed(slug):
    """Refresh a single podcast feed. Optional body: {"force": true} bypasses conditional GET (304)."""
    db = get_database()

    podcast = db.get_podcast_row(slug)
    if not podcast:
        return error_response('Feed not found', 404)

    if not has_upstream(podcast):
        return error_response('Feed has no upstream to refresh', 400)

    if not podcast.get('source_url'):
        return error_response('Feed has no source URL', 400)

    # Check for force parameter
    force = False
    data = request.get_json(silent=True)
    if data and data.get('force'):
        force = True
        # Clear ETag to force non-conditional fetch
        db.update_podcast_etag(slug, None, None)
        logger.info(f"Force refresh requested for {slug}, cleared ETag")

    try:
        from main_app.feeds import refresh_rss_feed
        outcome = refresh_rss_feed(slug, podcast['source_url'], force=force, manual=True)
        if not outcome.success and outcome.status != 'parse_backoff':
            status = 502 if outcome.status in ('fetch_failed', 'parse_failed') else 500
            return error_response(outcome.error or 'Feed refresh failed', status)

        # Get updated info
        podcast = db.get_podcast_row(slug)
        episodes, total = db.get_episodes(slug)

        logger.info(f"Refreshed feed: {slug}")
        return json_response({
            'slug': slug,
            'message': _refresh_message(outcome),
            'outcome': outcome.to_dict(),
            'episodeCount': total,
            'lastRefreshed': podcast.get('last_checked_at'),
            'lastPodpingAt': podcast.get('last_podping_at')
        })

    except Exception:
        logger.exception(f"Failed to refresh feed {slug}")
        return error_response('Failed to refresh feed', 500)


@api.route('/feeds/refresh', methods=['POST'])
@limiter.limit("2 per minute")
@log_request
def refresh_all_feeds():
    """Refresh all podcast feeds. Optional body: {"force": true} bypasses conditional GET (304)."""
    try:
        db = get_database()

        data = request.get_json(silent=True)
        force = bool(data and data.get('force'))

        from main_app.feeds import refresh_all_feeds as do_refresh
        result = do_refresh(force=force)

        feed_count = db.count_podcasts()

        logger.info(f"Refreshed all feeds (force={force})")
        return json_response({
            'message': ('All feeds refreshed' if result['success']
                        else 'Feed refresh completed with failures'),
            'feedCount': feed_count,
            **result,
        }, 200 if result['success'] else 207)

    except Exception:
        logger.exception("Failed to refresh all feeds")
        return error_response('Failed to refresh feeds', 500)


@api.route('/feeds/refresh-artwork', methods=['POST'])
@limiter.limit("2 per minute")
@log_request
def refresh_artwork():
    """Re-pull cover art for all feeds and rebuild their served RSS so the cover-art badge
    setting (#420) takes effect. Does not re-discover or queue episodes, so never triggers
    processing.
    """
    try:
        from main_app.feeds import refresh_all_artwork
        count = refresh_all_artwork()
        logger.info(f"Refreshed artwork for {count} feed(s)")
        return json_response({'message': 'Artwork refreshed', 'feedCount': count})
    except Exception:
        logger.exception("Failed to refresh artwork")
        return error_response('Failed to refresh artwork', 500)


@api.route('/feeds/regenerate', methods=['POST'])
@limiter.limit("2 per minute")
@log_request
def regenerate_feeds():
    """Rebuild every served RSS with the current URL settings (feed auth key, cover badge,
    BASE_URL). Re-fetches each upstream feed but never queues episodes or touches episode
    rows or stats. Used after enabling feed auth or rotating the key.
    """
    try:
        from main_app.feeds import rebuild_all_served_feeds
        count = rebuild_all_served_feeds()
        logger.info(f"Regenerated served RSS for {count} feed(s)")
        return json_response({'message': 'Feeds regenerated', 'feedCount': count})
    except Exception:
        logger.exception("Failed to regenerate feeds")
        return error_response('Failed to regenerate feeds', 500)


def _extract_artwork_candidates_from_feed(source_url: str, podcast=None) -> list[str]:
    """Ordered artwork candidate URLs from a podcast's RSS feed."""
    try:
        from rss_parser import RSSParser
        rss_parser = RSSParser()
        feed_content = rss_parser.fetch_feed(source_url, podcast=podcast)
        if not feed_content:
            return []
        # Pass raw XML; see extract_podcast_artwork_url docstring on why
        # the feedparser path is unreliable for the channel image.
        return rss_parser.extract_podcast_artwork_url(feed_content)
    except Exception as e:
        logger.warning(f"Failed to extract artwork candidates from feed: {e}")
    return []


@api.route('/feeds/<slug>/artwork', methods=['GET'])
@log_request
def get_artwork(slug):
    """Get cached artwork for a podcast."""
    storage = get_storage()

    artwork = storage.artwork_file(slug)
    if not artwork:
        # Auto-recover only when the DB flag says artwork IS cached (the file was deleted).
        # When cached=0 a prior download failed (size cap, content-type, fetch error); retrying
        # per request wastes ~200ms and hammers the upstream, so the 15-minute refresh handles it.
        db = get_database()
        podcast = db.get_podcast_by_slug(slug)
        if podcast and podcast.get('artwork_cached'):
            db.update_podcast(slug, artwork_cached=0)
            candidates = []
            if podcast.get('source_url'):
                candidates = _extract_artwork_candidates_from_feed(podcast['source_url'], podcast=podcast)
            artwork_url = podcast.get('artwork_url')
            if artwork_url and artwork_url not in candidates:
                candidates.append(artwork_url)
            if candidates:
                storage.download_artwork(slug, candidates)
                artwork = storage.artwork_file(slug)

    if not artwork:
        return error_response('Artwork not found', 404)

    return image_response(*artwork)


@api.route('/feeds/<slug>/artwork', methods=['POST'])
@limiter.limit("60 per minute")
@log_request
def upload_feed_artwork(slug):
    """Upload cover art for a local, recents or YouTube feed.

    Subscribed feeds get artwork from the upstream RSS on refresh, which would clobber an upload.
    """
    db = get_database()
    podcast = db.get_podcast_by_slug(slug)
    if not podcast:
        return error_response('Feed not found', 404)
    if has_upstream_audio(podcast):
        return error_response('Artwork upload is only available for local, recents and YouTube feeds', 400)

    upload = request.files.get('file')
    if upload is None:
        return error_response('an image file is required (multipart field "file")', 400)

    # Flask's MAX_CONTENT_LENGTH already bounds the whole request; read
    # whole so the type check below runs against the actual bytes rather
    # than a client-supplied (and spoofable) Content-Type header.
    raw = upload.stream.read()
    if not raw:
        return error_response('empty file', 400)

    content_type = _detect_image_mime(raw)
    if content_type not in ('image/jpeg', 'image/png'):
        return error_response('artwork must be a JPEG or PNG image', 400)

    storage = get_storage()
    if not storage.save_artwork(slug, raw, content_type):
        return error_response('Failed to save artwork', 500)

    # Best-effort dimension warning; Pillow is a hard dependency (see
    # requirements.txt) but a corrupt-past-the-magic-bytes upload must not
    # turn a saved artwork into a 500.
    warning = None
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
        if width < 1400 or height < 1400:
            warning = (f'Artwork is {width}x{height}; podcast directories '
                       'recommend at least 1400x1400')
    except Exception as e:
        logger.warning(f"[{slug}] artwork dimension check failed: {e}")
    # Local rebuilds the archive feed; recents re-renders the combined one.
    from main_app.feeds import rebuild_served_rss
    rebuild_served_rss(slug, podcast)

    response = {
        'message': 'Artwork uploaded',
        'artworkUrl': _feed_artwork_url(podcast),
    }
    if warning:
        response['warning'] = warning
    return json_response(response)


@api.route('/feeds/<slug>/ad-distribution', methods=['GET'])
@log_request
def get_ad_distribution(slug):
    """Where this feed's ad cuts historically land across an episode.
    Setting-independent (no positional-prior experiment needed); informational for the feed detail panel."""
    db = get_database()
    if not db.get_podcast_row(slug):
        return error_response('Feed not found', 404)

    dist = compute_ad_distribution(db, slug)
    return json_response({
        'slug': slug,
        'episodesConsidered': dist.episodes_considered,
        'medianDurationSeconds': dist.median_duration,
        'bucketCount': dist.bucket_count,
        'buckets': dist.buckets,
        'totalEvents': dist.total_events,
        'zones': [
            {
                'center': z.center,
                'low': z.low,
                'high': z.high,
                'support': z.support,
                'boost': z.boost,
            }
            for z in dist.zones
        ],
    })


@api.route('/feeds/<slug>/rerender-segments', methods=['POST'])
@limiter.limit("5 per minute")
@log_request
def rerender_segments(slug):
    """Re-cut every processed episode against the current segment-category action maps (#565).

    Reuses the single-episode recut path (_recut_episode), so there is one recut queue. A
    processed episode that fails the same preconditions (no retained original, transcript
    segments or ad detections) counts as skipped.
    """
    db = get_database()

    podcast = db.get_podcast_by_slug(slug)
    if not podcast:
        return error_response('Feed not found', 404)

    from api.episodes.runs import _check_recut_preconditions, _queue_recut, direct_feed_refusal

    if (refusal := direct_feed_refusal(podcast)) is not None:
        return refusal

    # get_episodes defaults to a 50-row page; a feed's processed backlog can
    # exceed that, so ask for effectively "all" (storage.py uses the same
    # convention for its own bulk full-feed reads).
    episodes, _total = db.get_episodes(
        slug, status=EpisodeStatus.PROCESSED.value, limit=10000)

    queued = 0
    skipped = 0
    for row in episodes:
        episode_id = row['episode_id']
        # get_episodes only selects columns off `episodes`; ad_markers_json
        # lives in episode_details and the precondition check needs it, so
        # re-fetch the full joined row per episode.
        episode = db.get_episode(slug, episode_id)
        if not episode:
            skipped += 1
            continue
        if episode.get('status') == EpisodeStatus.PROCESSING.value:
            skipped += 1
            continue
        if _check_recut_preconditions(db, slug, episode_id, episode) is not None:
            skipped += 1
            continue

        try:
            _queue_recut(db, slug, episode_id, episode, podcast, bulk=True)
            queued += 1
        except Exception:
            logger.exception(
                f"[{slug}:{episode_id}] Failed to queue segment re-render recut")
            skipped += 1

    logger.info(f"Rerender-segments {slug}: {queued} queued, {skipped} skipped")
    return json_response({'queued': queued, 'skipped': skipped})
