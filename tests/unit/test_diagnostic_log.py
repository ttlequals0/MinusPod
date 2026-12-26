import importlib.util
import json
import logging
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone

import diagnostic_log
import pytest
from diagnostic_log import DiagnosticHandler, export


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 1, 3, tzinfo=tz)


@pytest.fixture(autouse=True)
def freeze_diagnostic_clock(monkeypatch):
    monkeypatch.setattr(diagnostic_log, 'datetime', FrozenDateTime)


def test_handler_stores_metadata_without_message(tmp_path):
    handler = DiagnosticHandler(tmp_path)
    record = logging.LogRecord(
        'podcast.api', logging.ERROR, __file__, 12, 'secret %s', ('value',), None)

    handler.emit(record)

    line = (tmp_path / 'logs' / 'diagnostics' / f'diagnostic-{record.process}.jsonl').read_text()
    event = json.loads(line)
    assert event['level'] == 'ERROR'
    assert event['category'] == 'api'
    assert 'message' not in event
    assert 'secret' not in line


def test_handler_skips_llm_io(tmp_path):
    handler = DiagnosticHandler(tmp_path)
    record = logging.LogRecord('podcast.llm_io', logging.INFO, __file__, 12, 'prompt', (), None)

    handler.emit(record)

    assert not (tmp_path / 'logs' / 'diagnostics').exists()


def test_export_filters_time_and_skips_symlinks(tmp_path):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)
    handler = DiagnosticHandler(tmp_path)
    record = logging.LogRecord('podcast.feed', logging.INFO, __file__, 12, 'ignored', (), None)
    record.created = datetime(2026, 1, 2, 12, tzinfo=timezone.utc).timestamp()
    handler.emit(record)
    (directory / 'diagnostic-out-of-range.jsonl').write_text(json.dumps({
        'ts': '2026-01-02T10:00:00Z', 'level': 'INFO', 'category': 'feed',
        'source': 'diagnostic_log.py', 'line': 1,
    }) + '\n')
    try:
        (directory / 'diagnostic-symlink.jsonl').symlink_to(
            directory / f'diagnostic-{record.process}.jsonl')
    except OSError:
        pytest.skip('symlinks unavailable')
    start = datetime(2026, 1, 2, 11, tzinfo=timezone.utc)
    end = datetime(2026, 1, 2, 13, tzinfo=timezone.utc)

    result = export(tmp_path, start, end)

    assert len(result['events']) == 1
    assert result['events'][0]['category'] == 'feed'
    assert result['truncated'] is False


def test_export_canonicalizes_untrusted_fields(tmp_path):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)
    (directory / 'diagnostic-1.jsonl').write_text(json.dumps({
        'ts': '2026-01-02T12:00:00Z', 'level': 'secret',
        'category': 'secret', 'source': '/private/path', 'line': 'bad',
        'message': 'must not export',
    }) + '\n')

    with (directory / 'diagnostic-2.jsonl').open('w') as stream:
        stream.write('null\n[]\n')

    result = export(
        tmp_path,
        datetime(2026, 1, 2, 11, tzinfo=timezone.utc),
        datetime(2026, 1, 2, 13, tzinfo=timezone.utc),
    )

    assert result['events'] == [{
        'ts': '2026-01-02T12:00:00.000Z', 'level': 'OTHER',
        'category': 'external', 'source': 'external', 'line': 0, 'version': 'unknown',
    }]
    assert result['coverage']['firstEvent'] == '2026-01-02T12:00:00.000Z'
    assert result['coverage']['lastEvent'] == '2026-01-02T12:00:00.000Z'
    assert result['coverage']['version']


def test_export_keeps_newest_events_when_record_cap_is_reached(tmp_path):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)
    path = directory / 'diagnostic-1.jsonl'
    with path.open('w') as stream:
        for index in range(10_005):
            stream.write(json.dumps({
                'ts': (datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
                       + timedelta(seconds=index)).isoformat().replace('+00:00', 'Z'),
                'level': 'INFO', 'category': 'api',
                'source': 'diagnostic_log.py', 'line': 1,
            }) + '\n')

    result = export(
        tmp_path,
        datetime(2026, 1, 2, 12, tzinfo=timezone.utc),
        datetime(2026, 1, 2, 15, tzinfo=timezone.utc),
    )

    assert result['truncated'] is True
    assert len(result['events']) == 10_000
    assert result['events'][0]['ts'] == '2026-01-02T12:00:05.000Z'
    assert result['coverage']['firstEvent'] == result['events'][0]['ts']
    assert result['coverage']['lastEvent'] == result['events'][-1]['ts']


