"""Gunicorn configuration.

Mirrors the flags previously inlined in ``entrypoint.sh`` so lifecycle hooks
(``on_starting``, ``post_fork``, ``when_ready``) can be wired from a tracked
config file rather than command-line arguments.
"""

from __future__ import annotations

import logging
import os
import resource
import sys

from gunicorn.glogging import Logger

from utils.feed_port import parse_client_port, parse_feed_port
from utils.http import redact_feed_credentials
from utils.log_format import (
    QueryStringRedactingFilter, guard_handler_errors, install_exception_hooks, make_formatter)

# Resolves to /app/src in the image, where this file sits at /app/gunicorn.conf.py.
_SRC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")

_app_port = os.environ.get("MINUSPOD_PORT", "8000")
_env_bind = os.environ.get("GUNICORN_BIND", "")
_env_binds = [b.strip() for b in _env_bind.split(",") if b.strip()]
_main_port = None if _env_binds or not _app_port.isdigit() else int(_app_port)
_feed_port = parse_feed_port(os.environ.get("MINUSPOD_FEED_PORT"), _main_port)
_client_port = parse_client_port(os.environ.get("MINUSPOD_CLIENT_PORT"), _main_port, _feed_port)
if _env_binds:
    bind = _env_binds
    # Every address on the feed port would leave no way to reach the UI or API.
    if _feed_port and all(b.endswith(f":{_feed_port}") for b in bind):
        raise ValueError("GUNICORN_BIND needs an address on a port other than MINUSPOD_FEED_PORT")
    if _client_port and all(b.endswith(f":{_client_port}") for b in bind):
        raise ValueError("GUNICORN_BIND needs an address on a port other than MINUSPOD_CLIENT_PORT")
else:
    bind = [f"0.0.0.0:{_app_port}"]
    if _feed_port:
        bind.append(f"0.0.0.0:{_feed_port}")
    if _client_port:
        bind.append(f"0.0.0.0:{_client_port}")
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
threads = int(os.environ.get("GUNICORN_THREADS", "8"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "600"))
graceful_timeout = int(os.environ.get("GUNICORN_GRACEFUL_TIMEOUT", "330"))
keepalive = int(os.environ.get("GUNICORN_KEEPALIVE", "5"))

worker_class = "gthread"
# On some Macs a sendfile() response on a reused non-loopback connection arrives malformed.
if sys.platform == "darwin":
    sendfile = False
accesslog = os.environ.get("GUNICORN_ACCESS_LOG", "-") or None
errorlog = os.environ.get("GUNICORN_ERROR_LOG", "-") or None
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")
access_log_format = '%(h)s %(l)s %(u)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(f)s" "%(a)s"'


class RedactingLogger(Logger):
    def setup(self, cfg):
        super().setup(cfg)
        guard_handler_errors()
        for log in (self.error_log, self.access_log):
            for handler in log.handlers:
                if not any(isinstance(f, QueryStringRedactingFilter) for f in handler.filters):
                    handler.addFilter(QueryStringRedactingFilter())
        # Text mode keeps gunicorn's own formatters; only json needs a level field.
        if os.environ.get("LOG_FORMAT", "text").lower() == "json":
            fmt = make_formatter("json")
            for log in (self.error_log, self.access_log):
                for handler in log.handlers:
                    handler.setFormatter(fmt)

    def atoms(self, resp, req, environ, request_time):
        values = super().atoms(resp, req, environ, request_time)
        values['U'] = redact_feed_credentials(values.get('U', ''))
        values['f'] = redact_feed_credentials(values.get('f', ''))
        return values


logger_class = RedactingLogger

_log = logging.getLogger("gunicorn.lifecycle")
_runtime_lock_fd = None


def _raise_nofile_limit():
    """Lift a low soft open-files limit (macOS defaults to 256) toward min(hard, 10240)."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = 10240 if hard == resource.RLIM_INFINITY else min(hard, 10240)
        if soft != resource.RLIM_INFINITY and soft < target:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (ValueError, OSError):
        pass


def on_starting(server):
    """Master-only, pre-fork.

    BEST-EFFORT schema pre-init. Runs Database() in the master so that
    the first worker's request doesn't pay migration latency and so the
    migrations don't race between two newly-forked workers. If the
    master can't open the DB (volume mount race, permissions flap, WAL
    header from a still-dying previous container), we log and let the
    workers try -- they'll apply migrations on first access. Failing
    the master here causes a fatal crash-loop that's worse than the
    race it was trying to prevent.

    Also drops the master's connection + singleton before fork so
    workers don't inherit a live WAL handle. Each worker opens its own
    SQLite connection via post_fork + lazy Database().
    """
    global _runtime_lock_fd
    _raise_nofile_limit()
    if _SRC_DIR not in sys.path:
        sys.path.insert(0, _SRC_DIR)
    try:
        from maintenance_lock import acquire_runtime_lock
        _runtime_lock_fd = acquire_runtime_lock()
        from database import Database
        db = Database()
        # No chapter regeneration thread survived the restart, so every stamp is dead.
        cleared = db.clear_chapters_regen_stamps()
        if cleared:
            _log.warning("gunicorn on_starting: cleared %d stale chapter "
                         "regeneration stamps", cleared)
        try:
            if hasattr(db, '_local') and hasattr(db._local, 'connection'):
                conn = db._local.connection
                if conn is not None:
                    conn.close()
                db._local.connection = None
        finally:
            Database._instance = None
        _log.info("gunicorn on_starting: schema init complete")
    except Exception:
        _log.warning(
            "gunicorn on_starting: schema pre-init failed (%s); workers "
            "will re-attempt on first request. Investigate if this is "
            "not a transient volume / container-handoff race.",
            sys.exc_info()[1],
            exc_info=False,
        )
        # Make sure a partially-materialised singleton doesn't linger
        # into the worker forks.
        try:
            from database import Database as _Db
            _Db._instance = None
        except Exception:
            pass


def post_fork(server, worker):
    """Per-worker, post-fork.

    Reset the ``Database`` singleton so each worker opens its own sqlite
    connection instead of inheriting the master's fds. Fork-inherited
    SQLite connections corrupt state the moment two workers hit them;
    a reset failure is serious enough to refuse serving from this worker.
    """
    if _SRC_DIR not in sys.path:
        sys.path.insert(0, _SRC_DIR)
    install_exception_hooks()
    from database import Database
    Database._instance = None


def when_ready(server):
    """Master, after all workers booted."""
    _log.info("gunicorn when_ready: workers=%s threads=%s", workers, threads)
    if _feed_port and not any(b.endswith(f":{_feed_port}") for b in bind):
        server.log.warning(
            "MINUSPOD_FEED_PORT=%d is set but GUNICORN_BIND has no address on that port; "
            "the feed-only listener is not reachable.", _feed_port)
    if _client_port and not any(b.endswith(f":{_client_port}") for b in bind):
        server.log.warning(
            "MINUSPOD_CLIENT_PORT=%d is set but GUNICORN_BIND has no address on that port; "
            "the client listener is not reachable.", _client_port)
    # In-process limiter storage is per-process, so N workers means ~N x the
    # declared rate limits (login lockout is DB-backed and unaffected).
    storage = os.environ.get("RATE_LIMIT_STORAGE_URI", "memory-threadsafe://")
    if workers > 1 and storage.startswith("memory"):
        server.log.info(
            "Rate limits are per-worker: %d workers with %s storage give ~%dx "
            "the configured limits. Set RATE_LIMIT_STORAGE_URI=redis://... to "
            "share counters.", workers, storage, workers)
