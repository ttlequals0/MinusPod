"""Outbound webhook dispatch with Jinja2 custom payload templates."""

import hashlib
import hmac
import json
import logging
import threading
import time
from dataclasses import dataclass

from jinja2 import TemplateError, pass_eval_context
from jinja2.filters import do_tojson
from jinja2.sandbox import SandboxedEnvironment

from config import FAILOVER_API_TARGET_NAMES, HTTP_MAX_REDIRECTS_API, HTTP_TIMEOUT_PROBE
import database
import database.settings as db_settings
from utils.episode_paths import episode_ui_url
from utils.http import log_ssrf_failure, redact_log_text, safe_url_for_log
from utils.safe_http import URLTrust, safe_post
from utils.time import format_duration, utc_now_iso, local_now_iso, local_iso
from utils.url import SSRFError
import email_service

logger = logging.getLogger('podcast.webhooks')

EVENT_EPISODE_PROCESSED = 'Episode Processed'
EVENT_EPISODE_FAILED = 'Episode Failed'
EVENT_EPISODE_AWAITING_APPROVAL = 'Episode Awaiting Approval'
EVENT_EPISODE_PENDING_REVIEW = 'Episode Pending Review'
EVENT_AUTH_FAILURE = 'Auth Failure'
EVENT_RATE_LIMIT_STRUCTURAL = 'Rate Limit Structural'
EVENT_LIMIT_EXCEEDED = 'Limit Exceeded'
EVENT_FEED_REFRESH_FAILED = 'Feed Refresh Failed'
EVENT_FEED_REFRESH_RECOVERED = 'Feed Refresh Recovered'
EVENT_FEED_ADDED = 'Feed Added'
EVENT_FEED_UPDATED = 'Feed Updated'
EVENT_FEED_REMOVED = 'Feed Removed'
EVENT_FEEDS_IMPORTED = 'Feeds Imported'
EVENT_UPDATE_AVAILABLE = 'Update Available'
EVENT_CUE_TEMPLATE_QUIET = 'Cue Template Quiet'
EVENT_QUEUE_HELD = 'Queue Held'
EVENT_QUEUE_RESUMED = 'Queue Resumed'
EVENT_SERVICE_OFFLINE = 'Service Offline'
EVENT_SERVICE_REACHABLE = 'Service Reachable'
EVENT_FAILOVER_TRIGGERED = 'Failover Triggered'
EVENT_FAILOVER_CANCELLED = 'Failover Cancelled'
VALID_EVENTS = {
    EVENT_EPISODE_PROCESSED,
    EVENT_EPISODE_AWAITING_APPROVAL,
    EVENT_EPISODE_PENDING_REVIEW,
    EVENT_EPISODE_FAILED,
    EVENT_AUTH_FAILURE,
    EVENT_RATE_LIMIT_STRUCTURAL,
    EVENT_LIMIT_EXCEEDED,
    EVENT_FEED_REFRESH_FAILED,
    EVENT_FEED_REFRESH_RECOVERED,
    EVENT_FEED_ADDED,
    EVENT_FEED_UPDATED,
    EVENT_FEED_REMOVED,
    EVENT_FEEDS_IMPORTED,
    EVENT_UPDATE_AVAILABLE,
    EVENT_CUE_TEMPLATE_QUIET,
    EVENT_QUEUE_HELD,
    EVENT_QUEUE_RESUMED,
    EVENT_SERVICE_OFFLINE,
    EVENT_SERVICE_REACHABLE,
    EVENT_FAILOVER_TRIGGERED,
    EVENT_FAILOVER_CANCELLED,
}
_EPISODE_EVENTS = frozenset((
    EVENT_EPISODE_PROCESSED, EVENT_EPISODE_AWAITING_APPROVAL, EVENT_EPISODE_PENDING_REVIEW))
FEEDS_IMPORTED_MAX_LISTED = 500

# Maps the API-facing failover target names to webhook/email payload values,
# kept local to avoid importing failover (which imports this module).

class _JsonLiteral(str):
    """Output of tojson, the only value the JSON environment leaves unescaped."""


@pass_eval_context
def _json_literal_tojson(eval_ctx, value, indent=None):
    return _JsonLiteral(do_tojson(eval_ctx, value, indent))