def test_handler_recovers_after_prune_race(tmp_path, monkeypatch):
    handler = DiagnosticHandler(tmp_path)
    record = logging.LogRecord('podcast.api', logging.INFO, __file__, 12, 'ignored', (), None)
    handler._last_prune = -100

    calls = 0
    def race():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise FileNotFoundError('rotated by another worker')

    monkeypatch.setattr(handler, '_prune', race)
    handler.emit(record)
    monkeypatch.undo()
    handler.emit(record)

    assert calls == 1
    path = tmp_path / 'logs' / 'diagnostics' / f'diagnostic-{record.process}.jsonl'
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(events) == 2


def test_export_excludes_events_older_than_retention_window(tmp_path):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)
    path = directory / 'diagnostic-retention.jsonl'
    path.write_text('\n'.join(json.dumps({
        'ts': timestamp, 'level': 'INFO', 'category': 'api',
        'source': 'diagnostic_log.py', 'line': 1,
    }) for timestamp in ('2026-01-02T12:00:00Z', '2025-12-20T12:00:00Z')) + '\n')

    result = export(
        tmp_path,
        datetime(2025, 12, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 3, tzinfo=timezone.utc),
    )

    assert [event['ts'] for event in result['events']] == ['2026-01-02T12:00:00.000Z']


def test_rotation_keeps_newest_records_and_continues_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostic_log, 'MAX_FILE_BYTES', 180)
    monkeypatch.setattr(diagnostic_log, 'MAX_FILES', 2)
    handler = DiagnosticHandler(tmp_path)
    for index in range(4):
        record = logging.LogRecord('podcast.api', logging.INFO, __file__, 12, 'ignored', (), None)
        record.created = (datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
                          + timedelta(seconds=index)).timestamp()
        handler.emit(record)

    paths = sorted((tmp_path / 'logs' / 'diagnostics').glob('*.jsonl'))
    events = [json.loads(line) for path in paths for line in path.read_text().splitlines()]
    assert len(events) == 2
    assert max(event['ts'] for event in events) == '2026-01-02T12:00:03.000Z'


def test_install_skips_unavailable_diagnostic_directory(tmp_path, monkeypatch):
    previous = diagnostic_log._handler
    diagnostic_log._handler = None
    def unavailable(_):
        raise OSError('diagnostic path unavailable')

    monkeypatch.setattr(
        diagnostic_log,
        '_diagnostic_directory',
        unavailable,
    )
    try:
        assert diagnostic_log.install(tmp_path) is None
        assert diagnostic_log._handler is None
    finally:
        diagnostic_log._handler = previous


def test_export_skips_invalid_utf8_file(tmp_path):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)
    (directory / 'diagnostic-invalid.jsonl').write_bytes(b'\xff\xfe\n')

    result = export(
        tmp_path,
        datetime(2026, 1, 2, tzinfo=timezone.utc),
        datetime(2026, 1, 3, tzinfo=timezone.utc),
    )

    assert result['events'] == []
    assert result['coverage']['firstEvent'] is None


def test_export_skips_an_oversized_line_and_keeps_scanning(tmp_path):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)

    def event(hour):
        return json.dumps({'ts': f'2026-01-02T{hour:02d}:00:00Z', 'level': 'INFO',
                           'category': 'api', 'source': 'diagnostic_log.py', 'line': 1})

    newer = directory / 'diagnostic-2.jsonl'
    newer.write_text(event(12) + '\n' + 'x' * 3000 + '\n' + event(13) + '\n')
    older = directory / 'diagnostic-1.jsonl'
    older.write_text(event(11) + '\n')
    stamp = datetime(2026, 1, 2, 14).timestamp()
    os.utime(older, (stamp - 60, stamp - 60))
    os.utime(newer, (stamp, stamp))

    result = export(tmp_path, datetime(2026, 1, 2, 10, tzinfo=timezone.utc),
                    datetime(2026, 1, 2, 15, tzinfo=timezone.utc))

    assert [e['ts'][11:13] for e in result['events']] == ['11', '12', '13']
    assert result['truncated'] is True


