"""Bounded, payload-free operational diagnostics for self-hosted support."""
import ast
import heapq
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
import re

from flask import current_app, has_app_context

from utils.app_version import APP_VERSION

DIAGNOSTIC_DIR = 'logs/diagnostics'
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILES = 8
MAX_EXPORT_RECORDS = 10_000
MAX_EXPORT_BYTES = MAX_FILE_BYTES * MAX_FILES
RETENTION_DAYS = 7
_SKIP_LOGGERS = ('podcast.llm_io',)
_handler = None
_SRC_ROOT = Path(__file__).resolve().parent
_MESSAGE_MAX = 200
_LOG_METHODS = frozenset(('warning', 'error', 'critical', 'exception'))
_EXTRA_KEY = 'diag'
_DISPOSITIONS = frozenset(('retry', 'permanent', 'auth', 'rate_limited'))
_METHODS = frozenset(('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'))
_ROUTE_MAX = 200
_RETRY_MAX = 100
_MS_MAX = 3_600_000
SLOW_REQUEST_MS = 1000
MAX_REQUEST_ROWS = 200
_DETAIL_LEVELS = frozenset(('WARNING', 'ERROR', 'CRITICAL'))
_EXCEPTION_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,99}$')
_LEVELS = frozenset(('INFO', 'WARNING', 'ERROR', 'CRITICAL', 'OTHER'))
_CATEGORIES = frozenset(('api', 'audio', 'llm', 'feed', 'application', 'external'))
_VERSION_RE = re.compile(r'^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$')
_SAFE_VERSION = APP_VERSION if _VERSION_RE.fullmatch(APP_VERSION) else 'unknown'
_SOURCE_ALLOWLIST = frozenset(
    path.relative_to(_SRC_ROOT).as_posix()
    for path in _SRC_ROOT.rglob('*.py')
    if not path.is_symlink() and path.is_file()
)


def _timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _category(name: str) -> str:
    if name.startswith('podcast.api'):
        return 'api'
    if name.startswith(('podcast.audio', 'podcast.transcribe')):
        return 'audio'
    if name.startswith(('podcast.claude', 'podcast.llm')):
        return 'llm'
    if name.startswith(('podcast.feed', 'podcast.refresh')):
        return 'feed'
    if name.startswith('podcast.'):
        return 'application'
    return 'external'


@lru_cache(maxsize=512)
def _source_path(pathname: str) -> str:
    try:
        relative = Path(pathname).resolve().relative_to(_SRC_ROOT)
    except (OSError, TypeError, ValueError):
        return 'external'
    if relative.as_posix() not in _SOURCE_ALLOWLIST:
        return 'external'
    return relative.as_posix()


def _skeleton(node: ast.JoinedStr) -> str:
    return ''.join(part.value if isinstance(part, ast.Constant) else '{}' for part in node.values)


def _message_node(node: ast.Call):
    """The message argument of a warning-or-higher log call, or None."""
    if not isinstance(node.func, ast.Attribute):
        return None
    if node.func.attr in _LOG_METHODS:
        index = 0
    elif node.func.attr == 'log':
        index = 1
    else:
        return None
    return node.args[index] if len(node.args) > index else None


@lru_cache(maxsize=None)
def _templates(source: str) -> dict[int, tuple[str, bool]]:
    """Map each log call line to (text, is_static): a literal message, or the skeleton of an f-string message."""
    if source not in _SOURCE_ALLOWLIST:
        return {}
    try:
        tree = ast.parse((_SRC_ROOT / source).read_bytes())
    except (OSError, SyntaxError, ValueError):
        return {}
    templates = {}
    for node in ast.walk(tree):
        message = _message_node(node) if isinstance(node, ast.Call) else None
        if isinstance(message, ast.Constant) and isinstance(message.value, str):
            template = (message.value, False)
        elif isinstance(message, ast.JoinedStr):
            template = (_skeleton(message), True)
        else:
            continue
        # Keyed by the call line and the message's line; record.lineno may be either.
        templates[node.lineno] = template
        templates[message.lineno] = template
    return templates