def _json_escape_value(value):
    """Escape a string for placement inside a JSON string literal; tojson output passes through."""
    if isinstance(value, str) and not isinstance(value, _JsonLiteral):
        return json.dumps(value, ensure_ascii=False)[1:-1]
    return value


_sandbox_env = SandboxedEnvironment()
_json_sandbox_env = SandboxedEnvironment(finalize=_json_escape_value)
_json_sandbox_env.filters['tojson'] = _json_literal_tojson


def get_notification_timezone(db=None) -> str:
    """Configured notification_timezone setting; falls back to a valid TZ env
    or UTC. Never raises: a DB/settings failure must not cost a notification."""
    try:
        if db is None:
            db = database.Database()
        return db_settings.registry_current_value(db, 'notification_timezone')
    except Exception:
        logger.debug("Could not read notification_timezone setting", exc_info=True)
        return db_settings.registry_default('notification_timezone')


def _timestamp_fields() -> dict:
    """UTC and local timestamp fields shared by every context builder."""
    return {'timestamp': utc_now_iso(),
            'timestamp_local': local_now_iso(get_notification_timezone())}


@dataclass
class WebhookPayload:
    """Structured payload for webhook events."""
    event: str
    episode_id: str
    slug: str
    episode_title: str
    processing_time: float | None = None
    llm_cost: float | None = None
    ads_removed: int = 0
    ads_held: int = 0
    ads_not_cut: int = 0
    error_message: str | None = None
    original_duration: float | None = None
    new_duration: float | None = None
    podcast_name: str | None = None
    # Effective auto-process value for the podcast; None when it could not be read.
    auto_process: bool | None = None


def _podcast_auto_process(slug: str) -> bool | None:
    """Effective auto-process value for a podcast; None on a read failure so the event still goes out."""
    try:
        return database.Database().is_auto_process_enabled_for_podcast(slug)
    except Exception:
        logger.debug("Could not read auto-process setting for %s", slug, exc_info=True)
        return None


def _format_duration(seconds):
    """Format seconds as M:SS or H:MM:SS for webhook payloads."""
    if seconds is None:
        return None
    return format_duration(seconds)


def _format_cost(cost):
    """Format cost as $X.XX."""
    if cost is None:
        return None
    return f"${cost:.2f}"


_FAILED_SAMPLE = dict(
    auto_process=True,
    episode_id='a1b2c3d4e5f6',
    slug='my-favorite-podcast',
    episode_title='Episode 42: The Answer',
    processing_time=12.3,
    llm_cost=0.001,
    ads_removed=0,
    ads_held=0,
    ads_not_cut=0,
    error_message='Transcription failed: audio file is corrupt or unsupported format',
    original_duration=None,
    new_duration=None,
    podcast_name='My Favorite Podcast',
)