def test_handler_checks_the_directory_once_and_survives_its_removal(tmp_path, monkeypatch):
    handler = DiagnosticHandler(tmp_path)
    checks = []
    real = handler._ensure_directory
    monkeypatch.setattr(handler, '_ensure_directory', lambda: checks.append(1) or real())
    record = logging.LogRecord('podcast.api', logging.INFO, __file__, 12, 'ignored', (), None)
    for _ in range(5):
        handler.emit(record)
    # Once on first write and once after the first prune, not once per record.
    assert len(checks) == 2

    shutil.rmtree(tmp_path / 'logs' / 'diagnostics')
    handler.emit(record)
    path = tmp_path / 'logs' / 'diagnostics' / f'diagnostic-{record.process}.jsonl'
    assert len(path.read_text().splitlines()) == 1


def test_byte_counter_rotates_at_the_same_record_as_a_stat(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostic_log, 'MAX_FILE_BYTES', 400)
    handler = DiagnosticHandler(tmp_path)
    record = logging.LogRecord('podcast.api', logging.INFO, __file__, 12, 'ignored', (), None)
    directory = tmp_path / 'logs' / 'diagnostics'
    sizes = []
    for _ in range(12):
        handler.emit(record)
        sizes.append((directory / f'diagnostic-{record.process}.jsonl').stat().st_size)
    line = sizes[0]
    per_file = 400 // line
    assert sizes == [line * (i % per_file + 1) for i in range(12)]


def test_export_keeps_only_the_newest_records_while_scanning(tmp_path, monkeypatch):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)
    base = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
    total = diagnostic_log.MAX_EXPORT_RECORDS + 50
    # Two files with interleaved times, so read order is not time order.
    for name, parity in (('a', 0), ('b', 1)):
        (directory / f'diagnostic-{name}.jsonl').write_text(''.join(
            json.dumps({'ts': (base + timedelta(milliseconds=i)).isoformat().replace('+00:00', 'Z'),
                        'level': 'INFO', 'category': 'api',
                        'source': 'diagnostic_log.py', 'line': 1}) + '\n'
            for i in range(total) if i % 2 == parity))
    held = []
    real_push = diagnostic_log.heapq.heappush
    monkeypatch.setattr(diagnostic_log.heapq, 'heappush',
                        lambda heap, item: real_push(heap, item) or held.append(len(heap)))

    result = export(tmp_path, base - timedelta(hours=1), base + timedelta(hours=1))

    events = result['events']
    assert len(events) == diagnostic_log.MAX_EXPORT_RECORDS
    assert result['truncated'] is True
    assert events[0]['ts'] == (base + timedelta(milliseconds=50)).isoformat(
        timespec='milliseconds').replace('+00:00', 'Z')
    assert [e['ts'] for e in events] == sorted(e['ts'] for e in events)
    assert max(held) == diagnostic_log.MAX_EXPORT_RECORDS


DIAG_MODULE = """import logging

logger = logging.getLogger('podcast.feed.diag_test')


def percent(url):
    logger.warning("refresh failed for %s", url)


def fstring(url):
    logger.warning(f"refresh failed for {url}")


def info(url):
    logger.info("refresh started %s", url)


def fstring_error(url):
    logger.error(f"[{url}:{url}] Ad detection failed: {url!r:>5}")


def fstring_implicit(url):
    logger.error(
        f"refresh failed for {url}"
        " after retries"
        f" ({url:>3}s)"
    )


def levelled(url):
    logger.log(
        logging.ERROR,
        f"[{url}] Failed: {url}",
    )


def levelled_literal(url):
    logger.log(logging.WARNING, "literal levelled %s", url)


def variable(message):
    logger.error(message)


def multiline():
    try:
        raise ValueError('secret token')
    except ValueError:
        logger.error(
            "download raised",
            exc_info=True,
        )
"""