def _record_template(source: str, line: int, msg):
    """The exportable message: a skeleton by call site, a literal only when it equals record.msg."""
    text, is_static = _templates(source).get(line, (None, False))
    return text if is_static or text == msg else None


@lru_cache(maxsize=2)
def _route_rules(url_map) -> frozenset:
    return frozenset(rule.rule for rule in url_map.iter_rules())


def _is_route(value) -> bool:
    """A rule template registered in the running app; a concrete path never equals one."""
    if not (isinstance(value, str) and 0 < len(value) <= _ROUTE_MAX and has_app_context()):
        return False
    return value in _route_rules(current_app.url_map)


def _is_int(value, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


_FIELDS = {
    'errorClass': lambda v: isinstance(v, str) and bool(_EXCEPTION_RE.fullmatch(v)),
    'disposition': lambda v: isinstance(v, str) and v in _DISPOSITIONS,
    'retry': lambda v: _is_int(v, 0, _RETRY_MAX),
    'route': _is_route,
    'method': lambda v: isinstance(v, str) and v in _METHODS,
    'status': lambda v: _is_int(v, 100, 599),
    'ms': lambda v: _is_int(v, 0, _MS_MAX),
}


def _structured(raw) -> dict:
    """The allowlisted structured fields of a record's extra or a stored event that pass validation."""
    if not isinstance(raw, dict):
        return {}
    return {key: raw[key] for key, valid in _FIELDS.items() if key in raw and valid(raw[key])}


def _detail(level: str, source: str, message, exception) -> dict:
    detail = {}
    if (level in _DETAIL_LEVELS and source != 'external' and isinstance(message, str)
            and 0 < len(message) <= _MESSAGE_MAX and message.isprintable()):
        detail['message'] = message
    if isinstance(exception, str) and _EXCEPTION_RE.fullmatch(exception):
        detail['exception'] = exception
    return detail


def _source(pathname: str, line: int) -> tuple[str, int]:
    return _source_path(pathname), max(0, min(int(line), 1_000_000))


def _level(levelno: int) -> str:
    if levelno >= logging.CRITICAL:
        return 'CRITICAL'
    if levelno >= logging.ERROR:
        return 'ERROR'
    if levelno >= logging.WARNING:
        return 'WARNING'
    if levelno >= logging.INFO:
        return 'INFO'
    return 'OTHER'


def _diagnostic_directory(data_dir):
    base = Path(data_dir).resolve()
    directory = base / DIAGNOSTIC_DIR
    current = directory
    while current != base:
        if current.exists() and current.is_symlink():
            raise OSError('diagnostic path contains a symlink')
        current = current.parent
    return directory


def _canonical_event(raw):
    if not isinstance(raw, dict):
        return None
    raw_level = raw.get('level')
    raw_category = raw.get('category')
    raw_version = raw.get('version')
    level = raw_level if isinstance(raw_level, str) and raw_level in _LEVELS else 'OTHER'
    category = raw_category if isinstance(raw_category, str) and raw_category in _CATEGORIES else 'external'
    version = raw_version if isinstance(raw_version, str) and _VERSION_RE.fullmatch(raw_version) else 'unknown'
    source = raw.get('source')
    if source != 'external':
        try:
            relative = Path(source)
            if (relative.is_absolute() or '..' in relative.parts
                    or relative.as_posix() not in _SOURCE_ALLOWLIST):
                source = 'external'
            else:
                source = relative.as_posix()
        except (TypeError, ValueError):
            source = 'external'
    try:
        event_time = datetime.fromisoformat(str(raw['ts']).replace('Z', '+00:00'))
        if event_time.tzinfo is None:
            raise ValueError
        timestamp = event_time.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        try:
            line = max(0, min(int(raw.get('line', 0)), 1_000_000))
        except (ValueError, TypeError, OverflowError):
            line = 0
    except (ValueError, KeyError, TypeError, OverflowError):
        return None
    event = {
        'ts': timestamp, 'level': level, 'category': category,
        'source': source, 'line': line, 'version': version,
    }
    event.update(_detail(level, source, raw.get('message'), raw.get('exception')))
    event.update(_structured(raw))
    return event


class DiagnosticHandler(logging.Handler):
    """Write bounded metadata without formatted log messages."""

    def __init__(self, data_dir):
        super().__init__(level=logging.INFO)
        self.directory = _diagnostic_directory(data_dir)
        self.base_path = self.directory / f'diagnostic-{os.getpid()}'
        # Bytes in the current file; None re-checks the directory and re-reads the size.
        self._size = None
        self._last_prune = 0.0

    def emit(self, record):
        if record.name.startswith(_SKIP_LOGGERS):
            return
        try:
            source, line = _source(record.pathname, record.lineno)
            event = {
                'ts': _timestamp(record.created),
                'level': _level(record.levelno),
                'category': _category(record.name),
                'source': source,
                'line': line,
                'version': _SAFE_VERSION,
            }
            if record.levelno >= logging.WARNING:
                # A literal must equal record.msg; an f-string skeleton is static; a variable exports nothing.
                message = _record_template(source, line, record.msg)
                exc_type = record.exc_info[0] if isinstance(record.exc_info, tuple) else None
                exception = exc_type.__name__ if isinstance(exc_type, type) else None
                event.update(_detail(event['level'], source, message, exception))
            event.update(_structured(getattr(record, _EXTRA_KEY, None)))
            encoded = (json.dumps(event, separators=(',', ':')) + '\n').encode()
            # Handler.handle already holds self.lock around emit.
            path = self.base_path.with_suffix('.jsonl')
            if self._size is None:
                self._ensure_directory()
                self._size = path.stat().st_size if path.exists() else 0
            if self._size and self._size + len(encoded) > MAX_FILE_BYTES:
                self._rotate()
                # A failed rotate leaves the file in place; its size decides the next try.
                self._size = path.stat().st_size if path.exists() else 0
            try:
                self._append(path, encoded)
            except FileNotFoundError:
                # The directory was removed since it was last checked.
                self._ensure_directory()
                self._append(path, encoded)
                self._size = 0
            self._size += len(encoded)
            now = time.monotonic()
            if now - self._last_prune >= 60:
                # Pruning can remove this file, so the size is re-read next time.
                self._size = None
                self._prune()
                self._last_prune = now
        except Exception:
            self._size = None
            return

    def _ensure_directory(self):
        if self.directory.exists() and self.directory.is_symlink():
            raise OSError('diagnostic directory is a symlink')
        self.directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _append(path, encoded):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        if hasattr(os, 'O_NOFOLLOW'):
            flags |= os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, 'ab', closefd=True) as stream:
            stream.write(encoded)

    def _rotate(self):
        for index in range(MAX_FILES - 1, 0, -1):
            source = self.base_path.with_suffix(f'.{index}.jsonl')
            target = self.base_path.with_suffix(f'.{index + 1}.jsonl')
            try:
                if index == MAX_FILES - 1:
                    source.unlink(missing_ok=True)
                elif source.exists() and not source.is_symlink():
                    os.replace(source, target)
            except OSError:
                continue
        current = self.base_path.with_suffix('.jsonl')
        try:
            if current.exists() and not current.is_symlink():
                os.replace(current, self.base_path.with_suffix('.1.jsonl'))
        except OSError:
            return

    def _prune(self):
        cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
        paths = []
        for path in self.directory.glob('diagnostic-*.jsonl'):
            try:
                if path.is_symlink():
                    continue
                mtime = path.stat().st_mtime
                if datetime.fromtimestamp(mtime, timezone.utc) < cutoff:
                    path.unlink()
                else:
                    paths.append((mtime, path))
            except OSError:
                continue
        for _, path in sorted(paths, reverse=True)[MAX_FILES:]:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue


def install(data_dir):
    """Install one process-local diagnostic handler and return it."""
    global _handler
    if _handler is None:
        try:
            _handler = DiagnosticHandler(data_dir)
        except (OSError, ValueError):
            return None
        logging.getLogger().addHandler(_handler)
    return _handler


def _parse_time(value: str | None, default: datetime) -> datetime:
    if not value:
        return default
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('timestamp must include timezone')
    return parsed.astimezone(timezone.utc)


def _tally_request(totals: dict, event: dict) -> None:
    """Add one event's request fields to the per (route, method) counters."""
    if 'route' not in event or 'method' not in event:
        return
    row = totals.setdefault((event['route'], event['method']), {
        'route': event['route'], 'method': event['method'],
        'count': 0, 'clientErrors': 0, 'serverErrors': 0, 'maxMs': 0, 'slow': 0})
    row['count'] += 1
    status = event.get('status')
    if status is not None:
        if 400 <= status < 500:
            row['clientErrors'] += 1
        elif status >= 500:
            row['serverErrors'] += 1
    ms = event.get('ms')
    if ms is not None:
        row['maxMs'] = max(row['maxMs'], ms)
        if ms > SLOW_REQUEST_MS:
            row['slow'] += 1


def _is_ordinary_request(event: dict) -> bool:
    """A successful, fast API request: counted in the request summary, left out of the events."""
    return ('route' in event and 'method' in event and event['level'] == 'INFO' and event.get('status', 400) < 400
            and event.get('ms', SLOW_REQUEST_MS + 1) <= SLOW_REQUEST_MS)