# Sample values for the alert-family events, mirroring the "Default
# Payloads" examples in docs/api-and-webhooks.md. Assembled into a context
# the same way _fire_alert_event does: {'event': event, **sample, 'timestamp': ...}.
_ALERT_SAMPLE_CONTEXTS = {
    EVENT_AUTH_FAILURE: {
        'provider': 'anthropic',
        'model': 'claude-sonnet-4-20250514',
        'error_message': 'Invalid API key provided',
        'status_code': 401,
    },
    EVENT_LIMIT_EXCEEDED: {
        'provider': 'openrouter',
        'model': 'anthropic/claude-sonnet-4',
        'error_message': 'Key limit exceeded (monthly limit). Manage it using https://openrouter.ai/settings/keys',
        'status_code': 403,
    },
    EVENT_RATE_LIMIT_STRUCTURAL: {
        'provider': 'groq',
        'model': 'llama-3.3-70b-versatile',
        'limit': 6000,
        'used': 2400,
        'requested': 8500,
        'error_message': 'rate_limit_exceeded: Request too large for model on tokens per minute',
    },
    EVENT_FEED_REFRESH_FAILED: {
        'slug': 'my-podcast',
        'podcast_name': 'My Podcast',
        'feed_url': 'https://feeds.example.com/my-podcast',
        'error_message': 'HTTP 522 from upstream',
        'failure_count': 3,
    },
    EVENT_FEED_REFRESH_RECOVERED: {
        'slug': 'my-podcast',
        'podcast_name': 'My Podcast',
        'feed_url': 'https://feeds.example.com',
        'failure_count': 3,
    },
    EVENT_FEED_ADDED: {
        'slug': 'my-podcast',
        'podcast_name': 'My Podcast',
        'feed_type': 'subscribed',
        'feed_url': 'https://feeds.example.com',
    },
    EVENT_FEED_UPDATED: {
        'slug': 'my-podcast',
        'podcast_name': 'My Podcast',
        'feed_type': 'subscribed',
        'feed_url': 'https://feeds.example.com',
        'changed': ['title'],
        'previous_name': 'Old Podcast Name',
    },
    EVENT_FEED_REMOVED: {
        'slug': 'my-podcast',
        'podcast_name': 'My Podcast',
        'feed_type': 'subscribed',
        'feed_url': 'https://feeds.example.com',
    },
    EVENT_FEEDS_IMPORTED: {
        'source': 'opml',
        'count': 2,
        'feeds': [
            {'slug': 'my-podcast', 'podcast_name': 'My Podcast', 'feed_type': 'subscribed',
             'feed_url': 'https://feeds.example.com'},
            {'slug': 'other-podcast', 'podcast_name': 'Other Podcast', 'feed_type': 'subscribed',
             'feed_url': 'https://feeds.example.com'},
        ],
    },
    EVENT_UPDATE_AVAILABLE: {
        'version': '2.74.0',
        'channel': 'stable',
        'release_date': '2026-07-22',
        'release_url': 'https://github.com/ttlequals0/MinusPod/releases/tag/v2.74.0',
    },
    EVENT_CUE_TEMPLATE_QUIET: {
        'podcast': {'name': 'My Favorite Podcast', 'slug': 'my-favorite-podcast'},
        'template': {'id': 3, 'label': 'break stinger'},
        'last_match_at': '2026-03-01T00:00:00Z',
    },
    EVENT_QUEUE_HELD: {
        'hold_until': '2026-01-01T12:30:00Z',
        'hold_until_local': '2026-01-01T12:30:00+00:00',
        'error_message': 'rate_limit_exceeded: retry after 900 seconds',
        'slug': 'my-podcast',
        'episode_id': 'a1b2c3d4e5f6',
        'podcast_name': 'My Podcast',
    },
    EVENT_QUEUE_RESUMED: {
        'held_since': '2026-01-01T12:15:00Z',
    },
    EVENT_SERVICE_OFFLINE: {
        'service': 'llm',
        'error_message': 'Connection refused',
        'slug': 'my-podcast',
        'episode_id': 'a1b2c3d4e5f6',
        'podcast_name': 'My Podcast',
    },
    EVENT_SERVICE_REACHABLE: {
        'service': 'llm',
        'requeued': 3,
    },
    EVENT_FAILOVER_TRIGGERED: {
        'target': 'llm-a',
        'source': 'auto',
        'reason': 'HTTP 503',
    },
    EVENT_FAILOVER_CANCELLED: {
        'target': 'llm-a',
        'source': 'manual',
        'reason': '',
    },
}


_DUMMY_CONTEXT = {
    'event': 'Episode Processed',
    'timestamp': '',  # overwritten at render time with current UTC
    'timestamp_local': '',  # overwritten at render time with local time
    'podcast': {
        'name': 'Example Podcast',
        'slug': 'example-podcast',
        'auto_process': True,
    },
    'episode': {
        'id': 'abc123',
        'title': 'Example Episode Title',
        'slug': 'example-podcast',
        'url': 'http://your-server:8000/ui/feeds/example-podcast/episodes/abc123',
        'ads_removed': 3,
        'ads_held': 1,
        'ads_not_cut': 1,
        'processing_time_secs': 42.5,
        'processing_time': _format_duration(42.5),
        'llm_cost': 0.0035,
        'llm_cost_display': _format_cost(0.0035),
        'time_saved_secs': 187.0,
        'time_saved': _format_duration(187.0),
        'error_message': None,
    },
}