@pytest.fixture
def diag_module(tmp_path, monkeypatch):
    src = tmp_path / 'src'
    src.mkdir()
    (src / 'diag_mod.py').write_text(DIAG_MODULE)
    monkeypatch.setattr(diagnostic_log, '_SRC_ROOT', src)
    monkeypatch.setattr(diagnostic_log, '_SOURCE_ALLOWLIST', frozenset({'diag_mod.py'}))
    diagnostic_log._source_path.cache_clear()
    diagnostic_log._templates.cache_clear()
    spec = importlib.util.spec_from_file_location('diag_mod', src / 'diag_mod.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    handler = DiagnosticHandler(tmp_path)
    module.logger.addHandler(handler)
    module.logger.propagate = False
    module.logger.setLevel(logging.INFO)
    yield module, tmp_path / 'logs' / 'diagnostics'
    module.logger.removeHandler(handler)
    diagnostic_log._source_path.cache_clear()
    diagnostic_log._templates.cache_clear()


def _events(directory):
    raw = ''.join(path.read_text() for path in sorted(directory.glob('diagnostic-*.jsonl')))
    return [json.loads(line) for line in raw.splitlines()], raw


def test_handler_records_exception_class_from_multiline_call(diag_module):
    module, directory = diag_module

    module.multiline()

    events, raw = _events(directory)
    assert events[0]['message'] == 'download raised'
    assert events[0]['exception'] == 'ValueError'
    assert 'secret token' not in raw


def test_export_keeps_detail_fields_only_when_well_formed(tmp_path):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)

    def event(level='WARNING', **extra):
        return json.dumps({'ts': '2026-01-02T12:00:00Z', 'level': level, 'category': 'feed',
                           'source': 'diag_mod.py', 'line': 1, **extra})

    (directory / 'diagnostic-1.jsonl').write_text('\n'.join([
        event(message='refresh failed for %s', exception='TimeoutError'),
        event(message='x' * 201),
        event(message='bad\x00text'),
        event(exception='Bad Name!'),
        event(level='INFO', message='refresh started %s'),
    ]) + '\n')

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(diagnostic_log, '_SOURCE_ALLOWLIST', frozenset({'diag_mod.py'}))
        result = export(tmp_path, datetime(2026, 1, 2, 11, tzinfo=timezone.utc),
                        datetime(2026, 1, 2, 13, tzinfo=timezone.utc))

    pairs = sorted(((e.get('message') or ''), (e.get('exception') or '')) for e in result['events'])
    assert pairs == [('', ''), ('', ''), ('', ''), ('', ''), ('refresh failed for %s', 'TimeoutError')]


def test_handler_stores_no_url_query_from_message_or_traceback(tmp_path):
    url = "https://cdn.example.com/a.mp3?key=secret123"
    try:
        raise RuntimeError(f"403 Client Error: Forbidden for url: {url}")
    except RuntimeError:
        exc_info = sys.exc_info()
    handler = DiagnosticHandler(tmp_path)
    record = logging.LogRecord(
        'podcast.api', logging.ERROR, __file__, 12, f'fetch failed {url}', (), exc_info)

    handler.emit(record)

    line = (tmp_path / 'logs' / 'diagnostics' / f'diagnostic-{record.process}.jsonl').read_text()
    assert 'secret123' not in line


@pytest.mark.parametrize('call, expect_message', [
    ('percent', 'refresh failed for %s'),
    ('fstring', 'refresh failed for {}'),
    ('info', None),
    ('fstring_error', '[{}:{}] Ad detection failed: {}'),
    ('fstring_implicit', 'refresh failed for {} after retries ({}s)'),
    ('levelled', '[{}] Failed: {}'),
    ('levelled_literal', 'literal levelled %s'),
])
def test_handler_records_literal_templates_and_fstring_skeletons(diag_module, call, expect_message):
    module, directory = diag_module

    getattr(module, call)('https://x.example/feed?key=secret123')

    events, raw = _events(directory)
    assert len(events) == 1
    assert events[0].get('message') == expect_message
    assert 'secret123' not in raw and 'x.example' not in raw


def test_handler_exports_nothing_for_a_variable_message(diag_module):
    module, directory = diag_module

    module.variable('private text https://x.example')

    events, raw = _events(directory)
    assert 'message' not in events[0]
    assert 'x.example' not in raw


