"""Native email notifications.

Per-event emails through an operator-configured SMTP server, sharing the event stream (and
alert dedup window) with webhooks. One SMTP connection per send with a hard timeout, so calls
are safe from webhook dispatch daemon threads. ``send_event_email`` never raises into its
caller: a broken mail server must not break episode processing.

Multipart: plain text in the reference mailer's "Label:  value" style plus an HTML alternative
with the logo embedded via CID (no external fetch).
"""
import functools
import html
import json
import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import make_msgid

from utils.http import redact_log_text
from utils.paths import LOGO_PATH
from utils.url import validate_outbound_host

logger = logging.getLogger('podcast.email')

SMTP_TIMEOUT_SECONDS = 10
VALID_SECURITY = ('none', 'starttls', 'ssl')
DEFAULT_EVENTS = [
    'Episode Failed', 'Auth Failure', 'Limit Exceeded', 'Rate Limit Structural',
    'Feed Refresh Failed', 'Feed Refresh Recovered', 'Update Available', 'Cue Template Quiet',
    'Queue Held', 'Queue Resumed', 'Service Offline', 'Service Reachable',
    'Failover Triggered', 'Failover Cancelled',
]


@dataclass
class EmailConfig:
    enabled: bool
    events: list
    host: str
    port: int
    security: str
    username: str
    password: str | None
    from_addr: str
    recipients: list


def parse_recipients(raw: str) -> list:
    """Split a comma-separated recipient string into a clean address list."""
    return [part.strip() for part in (raw or '').split(',') if part.strip()]


def load_email_config(db=None) -> EmailConfig:
    """Load the email notification settings; safe defaults for missing rows."""
    if db is None:
        from database import Database  # deferred to avoid circular imports
        db = Database()

    raw_events = db.get_setting('email_events')
    try:
        events = json.loads(raw_events) if raw_events else list(DEFAULT_EVENTS)
        if not isinstance(events, list):
            events = list(DEFAULT_EVENTS)
    except (ValueError, TypeError):
        events = list(DEFAULT_EVENTS)

    try:
        port = int(db.get_setting('email_smtp_port') or 587)
    except (ValueError, TypeError):
        port = 587

    security = (db.get_setting('email_smtp_security') or 'starttls').lower()
    if security not in VALID_SECURITY:
        security = 'starttls'

    return EmailConfig(
        enabled=(db.get_setting('email_enabled') or 'false') == 'true',
        events=events,
        host=(db.get_setting('email_smtp_host') or '').strip(),
        port=port,
        security=security,
        username=(db.get_setting('email_smtp_username') or '').strip(),
        password=db.get_secret('email_smtp_password'),
        from_addr=(db.get_setting('email_smtp_from') or '').strip(),
        recipients=parse_recipients(db.get_setting('email_recipients') or ''),
    )


def is_send_ready(cfg: EmailConfig) -> bool:
    return bool(cfg.enabled and cfg.host and cfg.from_addr and cfg.recipients)


def _value(v) -> str:
    return '-' if v is None or v == '' else str(v)


def _display_timestamp(ctx) -> str:
    """Timestamp row value: local time, falling back to the UTC value when
    the configured zone is UTC (offset '+00:00') so it is not shown twice."""
    local = ctx.get('timestamp_local')
    if local and not local.endswith('+00:00'):
        return _value(local)
    return _value(ctx.get('timestamp'))


def _episode_ref(ctx):
    return f"{_value(ctx.get('podcast_name'))} ({_value(ctx.get('slug'))}:{_value(ctx.get('episode_id'))})"