def _empty_export() -> dict:
    return {'events': [], 'requests': [], 'truncated': False,
            'coverage': {'firstEvent': None, 'lastEvent': None, 'version': _SAFE_VERSION}}


def export(data_dir, start: datetime, end: datetime) -> dict:
    """Return bounded diagnostic metadata for a UTC time range."""
    records = []
    request_totals = {}
    matched = 0
    bytes_read = 0
    retention_cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    try:
        directory = _diagnostic_directory(data_dir)
    except OSError:
        return _empty_export()
    if not directory.is_dir():
        return _empty_export()
    paths = []
    try:
        for path in directory.glob('diagnostic-*.jsonl'):
            try:
                if not path.is_symlink():
                    paths.append((path.stat().st_mtime, path))
            except OSError:
                continue
    except OSError:
        return _empty_export()
    paths.sort(reverse=True)
    truncated = False
    exhausted = False
    for _, path in paths:
        try:
            with path.open(encoding='utf-8') as stream:
                while True:
                    line = stream.readline(1025)
                    if not line:
                        break
                    bytes_read += len(line)
                    oversized = len(line) > 1024
                    # An oversized line is skipped, not fatal: drain it and keep scanning.
                    while oversized and not line.endswith('\n') and bytes_read <= MAX_EXPORT_BYTES:
                        line = stream.readline(1025)
                        if not line:
                            break
                        bytes_read += len(line)
                    if bytes_read > MAX_EXPORT_BYTES:
                        truncated = exhausted = True
                        break
                    if oversized:
                        truncated = True
                        continue
                    try:
                        event = _canonical_event(json.loads(line))
                        if event is None:
                            continue
                        event_time = datetime.fromisoformat(event['ts'].replace('Z', '+00:00'))
                    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                        continue
                    if retention_cutoff <= event_time <= end and start <= event_time:
                        _tally_request(request_totals, event)
                        if _is_ordinary_request(event):
                            continue
                        matched += 1
                        # Newest MAX_EXPORT_RECORDS by (ts, read order), the order a stable sort keeps.
                        entry = (event['ts'], matched, event)
                        if len(records) < MAX_EXPORT_RECORDS:
                            heapq.heappush(records, entry)
                        else:
                            heapq.heappushpop(records, entry)
        except (OSError, UnicodeError):
            continue
        if exhausted:
            break
    events = [event for _ts, _order, event in sorted(records)]
    rows = sorted(request_totals.values(), key=lambda row: row['maxMs'], reverse=True)
    return {
        'events': events,
        'requests': rows[:MAX_REQUEST_ROWS],
        'truncated': truncated or matched > MAX_EXPORT_RECORDS,
        'coverage': {
            'firstEvent': events[0]['ts'] if events else None,
            'lastEvent': events[-1]['ts'] if events else None,
            'version': _SAFE_VERSION,
        },
    }