def test_literal_template_still_requires_equality(tmp_path):
    handler = DiagnosticHandler(tmp_path)
    source, line = 'diag_mod.py', 7
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(diagnostic_log, '_SOURCE_ALLOWLIST', frozenset({source}))
        mp.setattr(diagnostic_log, '_source_path', lambda path: source)
        mp.setattr(diagnostic_log, '_templates', lambda src: {line: ('literal %s', False)})
        for msg in ('literal %s', 'other text'):
            handler.emit(logging.LogRecord('podcast.feed', logging.ERROR, 'x.py', line, msg, (), None))

    events = [json.loads(row) for row in
              next((tmp_path / 'logs' / 'diagnostics').glob('*.jsonl')).read_text().splitlines()]
    assert [e.get('message') for e in events] == ['literal %s', None]


@pytest.fixture
def route_app():
    from flask import Flask
    app = Flask('diag_test')
    app.add_url_rule('/api/v1/feeds/<slug>/episodes', 'episodes', lambda slug: '')
    app.add_url_rule('/api/v1/health', 'health', lambda: '')
    with app.app_context():
        yield app


def _emit(tmp_path, diag, level=logging.INFO):
    handler = DiagnosticHandler(tmp_path)
    record = logging.LogRecord('podcast.api', level, __file__, 1, 'msg', (), None)
    record.created = datetime(2026, 1, 3, tzinfo=timezone.utc).timestamp()
    if diag is not None:
        record.diag = diag
    handler.emit(record)
    path = next((tmp_path / 'logs' / 'diagnostics').glob('*.jsonl'))
    return json.loads(path.read_text().splitlines()[-1])


GOOD_FIELDS = {
    'errorClass': 'ValueError', 'disposition': 'rate_limited', 'retry': 3,
    'route': '/api/v1/feeds/<slug>/episodes', 'method': 'GET', 'status': 503, 'ms': 1500,
}
BAD_FIELDS = {
    'errorClass': ['ValueError', 'bad name!', 'x' * 101, 5],
    'disposition': ['unknown', 3],
    'retry': [-1, 101, 'x', True, 1.5],
    'route': ['/api/v1/feeds/example-podcast/episodes', 'https://example.com/api/v1/health',
              '/api/v1/health?token=abc', '/api/v1/not registered', 7, '/' + 'a' * 300],
    'method': ['TRACE', 'get', 5],
    'status': [99, 600, '200', True],
    'ms': [-1, 3_600_001, '5', 1.5, True],
}


def test_structured_fields_round_trip(tmp_path, route_app):
    event = _emit(tmp_path, GOOD_FIELDS)
    assert {key: event[key] for key in GOOD_FIELDS} == GOOD_FIELDS

    result = export(tmp_path, datetime(2026, 1, 2, tzinfo=timezone.utc), datetime(2026, 1, 4, tzinfo=timezone.utc))
    assert {key: result['events'][0][key] for key in GOOD_FIELDS} == GOOD_FIELDS


@pytest.mark.parametrize('field', sorted(BAD_FIELDS))
def test_invalid_structured_values_are_dropped_on_write_and_read(tmp_path, route_app, field):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True)
    bad = [value for value in BAD_FIELDS[field] if value != GOOD_FIELDS.get(field)]
    lines = []
    for value in bad:
        assert field not in _emit(tmp_path / 'w', {field: value})
        lines.append(json.dumps({'ts': '2026-01-03T00:00:00Z', 'level': 'INFO', 'category': 'api',
                                 'source': 'diagnostic_log.py', 'line': 1, field: value}))
    (directory / 'diagnostic-9.jsonl').write_text('\n'.join(lines) + '\n')

    result = export(tmp_path, datetime(2026, 1, 2, tzinfo=timezone.utc), datetime(2026, 1, 4, tzinfo=timezone.utc))

    assert len(result['events']) == len(bad)
    assert all(field not in event for event in result['events'])


def test_unknown_extra_keys_and_non_dict_extra_are_ignored(tmp_path, route_app):
    assert 'url' not in _emit(tmp_path / 'a', {'url': 'https://example.com', 'status': 200})
    assert 'status' not in _emit(tmp_path / 'b', 'status=200')


def test_route_is_dropped_outside_an_app_context(tmp_path):
    assert 'route' not in _emit(tmp_path, {'route': '/api/v1/health'})