def _build_context(payload: WebhookPayload) -> dict:
    """Build the template/payload context dict for a webhook event."""
    episode_url = episode_ui_url(payload.slug, payload.episode_id)

    if payload.original_duration is not None and payload.new_duration is not None:
        time_saved_secs = round(payload.original_duration - payload.new_duration, 2)
    else:
        time_saved_secs = None

    rounded_processing = round(payload.processing_time, 2) if payload.processing_time is not None else None
    rounded_cost = round(payload.llm_cost, 6) if payload.llm_cost is not None else None

    return {
        'event': payload.event,
        **_timestamp_fields(),
        'podcast': {
            'name': payload.podcast_name or payload.slug,
            'slug': payload.slug,
            'auto_process': payload.auto_process,
        },
        'episode': {
            'id': payload.episode_id,
            'title': payload.episode_title,
            'slug': payload.slug,
            'url': episode_url,
            'ads_removed': payload.ads_removed,
            'ads_held': payload.ads_held,
            'ads_not_cut': payload.ads_not_cut,
            'processing_time_secs': rounded_processing,
            'processing_time': _format_duration(rounded_processing),
            'llm_cost': rounded_cost,
            'llm_cost_display': _format_cost(rounded_cost),
            'time_saved_secs': time_saved_secs,
            'time_saved': _format_duration(time_saved_secs),
            'error_message': payload.error_message,
        },
    }


def _render_template(template_str, context, json_escape=False):
    """Render a Jinja2 template in a sandboxed environment, JSON-escaping values when asked."""
    env = _json_sandbox_env if json_escape else _sandbox_env
    template = env.from_string(template_str)
    return template.render(**context)


def _render_payload(template_str, context, content_type):
    """Render for a non-text type with values JSON-escaped when that yields valid JSON, else plain."""
    if not _is_text_content_type(content_type):
        try:
            escaped = _render_template(template_str, context, json_escape=True)
            json.loads(escaped)
            return escaped
        except ValueError:
            pass
    return _render_template(template_str, context)


def _is_text_content_type(content_type):
    """True for any text/* content type, ignoring parameters such as charset."""
    return (content_type or '').split(';')[0].strip().lower().startswith('text/')


def _plain_text_fallback(context):
    """Build a readable text fallback from fields present in the event context."""
    podcast = context.get('podcast')
    if isinstance(podcast, dict):
        podcast_name = podcast.get('name')
    else:
        podcast_name = context.get('podcast_name') or podcast
    episode = context.get('episode')
    episode = episode if isinstance(episode, dict) else {}
    template = context.get('template')
    label = context.get('label') or (template.get('label') if isinstance(template, dict) else None)

    route = None
    if context.get('source') and context.get('target'):
        route = f"{context['source']} -> {context['target']}"
    held_until = context.get('hold_until_local')
    requeued = context.get('requeued')
    details = [
        podcast_name,
        episode.get('title'),
        label,
        ' '.join(str(context[key]) for key in ('provider', 'model') if context.get(key)),
        context.get('service'),
        context.get('version'),
        route,
        context.get('reason'),
        f"held until {held_until}" if held_until else None,
        f"requeued {requeued}" if requeued is not None else None,
        context.get('error_message') or episode.get('error_message'),
    ]
    line = f"MinusPod {context.get('event', 'Event')}"
    detail = ' - '.join(str(d) for d in details if d)
    if detail:
        line = f"{line}: {detail}"
    line = ' '.join(line.split())
    return f"[test] {line}" if context.get('test') else line


def _render_body(webhook_config, context):
    """Render the body and report whether the default replaced a failed template."""
    template_str = webhook_config.get('payloadTemplate')
    if not template_str:
        return json.dumps(dict(context)), False

    content_type = webhook_config.get('contentType', 'application/json')
    try:
        return _render_payload(template_str, context, content_type), False
    except TemplateError as exc:
        # Keep alert delivery when an episode-only template fails to render.
        if _is_text_content_type(content_type):
            fallback_kind, body_str = 'plain-text line', _plain_text_fallback(context)
        else:
            fallback_kind, body_str = 'JSON payload', json.dumps(dict(context))
        logger.warning(
            "Jinja2 render error for webhook %s; falling back to the default "
            "%s so the event is not dropped: %s",
            safe_url_for_log(webhook_config.get('url')), fallback_kind, exc,
        )
        return body_str, True


def _prepare_and_dispatch(webhook_config, context, add_test_flag=False,
                          max_attempts=2):
    """Render payload and dispatch to a single webhook. Returns HTTP status or None."""
    return _dispatch_webhook(webhook_config, context, add_test_flag, max_attempts)[0]


