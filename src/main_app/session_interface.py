import time
from datetime import datetime, timedelta, timezone

from flask import g
from flask.sessions import SecureCookieSessionInterface
from itsdangerous import BadData

from api.auth_state import (
    CLOCK_SKEW_SECONDS, SESSION_LAST_USED_KEY, SESSION_REMEMBERED_KEY, auth_check_failed,
    cookie_auth, session_cookie_secure, session_ended_during_request, session_limit_seconds, stored_auth,
    valid_last_used,
)

_WRITES_COOKIE = 'session_cookie_is_written'


class IdleExpiryCookieSessionInterface(SecureCookieSessionInterface):
    """Per-session cookie expiry, and a signing-time last-used for pre-upgrade cookies."""

    def save_session(self, app, session, response):
        # Resolve first so an expired or revoked session is deleted, not re-signed empty.
        cookie_auth()
        setattr(g, _WRITES_COOKIE, bool(session) and self.should_set_cookie(app, session)
                or (not session and session.modified))
        result = super().save_session(app, session, response)
        # A route marks a versioned, private-cacheable response; Vary: Cookie would defeat that cache.
        if getattr(response, 'skip_cookie_vary', False):
            kept = [v for v in response.vary if v.lower() != 'cookie']
            if kept:
                response.headers['Vary'] = ', '.join(kept)
            else:
                response.headers.pop('Vary', None)
        return result

    def get_cookie_secure(self, app):
        configured = super().get_cookie_secure(app)
        # Flask asks on every response; only one that writes or deletes the cookie needs the saved address.
        if not g.get(_WRITES_COOKIE):
            return configured
        return session_cookie_secure(configured)

    def should_set_cookie(self, app, session):
        state = cookie_auth()
        if auth_check_failed() or (state is not None and state.token_id is not None):
            return False
        if session_ended_during_request():
            return False
        # Without a session check (anonymous, probes, feeds) only a change is saved.
        if state is None:
            return session.modified
        return super().should_set_cookie(app, session)

    def get_expiration_time(self, app, session):
        if not session.permanent:
            return None
        auth = stored_auth()
        if auth is not None and auth.limit_seconds is not None:
            seconds = auth.limit_seconds
        else:
            seconds = session_limit_seconds(bool(session.get(SESSION_REMEMBERED_KEY, False)))
        return datetime.now(timezone.utc) + timedelta(seconds=seconds)

    def open_session(self, app, request):
        serializer = self.get_signing_serializer(app)
        if serializer is None:
            return None
        cookie = request.cookies.get(self.get_cookie_name(app))
        if not cookie:
            return self.session_class()
        max_age = int(app.permanent_session_lifetime.total_seconds())
        try:
            # Verify signature without itsdangerous's strict age < 0 check so a
            # small backward clock step (e.g. NTP sync crossing a second boundary)
            # doesn't silently drop the session; apply CLOCK_SKEW_SECONDS instead.
            data, signed_at = serializer.loads(cookie, max_age=None, return_timestamp=True)
        except BadData:
            return self.session_class()
        age = time.time() - signed_at.timestamp()
        if age > max_age or age < -CLOCK_SKEW_SECONDS:
            return self.session_class()
        # No stamp means a cookie from before last-used was recorded: age it from signing.
        if data.get('authenticated') and not valid_last_used(data.get(SESSION_LAST_USED_KEY)):
            data[SESSION_LAST_USED_KEY] = signed_at.timestamp()
        return self.session_class(data)