def test_export_summarises_requests_per_route_and_method(tmp_path, route_app):
    handler = DiagnosticHandler(tmp_path)
    rows = [('/api/v1/health', 'GET', 200, 20), ('/api/v1/health', 'GET', 500, 2500),
            ('/api/v1/feeds/<slug>/episodes', 'GET', 404, 1001),
            ('/api/v1/feeds/<slug>/episodes', 'GET', 200, 1000)]
    for route, method, status, ms in rows:
        record = logging.LogRecord('podcast.api', logging.INFO, __file__, 1, 'msg', (), None)
        record.created = datetime(2026, 1, 3, tzinfo=timezone.utc).timestamp()
        record.diag = {'route': route, 'method': method, 'status': status, 'ms': ms}
        handler.emit(record)

    result = export(tmp_path, datetime(2026, 1, 2, tzinfo=timezone.utc), datetime(2026, 1, 4, tzinfo=timezone.utc))

    assert result['requests'] == [
        {'route': '/api/v1/health', 'method': 'GET', 'count': 2, 'clientErrors': 0,
         'serverErrors': 1, 'maxMs': 2500, 'slow': 1},
        {'route': '/api/v1/feeds/<slug>/episodes', 'method': 'GET', 'count': 2, 'clientErrors': 1,
         'serverErrors': 0, 'maxMs': 1001, 'slow': 1},
    ]


def _write_events(tmp_path, events):
    directory = tmp_path / 'logs' / 'diagnostics'
    directory.mkdir(parents=True, exist_ok=True)
    base = {'category': 'api', 'source': 'diagnostic_log.py', 'line': 1}
    lines = [json.dumps({**base, 'ts': f'2026-01-03T00:00:{i % 60:02d}.{i // 60:03d}Z', **event})
             for i, event in enumerate(events)]
    (directory / 'diagnostic-1.jsonl').write_text('\n'.join(lines) + '\n')
    return export(tmp_path, datetime(2026, 1, 2, tzinfo=timezone.utc), datetime(2026, 1, 4, tzinfo=timezone.utc))


def _request(status=200, ms=10, level='INFO', route='/api/v1/health'):
    return {'level': level, 'route': route, 'method': 'GET', 'status': status, 'ms': ms}


def test_ordinary_requests_are_tallied_but_not_listed(tmp_path, route_app):
    result = _write_events(tmp_path, [_request()])

    assert result['events'] == []
    assert result['requests'][0]['count'] == 1


def test_failed_and_slow_requests_stay_in_events(tmp_path, route_app):
    result = _write_events(tmp_path, [
        _request(status=404), _request(status=503), _request(ms=diagnostic_log.SLOW_REQUEST_MS + 1),
        _request(ms=diagnostic_log.SLOW_REQUEST_MS)])

    assert sorted((e['status'], e['ms']) for e in result['events']) == [
        (200, 1001), (404, 10), (503, 10)]
    assert result['requests'][0]['count'] == 4


def test_ordinary_requests_do_not_crowd_out_errors(tmp_path, route_app):
    events = [_request() for _ in range(diagnostic_log.MAX_EXPORT_RECORDS + 1)]
    events.append({'level': 'ERROR', 'category': 'feed'})

    result = _write_events(tmp_path, events)

    assert [e['level'] for e in result['events']] == ['ERROR']
    assert result['truncated'] is False
    assert result['requests'][0]['count'] == diagnostic_log.MAX_EXPORT_RECORDS + 1


def test_request_rows_are_capped(tmp_path):
    from flask import Flask
    app = Flask('diag_cap')
    count = diagnostic_log.MAX_REQUEST_ROWS + 5
    for index in range(count):
        app.add_url_rule(f'/r{index}', f'r{index}', lambda: '')
    with app.app_context():
        result = _write_events(tmp_path, [_request(route=f'/r{i}', ms=i) for i in range(count)])

    assert len(result['requests']) == diagnostic_log.MAX_REQUEST_ROWS
    assert result['requests'][0]['maxMs'] == count - 1


def test_head_requests_are_tallied_and_not_listed(tmp_path, route_app):
    result = _write_events(tmp_path, [{**_request(), 'method': 'HEAD'}, {**_request(), 'method': 'OPTIONS'}])

    assert result['events'] == []
    assert sorted(row['method'] for row in result['requests']) == ['HEAD', 'OPTIONS']