def _dispatch_webhook(webhook_config, context, add_test_flag=False,
                      max_attempts=2):
    """Send one webhook and return its status and template-fallback flag."""
    url = webhook_config.get('url')
    if not url:
        return None, False

    if add_test_flag:
        context = dict(context)
        context['test'] = True

    content_type = webhook_config.get('contentType', 'application/json')
    body_str, fell_back = _render_body(webhook_config, context)

    body_bytes = body_str.encode('utf-8')

    headers = {'Content-Type': content_type}
    secret = webhook_config.get('secret')
    if secret:
        sig = hmac.new(
            secret.encode('utf-8'), body_bytes, hashlib.sha256
        ).hexdigest()
        headers['X-MinusPod-Signature'] = f"sha256={sig}"

    # Admin-typed URLs get OPERATOR_CONFIGURED trust. safe_post revalidates every redirect hop
    # against the SSRF rules (a legitimate host could 302 to a private IP) and is single-shot,
    # so the retry loop wraps it.
    last_status = None
    for attempt in range(max_attempts):
        try:
            resp = safe_post(
                url,
                trust=URLTrust.OPERATOR_CONFIGURED,
                timeout=HTTP_TIMEOUT_PROBE,
                max_redirects=HTTP_MAX_REDIRECTS_API,
                data=body_bytes,
                headers=headers,
            )
        except SSRFError as exc:
            log_ssrf_failure(logger, 'webhook delivery', exc, url, with_reason=False)
            return None, fell_back
        except Exception as exc:
            logger.warning(
                "Webhook attempt %d/%d failed for %s (%s)",
                attempt + 1, max_attempts, safe_url_for_log(url), type(exc).__name__,
            )
            continue

        last_status = resp.status_code
        if resp.status_code < 500:
            break

    if last_status is not None:
        logger.info("Webhook delivered to %s (status %d)", safe_url_for_log(url), last_status)
    return last_status, fell_back


def load_webhooks(db=None):
    """Load webhooks list from DB settings."""
    if db is None:
        db = database.Database()
    raw = db.get_setting('webhooks')
    if not raw:
        return []
    try:
        webhooks = json.loads(raw)
        return webhooks if isinstance(webhooks, list) else []
    except (json.JSONDecodeError, TypeError):
        logger.error("Failed to parse webhooks setting from DB")
        return []


def _fire_event_sync(payload: WebhookPayload):
    """Synchronous notification dispatch, run in a daemon thread by fire_event.
    Webhooks and email each get the event; one channel failing never blocks the other."""
    payload.auto_process = _podcast_auto_process(payload.slug)
    context = _build_context(payload)

    for wh in load_webhooks():
        if not wh.get('enabled', False):
            continue
        if payload.event not in wh.get('events', []):
            continue
        try:
            _prepare_and_dispatch(wh, context)
        except Exception as exc:
            logger.error("Unexpected error dispatching webhook to %s (%s)",
                         safe_url_for_log(wh.get('url')), type(exc).__name__)

    email_service.send_event_email(payload.event, context)


def fire_event(event, episode_id, slug, episode_title, processing_time,
               llm_cost, ads_removed=0, ads_held=0, ads_not_cut=0,
               error_message=None, original_duration=None, new_duration=None,
               podcast_name=None):
    """Load webhooks from DB and dispatch to all matching subscribers.

    Dispatches in a daemon thread so the processing pipeline is never blocked.
    """
    if event not in VALID_EVENTS:
        logger.error("Invalid webhook event: %s", event)
        return

    payload = WebhookPayload(
        event=event,
        episode_id=episode_id,
        slug=slug,
        episode_title=episode_title,
        processing_time=processing_time,
        llm_cost=llm_cost,
        ads_removed=ads_removed,
        ads_held=ads_held,
        ads_not_cut=ads_not_cut,
        error_message=None if error_message is None else redact_log_text(error_message),
        original_duration=original_duration,
        new_duration=new_duration,
        podcast_name=podcast_name,
    )

    thread = threading.Thread(
        target=_fire_event_sync,
        args=(payload,),
        daemon=True,
    )
    thread.start()


_alert_lock = threading.Lock()
_last_alert_time = {}
_ALERT_DEDUP_SECS = 300  # 5 minutes
_ALERT_BURST_SECS = 60   # Cross-key cap when dedup_key is used
_REDACTED_ALERT_FIELDS = ('error_message', 'reason', 'feed_url')