def _fmt_episode_processed(ctx):
    podcast = ctx.get('podcast', {})
    episode = ctx.get('episode', {})
    subject = (f"[MinusPod] Episode Processed: {podcast.get('name', 'unknown')}"
               f" - {episode.get('title', 'unknown')}")
    rows = [
        ('Podcast', _value(podcast.get('name'))),
        ('Episode', _value(episode.get('title'))),
        ('Ads removed', _value(episode.get('ads_removed'))),
        ('Time saved', _value(episode.get('time_saved'))),
        ('Processing time', _value(episode.get('processing_time'))),
        ('LLM cost', _value(episode.get('llm_cost_display'))),
    ]
    if episode.get('ads_held'):
        rows.append(('Ads held for review', _value(episode.get('ads_held'))))
    if episode.get('ads_not_cut'):
        rows.append(('Detections not cut', _value(episode.get('ads_not_cut'))))
    rows += [
        ('URL', _value(episode.get('url'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, None


def _fmt_episode_awaiting_approval(ctx):
    podcast = ctx.get('podcast', {})
    episode = ctx.get('episode', {})
    subject = (f"[MinusPod] Episode Awaiting Approval: {podcast.get('name', 'unknown')}"
               f" - {episode.get('title', 'unknown')}")
    rows = [
        ('Podcast', _value(podcast.get('name'))),
        ('Episode', _value(episode.get('title'))),
        ('Ads removed', _value(episode.get('ads_removed'))),
        ('Time saved', _value(episode.get('time_saved'))),
        ('Processing time', _value(episode.get('processing_time'))),
        ('LLM cost', _value(episode.get('llm_cost_display'))),
    ]
    if episode.get('ads_held'):
        rows.append(('Ads held for review', _value(episode.get('ads_held'))))
    rows += [
        ('URL', _value(episode.get('url'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, ('The episode stays out of your feed until you approve it '
                           'on the episode page or the Queue page.')


def _fmt_episode_pending_review(ctx):
    podcast = ctx.get('podcast', {})
    episode = ctx.get('episode', {})
    subject = (f"[MinusPod] Episode Pending Review: {podcast.get('name', 'unknown')}"
               f" - {episode.get('title', 'unknown')}")
    rows = [
        ('Podcast', _value(podcast.get('name'))),
        ('Episode', _value(episode.get('title'))),
        ('Detections held for review', _value(episode.get('ads_held'))),
        ('Ads removed', _value(episode.get('ads_removed'))),
        ('Time saved', _value(episode.get('time_saved'))),
        ('URL', _value(episode.get('url'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, ('Approve or reject the held detections on the episode page or '
                           'the Queue page Episode review tab. Unless the episode is also '
                           'awaiting approval, it is already served with those '
                           'detections left in.')


def _fmt_episode_failed(ctx):
    podcast = ctx.get('podcast', {})
    episode = ctx.get('episode', {})
    subject = (f"[MinusPod] Episode Failed: {podcast.get('name', 'unknown')}"
               f" - {episode.get('title', 'unknown')}")
    rows = [
        ('Podcast', f"{_value(podcast.get('name'))} ({_value(podcast.get('slug'))})"),
        ('Episode', _value(episode.get('title'))),
        ('Episode ID', _value(episode.get('id'))),
        ('URL', _value(episode.get('url'))),
        ('Error', _value(episode.get('error_message'))),
        ('Processing time', _value(episode.get('processing_time'))),
        ('LLM cost', _value(episode.get('llm_cost_display'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, None


def _provider_alert_rows(ctx):
    return [
        ('Provider', _value(ctx.get('provider'))),
        ('Model', _value(ctx.get('model'))),
        ('Status code', _value(ctx.get('status_code'))),
        ('Error', _value(ctx.get('error_message'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]


def _fmt_auth_failure(ctx):
    subject = (f"[MinusPod] Auth Failure: {ctx.get('provider', 'unknown')}"
               f" / {ctx.get('model', 'unknown')}")
    return subject, _provider_alert_rows(ctx), \
        'Check or rotate the API key for this provider.'


def _fmt_limit_exceeded(ctx):
    subject = (f"[MinusPod] Limit Exceeded: {ctx.get('provider', 'unknown')}"
               f" / {ctx.get('model', 'unknown')}")
    return subject, _provider_alert_rows(ctx), \
        ('Add credits or raise the limit, then reprocess the '
         'affected episode manually (it will not auto-retry).')


def _fmt_rate_limit_structural(ctx):
    subject = (f"[MinusPod] Structural Rate Limit: {ctx.get('provider', 'unknown')}"
               f" / {ctx.get('model', 'unknown')}")
    rows = [
        ('Provider', _value(ctx.get('provider'))),
        ('Model', _value(ctx.get('model'))),
        ('Per-minute cap', _value(ctx.get('limit'))),
        ('Used this minute', _value(ctx.get('used'))),
        ('Requested', _value(ctx.get('requested'))),
        ('Error', _value(ctx.get('error_message'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, ('Retrying will not help. Shrink the detection window '
                           'or move to a higher provider tier.')


def _fmt_feed_refresh_failed(ctx):
    subject = f"[MinusPod] Feed Refresh Failed: {ctx.get('podcast_name', 'unknown')}"
    rows = [
        ('Podcast', f"{_value(ctx.get('podcast_name'))} ({_value(ctx.get('slug'))})"),
        ('Feed URL', _value(ctx.get('feed_url'))),
        ('Consecutive failures', _value(ctx.get('failure_count'))),
        ('Error', _value(ctx.get('error_message'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, ('Check the podcast feed URL in the feed settings. '
                           'The publisher may have moved the feed, or their '
                           'server may be temporarily down. If the URL loads '
                           'fine, check the MinusPod logs for the error '
                           'detail.')


def _feed_library_rows(ctx):
    return [
        ('Podcast', f"{_value(ctx.get('podcast_name'))} ({_value(ctx.get('slug'))})"),
        ('Feed type', _value(ctx.get('feed_type'))),
        ('Source', _value(ctx.get('feed_url'))),
    ]


def _fmt_feed_added(ctx):
    subject = f"[MinusPod] Feed Added: {ctx.get('podcast_name', 'unknown')}"
    rows = _feed_library_rows(ctx) + [('Timestamp', _display_timestamp(ctx))]
    return subject, rows, None


def _fmt_feed_updated(ctx):
    subject = f"[MinusPod] Feed Updated: {ctx.get('podcast_name', 'unknown')}"
    rows = _feed_library_rows(ctx)
    rows.append(('Changed', ', '.join(ctx.get('changed') or []) or 'unknown'))
    if ctx.get('previous_name'):
        rows.append(('Previous name', _value(ctx.get('previous_name'))))
    rows.append(('Timestamp', _display_timestamp(ctx)))
    return subject, rows, None


def _fmt_feed_removed(ctx):
    subject = f"[MinusPod] Feed Removed: {ctx.get('podcast_name', 'unknown')}"
    rows = _feed_library_rows(ctx) + [('Timestamp', _display_timestamp(ctx))]
    return subject, rows, None


FEEDS_IMPORTED_MAX_NAMES = 50


def _fmt_feeds_imported(ctx):
    count = ctx.get('count') or 0
    noun = 'feed' if count == 1 else 'feeds'
    subject = f"[MinusPod] Feeds Imported: {count} {noun}"
    source = {'opml': 'OPML', 'config': 'Configuration'}.get(ctx.get('source'), _value(ctx.get('source')))
    rows = [('Import type', source), ('Feeds added', _value(count))]
    feeds = ctx.get('feeds') or []
    for feed in feeds[:FEEDS_IMPORTED_MAX_NAMES]:
        rows.append(('Feed', f"{_value(feed.get('podcast_name'))} ({_value(feed.get('slug'))})"))
    if count > FEEDS_IMPORTED_MAX_NAMES:
        rows.append(('More', f"{count - FEEDS_IMPORTED_MAX_NAMES} more feeds added"))
    rows.append(('Timestamp', _display_timestamp(ctx)))
    return subject, rows, None


def _fmt_feed_refresh_recovered(ctx):
    subject = f"[MinusPod] Feed Refresh Recovered: {ctx.get('podcast_name', 'unknown')}"
    rows = [
        ('Podcast', f"{_value(ctx.get('podcast_name'))} ({_value(ctx.get('slug'))})"),
        ('Feed URL', _value(ctx.get('feed_url'))),
        ('Failures before recovery', _value(ctx.get('failure_count'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, 'The feed refreshed successfully again. No action is needed.'


def _fmt_cue_template_quiet(ctx):
    podcast = ctx.get('podcast', {})
    template = ctx.get('template', {})
    subject = f"[MinusPod] Cue Template Quiet: {podcast.get('name', 'unknown')}"
    rows = [
        ('Podcast', f"{_value(podcast.get('name'))} ({_value(podcast.get('slug'))})"),
        ('Template', _value(template.get('label'))),
        ('Template ID', _value(template.get('id'))),
        ('Last matched', _value(ctx.get('last_match_at'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, ('This cue template has stopped matching recent '
                           'episodes on a cue-only feed. The publisher may '
                           'have changed the sound; recapture the cue or '
                           'review the feed.')


def _fmt_update_available(ctx):
    version = _value(ctx.get('version'))
    subject = f"[MinusPod] Update Available: {version}"
    rows = [
        ('Version', version),
        ('Channel', _value(ctx.get('channel'))),
        ('Released', _value(ctx.get('release_date'))),
        ('Release notes', _value(ctx.get('release_url'))),
    ]
    return subject, rows, ('A newer MinusPod release is available on your '
                           'selected channel. Pull the new image to update.')


def _fmt_queue_held(ctx):
    held_until = ctx.get('hold_until_local') or ctx.get('hold_until')
    subject = f"[MinusPod] Queue Held until {_value(held_until)}"
    rows = [
        ('Held until', _value(held_until)),
        ('Tripped by', _episode_ref(ctx)),
        ('Error', _value(ctx.get('error_message'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, ('The LLM provider returned a rate limit with a reset time. '
                           'The episode is back in the queue and processing resumes '
                           'on its own when the reset passes.')


def _fmt_queue_resumed(ctx):
    subject = "[MinusPod] Queue Resumed: provider rate limit lifted"
    rows = [
        ('Held since', _value(ctx.get('held_since'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, None


def _fmt_service_offline(ctx):
    subject = f"[MinusPod] Service Offline: {_value(ctx.get('service'))}"
    rows = [
        ('Service', _value(ctx.get('service'))),
        ('Tripped by', _episode_ref(ctx)),
        ('Error', _value(ctx.get('error_message'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, ('Episodes defer instead of failing while the service is down. '
                           'The offline queue probes it every few minutes and re-queues '
                           'them when it answers.')


def _fmt_service_reachable(ctx):
    subject = f"[MinusPod] Service Reachable: {_value(ctx.get('service'))}"
    rows = [
        ('Service', _value(ctx.get('service'))),
        ('Episodes re-queued', _value(ctx.get('requeued'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, None


def _fmt_failover_triggered(ctx):
    subject = f"[MinusPod] Failover Triggered: {_value(ctx.get('target'))}"
    rows = [
        ('Target', _value(ctx.get('target'))),
        ('Source', _value(ctx.get('source'))),
        ('Reason', _value(ctx.get('reason'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    if ctx.get('source') == 'manual':
        back = 'It stays on failover until you cancel it.'
    else:
        back = ("It switches back automatically once that target's regular "
                'configuration is reachable again.')
    return subject, rows, f'Requests for this target now use its failover configuration. {back}'


def _fmt_failover_cancelled(ctx):
    subject = f"[MinusPod] Failover Cancelled: {_value(ctx.get('target'))}"
    rows = [
        ('Target', _value(ctx.get('target'))),
        ('Source', _value(ctx.get('source'))),
        ('Timestamp', _display_timestamp(ctx)),
    ]
    return subject, rows, None


FORMATTERS = {
    'Episode Processed': _fmt_episode_processed,
    'Episode Awaiting Approval': _fmt_episode_awaiting_approval,
    'Episode Pending Review': _fmt_episode_pending_review,
    'Episode Failed': _fmt_episode_failed,
    'Auth Failure': _fmt_auth_failure,
    'Limit Exceeded': _fmt_limit_exceeded,
    'Rate Limit Structural': _fmt_rate_limit_structural,
    'Feed Refresh Failed': _fmt_feed_refresh_failed,
    'Feed Refresh Recovered': _fmt_feed_refresh_recovered,
    'Feed Added': _fmt_feed_added,
    'Feed Updated': _fmt_feed_updated,
    'Feed Removed': _fmt_feed_removed,
    'Feeds Imported': _fmt_feeds_imported,
    'Update Available': _fmt_update_available,
    'Cue Template Quiet': _fmt_cue_template_quiet,
    'Queue Held': _fmt_queue_held,
    'Queue Resumed': _fmt_queue_resumed,
    'Service Offline': _fmt_service_offline,
    'Service Reachable': _fmt_service_reachable,
    'Failover Triggered': _fmt_failover_triggered,
    'Failover Cancelled': _fmt_failover_cancelled,
}


def _render_plain(rows, action_hint) -> str:
    width = max(len(label) for label, _ in rows) + 1
    lines = [f"{label + ':':<{width}} {value}" for label, value in rows]
    if action_hint:
        lines += ['', f"Action: {action_hint}"]
    return '\n'.join(lines) + '\n'


def _render_html(rows, action_hint, logo_cid: str | None) -> str:
    parts = ['<div style="font-family: sans-serif; max-width: 600px;">']
    if logo_cid:
        parts.append(
            f'<img src="cid:{logo_cid}" alt="MinusPod" height="48" '
            f'style="margin: 0 0 16px 0;">'
        )
    parts.append('<table style="border-collapse: collapse; font-size: 14px;">')
    for label, value in rows:
        parts.append(
            '<tr>'
            f'<td style="padding: 4px 16px 4px 0; color: #666; '
            f'vertical-align: top; white-space: nowrap;">{html.escape(label)}</td>'
            f'<td style="padding: 4px 0;">{html.escape(value)}</td>'
            '</tr>'
        )
    parts.append('</table>')
    if action_hint:
        parts.append(
            f'<p style="font-size: 14px; margin-top: 16px;">'
            f'<strong>Action:</strong> {html.escape(action_hint)}</p>'
        )
    parts.append('</div>')
    return ''.join(parts)


@functools.lru_cache(maxsize=1)
def _logo_bytes() -> bytes | None:
    try:
        return LOGO_PATH.read_bytes()
    except OSError:
        logger.warning("Email logo not found at %s; sending without it", LOGO_PATH)
        return None


def build_message(subject, rows, action_hint, from_addr, recipients) -> EmailMessage:
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = from_addr
    msg['To'] = ', '.join(recipients)
    msg.set_content(_render_plain(rows, action_hint))

    logo = _logo_bytes()
    logo_cid = make_msgid() if logo else None
    msg.add_alternative(
        _render_html(rows, action_hint,
                     logo_cid.strip('<>') if logo_cid else None),
        subtype='html',
    )
    if logo:
        # The html alternative is the last payload part; attach the logo as a
        # related resource so <img src="cid:..."> resolves offline.
        msg.get_payload()[-1].add_related(
            logo, maintype='image', subtype='png', cid=logo_cid)
    return msg


def _send(cfg: EmailConfig, msg: EmailMessage) -> None:
    """Deliver one message; raises on failure. One connection per call.

    Revalidates the host at connect time so a DNS rebind cannot point a saved hostname at a
    blocked target (as webhooks do via safe_post).
    """
    validate_outbound_host(cfg.host, cfg.port)
    context = ssl.create_default_context()
    if cfg.security == 'ssl':
        smtp = smtplib.SMTP_SSL(cfg.host, cfg.port,
                                timeout=SMTP_TIMEOUT_SECONDS, context=context)
    else:
        smtp = smtplib.SMTP(cfg.host, cfg.port, timeout=SMTP_TIMEOUT_SECONDS)
    with smtp:
        if cfg.security == 'starttls':
            smtp.starttls(context=context)
            smtp.ehlo()
        if cfg.username and cfg.password:
            smtp.login(cfg.username, cfg.password)
        elif cfg.username:
            logger.warning(
                "SMTP username is set but no password is available "
                "(missing or not decryptable); connecting without login")
        smtp.send_message(msg)


def send_event_email(event: str, context: dict) -> None:
    """Send a notification email for an event. Never raises."""
    try:
        cfg = load_email_config()
        if not is_send_ready(cfg) or event not in cfg.events:
            return
        formatter = FORMATTERS.get(event)
        if formatter is None:
            return
        subject, rows, action_hint = formatter(context)
        msg = build_message(subject, rows, action_hint,
                            cfg.from_addr, cfg.recipients)
        _send(cfg, msg)
        logger.info("Notification email sent (%s) to %d recipient(s)",
                    event, len(cfg.recipients))
    except Exception:
        logger.exception("Notification email failed (%s)", event)


def send_test_email(db=None):
    """Send a test email using the saved settings; returns (success, message)."""
    if db is None:
        from database import Database  # deferred to avoid circular imports
        db = Database()
    cfg = load_email_config(db)
    if not is_send_ready(cfg):
        return False, ('Email notifications are not configured: save an SMTP '
                       'host, from address, and at least one recipient, and '
                       'turn them on first')
    if cfg.username and not cfg.password and db.get_setting('email_smtp_password'):
        return False, ('A password is stored but cannot be decrypted; check '
                       'the encryption key (MINUSPOD_MASTER_PASSPHRASE or the '
                       'generated key), then save the password again')
    rows = [
        ('What', 'Test email from MinusPod'),
        ('SMTP server', f"{cfg.host}:{cfg.port} ({cfg.security})"),
        ('Recipients', ', '.join(cfg.recipients)),
    ]
    try:
        msg = build_message('[MinusPod] Test Email', rows,
                            'No action needed. Your email notifications work.',
                            cfg.from_addr, cfg.recipients)
        _send(cfg, msg)
        return True, f"Test email sent to {len(cfg.recipients)} recipient(s)"
    except Exception as e:
        logger.exception("Test email failed")
        return False, redact_log_text(f"Sending failed: {e}")