def _fire_alert_event(event, context, log_detail, dedup_key=None, dedup=True):
    """Dispatch an operator alert to webhooks and email with a 5-minute dedup per event, or per
    `dedup_key` when alerts for one event must not suppress each other (e.g. per-feed failures).
    Keyed alerts also share a short per-event burst cap so a systemic outage sends one alert,
    not one per feed. Email does not require a webhook: the thread always runs.

    Returns True when dispatched, False when suppressed, so one-shot state-transition callers
    can retry later. ``dedup=False`` sends every call, for events already one per transition."""
    key = dedup_key or event
    now = time.time()
    with _alert_lock:
        if dedup and now - _last_alert_time.get(key, 0.0) < _ALERT_DEDUP_SECS:
            logger.debug("%s alert suppressed (dedup window)", event)
            return False
        if dedup and dedup_key is not None and \
                now - _last_alert_time.get(event, 0.0) < _ALERT_BURST_SECS:
            logger.debug("%s alert suppressed (burst cap)", event)
            return False
        _last_alert_time[key] = now
        _last_alert_time[event] = now

    matching = [w for w in load_webhooks()
                if w.get('enabled', False) and event in w.get('events', [])]

    context = {'event': event, **context}
    # Error text and feed URLs leave the process here, so no query or credential may ride along.
    for field in _REDACTED_ALERT_FIELDS:
        if isinstance(context.get(field), str):
            context[field] = redact_log_text(context[field])

    def _dispatch():
        # Timezone is a DB read; resolve it here, on the background thread,
        # not on the caller's hot path, and only for an alert someone gets.
        context.update(_timestamp_fields())
        for wh in matching:
            try:
                _prepare_and_dispatch(wh, context)
                logger.info("%s webhook sent (%s)", event, log_detail)
            except Exception as exc:
                logger.error("Failed to send %s webhook to %s (%s)",
                             event, safe_url_for_log(wh.get('url')), type(exc).__name__)
        email_service.send_event_email(event, context)

    thread = threading.Thread(target=_dispatch, daemon=True)
    thread.start()
    return True


def fire_auth_failure_event(provider, model, error_message, status_code):
    """Fire an auth failure webhook (invalid or expired credentials)."""
    _fire_alert_event(EVENT_AUTH_FAILURE, {
        'provider': provider,
        'model': model,
        'error_message': str(error_message),
        'status_code': status_code,
    }, f"provider={provider}, status={status_code}")


def fire_limit_exceeded_event(provider, model, error_message, status_code):
    """Fire a spend/quota limit webhook.

    The provider rejected the request because a billing or usage limit is exhausted (monthly
    key limit, out of credits), not bad credentials (Auth Failure) or a per-minute cap
    (Rate Limit Structural).
    """
    _fire_alert_event(EVENT_LIMIT_EXCEEDED, {
        'provider': provider,
        'model': model,
        'error_message': str(error_message),
        'status_code': status_code,
    }, f"provider={provider}, status={status_code}")


def fire_feed_refresh_failed_event(slug, podcast_name, feed_url, error_message,
                                   failure_count):
    """Fire a feed-refresh-failure webhook.

    A podcast's origin RSS feed failed several consecutive refreshes (moved or removed feed,
    wrong URL, publisher down). Deduped per feed. Returns True when dispatched, False when
    suppressed by the dedup or burst caps.
    """
    return _fire_alert_event(EVENT_FEED_REFRESH_FAILED, {
        'slug': slug,
        'podcast_name': podcast_name,
        'feed_url': feed_url,
        'error_message': str(error_message),
        'failure_count': failure_count,
    }, f"slug={slug}, failures={failure_count}",
        dedup_key=f"{EVENT_FEED_REFRESH_FAILED}:{slug}")


def _public_source(source_url):
    """Scheme and host of an upstream source; empty for local feeds."""
    return safe_url_for_log(source_url) if str(source_url).startswith('http') else ''


def fire_feed_library_event(event, slug, podcast_name, feed_type, source_url,
                            changed=None, previous_name=None):
    """Fire Feed Added, Feed Updated or Feed Removed. Never raises; undeduplicated."""
    context = {
        'slug': slug,
        'podcast_name': podcast_name,
        'feed_type': feed_type,
        'feed_url': _public_source(source_url),
    }
    if changed is not None:
        context['changed'] = changed
    if previous_name is not None:
        context['previous_name'] = previous_name
    try:
        return _fire_alert_event(event, context, f"slug={slug}", dedup=False)
    except Exception:
        logger.exception("Failed to fire %s event for %s", event, slug)
        return False


def imported_feed_entry(slug, podcast_name, feed_type, source_url):
    """One feed of a Feeds Imported event."""
    return {'slug': slug, 'podcast_name': podcast_name, 'feed_type': feed_type, 'source_url': source_url}


def fire_feeds_imported_event(source, feeds):
    """Fire one Feeds Imported event for an import that created feeds. Never raises; undeduplicated.

    ``feeds`` holds dicts with slug, podcast_name, feed_type and source_url. The list is capped
    for the webhook payload; ``count`` is always the real total."""
    if not feeds:
        return False
    context = {
        'source': source,
        'count': len(feeds),
        'feeds': [{
            'slug': f['slug'],
            'podcast_name': f['podcast_name'],
            'feed_type': f['feed_type'],
            'feed_url': _public_source(f.get('source_url')),
        } for f in feeds[:FEEDS_IMPORTED_MAX_LISTED]],
    }
    if len(feeds) > FEEDS_IMPORTED_MAX_LISTED:
        context['truncated'] = True
    try:
        return _fire_alert_event(EVENT_FEEDS_IMPORTED, context, f"source={source}, count={len(feeds)}",
                                 dedup=False)
    except Exception:
        logger.exception("Failed to fire %s event", EVENT_FEEDS_IMPORTED)
        return False


def fire_feed_refresh_recovered_event(slug, podcast_name, feed_url, failure_count):
    """Fire when a feed that crossed the failure threshold refreshes successfully again.

    One per recovery: the feed had to fail its way back over the threshold to alert again."""
    return _fire_alert_event(EVENT_FEED_REFRESH_RECOVERED, {
        'slug': slug,
        'podcast_name': podcast_name,
        'feed_url': feed_url,
        'failure_count': failure_count,
    }, f"slug={slug}, failures={failure_count}", dedup=False)


def fire_structural_rate_limit_event(provider, model, limit, used, requested, error_message):
    """Fire a structural-429 webhook.

    A single LLM request structurally exceeds the provider's per-minute token cap. The remedy is
    a smaller detection window or a different provider/tier, not waiting.
    """
    _fire_alert_event(EVENT_RATE_LIMIT_STRUCTURAL, {
        'provider': provider,
        'model': model,
        'limit': limit,
        'used': used,
        'requested': requested,
        'error_message': str(error_message),
    }, f"provider={provider}, limit={limit}, requested={requested}")


def fire_queue_held_event(hold_until, error_message, slug, episode_id, podcast_name):
    """Fire when a provider 429 pauses the queue (#696 hold)."""
    return _fire_alert_event(EVENT_QUEUE_HELD, {
        'hold_until': hold_until,
        'hold_until_local': local_iso(hold_until, get_notification_timezone()),
        'error_message': str(error_message),
        'slug': slug,
        'episode_id': episode_id,
        'podcast_name': podcast_name,
    }, f"hold_until={hold_until}")


def fire_queue_resumed_event(held_since):
    """Fire when the rate-limit hold clears and the queue resumes."""
    return _fire_alert_event(EVENT_QUEUE_RESUMED, {
        'held_since': held_since,
    }, f"held_since={held_since}")


def fire_service_offline_event(service, error_message, slug, episode_id, podcast_name):
    """Fire when an episode defers because `service` is unreachable; one alert per service per 5 min."""
    return _fire_alert_event(EVENT_SERVICE_OFFLINE, {
        'service': service,
        'error_message': str(error_message),
        'slug': slug,
        'episode_id': episode_id,
        'podcast_name': podcast_name,
    }, f"service={service}", dedup_key=f"{EVENT_SERVICE_OFFLINE}:{service}")


def fire_service_reachable_event(service, requeued):
    """Fire when a probe finds `service` back up and deferred episodes re-queue."""
    return _fire_alert_event(EVENT_SERVICE_REACHABLE, {
        'service': service,
        'requeued': requeued,
    }, f"service={service}, requeued={requeued}",
        dedup_key=f"{EVENT_SERVICE_REACHABLE}:{service}")


def fire_failover_event(action: str, target: str, source: str, reason: str | None) -> bool:
    """Notify operators that a target switched to or from its failover config."""
    event = EVENT_FAILOVER_TRIGGERED if action == 'trigger' else EVENT_FAILOVER_CANCELLED
    api_name = next((k for k, v in FAILOVER_API_TARGET_NAMES.items() if v == target), target)
    return _fire_alert_event(event, {
        'target': api_name,
        'source': source,
        'reason': reason or '',
    }, f"target={api_name}, source={source}", dedup_key=f"{event}:{target}", dedup=False)


def fire_update_available_event(version, channel, release_date, url):
    """Fire an update-available webhook.

    A newer release is available on the selected update channel. Deduped per version so each
    release gets its own alert.
    """
    _fire_alert_event(EVENT_UPDATE_AVAILABLE, {
        'version': version,
        'channel': channel,
        'release_date': release_date,
        'release_url': url,
    }, f"update {version} ({channel})",
        dedup_key=f"update:{version}")


def fire_cue_template_quiet_event(slug, podcast_name, template_id, template_label,
                                  last_match_at, suggested_threshold=None):
    """Fire a cue-template-quiet webhook: a cue-only feed's template stopped
    matching recent episodes. ``suggested_threshold`` is the value its recent
    near-misses would have needed, when one was derived. Deduped per template."""
    context = {
        'podcast': {'name': podcast_name, 'slug': slug},
        'template': {'id': template_id, 'label': template_label,
                     'suggested_threshold': suggested_threshold},
        'last_match_at': last_match_at,
    }
    return _fire_alert_event(EVENT_CUE_TEMPLATE_QUIET, context,
                             f"template {template_id} on {slug}",
                             dedup_key=f"cue-quiet:{slug}:{template_id}")


def render_template_preview(template_string, content_type='application/json'):
    """Render a Jinja2 template with dummy data for validation/preview.

    Raises jinja2.TemplateError on invalid templates so callers can surface it.
    """
    context = dict(_DUMMY_CONTEXT)
    context.update(_timestamp_fields())
    return _render_payload(template_string, context, content_type)


def _episode_test_context(event):
    """Build an episode-shaped context (Episode Processed or Episode Failed) for a test delivery.

    Episode Processed tries the most recent completed processing_history entry, falling back
    to placeholder data. Episode Failed always uses placeholders (no "most recent failure" query).
    """
    if event in _EPISODE_EVENTS:
        try:
            db = database.Database()
            row = db.get_latest_completed_processing()
            if row:
                payload = WebhookPayload(
                    event=event,
                    episode_id=row['episode_id'],
                    slug=row['podcast_slug'],
                    episode_title=row['episode_title'],
                    processing_time=row['processing_duration_seconds'],
                    llm_cost=row['llm_cost'],
                    ads_removed=row['ads_detected'],
                    original_duration=row['original_duration'],
                    new_duration=row['new_duration'],
                    podcast_name=row.get('podcast_title'),
                    auto_process=_podcast_auto_process(row['podcast_slug']),
                )
                return _build_context(payload)
        except Exception:
            logger.debug("Could not load real data for test webhook, using placeholders")
        context = dict(_DUMMY_CONTEXT)
        context.update(_timestamp_fields())
        context['event'] = event
        return context

    payload = WebhookPayload(event=EVENT_EPISODE_FAILED, **_FAILED_SAMPLE)
    return _build_context(payload)


def _build_test_context(event):
    """Build the render context for one test delivery, matching the real
    payload shape for `event` (see docs/api-and-webhooks.md)."""
    if event in _EPISODE_EVENTS or event == EVENT_EPISODE_FAILED:
        return _episode_test_context(event)
    sample = _ALERT_SAMPLE_CONTEXTS.get(event)
    if sample is None:
        # Unknown/legacy event value stored on the webhook; fall back to
        # the universal sample rather than dropping the test delivery.
        return _episode_test_context(EVENT_EPISODE_PROCESSED)
    return {'event': event, **sample, **_timestamp_fields()}


def fire_test_event(webhook_config):
    """Send one test payload per subscribed event and report delivery and fallback status."""
    events = list(dict.fromkeys(webhook_config.get('events') or [])) or [EVENT_EPISODE_PROCESSED]

    results = []
    for event in events:
        context = _build_test_context(event)
        status, fell_back = _dispatch_webhook(
            webhook_config, context, add_test_flag=True, max_attempts=1)
        delivered = status is not None and 200 <= status < 300
        # Report the event actually sent (context['event']), not the raw
        # stored value: they only diverge for an unrecognized/legacy event
        # name, which falls back to an Episode Processed sample.
        results.append({
            'event': context['event'],
            'delivered': delivered,
            'templateFallback': fell_back,
        })
    return results
