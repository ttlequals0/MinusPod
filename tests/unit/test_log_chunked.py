"""log_chunked keeps every emitted line under Docker's 16 KiB split limit."""
import json
import logging

import pytest

from utils.log_format import JSONFormatter, SingleLineFormatter, log_chunked

LIMIT = 16384
TEXT_FMT = '[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s'
BODY = (
    ('line "quoted" back\\slash café 日本 \U0001f600\n' * 600)
    + ('x' * 30000 + '\n')
    + ('\U0001f600é"\\\n' * 500)
)


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def captured():
    log = logging.getLogger('podcast.test_chunked')
    log.setLevel(logging.DEBUG)
    handler = _Capture()
    log.addHandler(handler)
    yield log, handler
    log.removeHandler(handler)


def _body_of(record, header):
    msg = record.getMessage()
    assert msg.startswith(header)
    return msg.split(':\n', 1)[1]


@pytest.mark.parametrize('fmt', ['text', 'json'])
def test_long_body_splits_into_safe_lines_that_rejoin(captured, fmt):
    log, handler = captured
    assert len(BODY) > 40000
    log_chunked(log, logging.DEBUG, '[slug:1] System prompt', BODY)
    assert len(handler.records) > 1
    formatter = (SingleLineFormatter(TEXT_FMT) if fmt == 'text'
                 else JSONFormatter())
    for record in handler.records:
        line = formatter.format(record)
        assert len(line.encode('utf-8')) < LIMIT
        if fmt == 'text':
            assert '[DEBUG]' in line and '[podcast.test_chunked]' in line
            assert '\n' not in line
        else:
            data = json.loads(line)
            assert data['level'] == 'DEBUG'
            assert data['logger'] == 'podcast.test_chunked'
    rejoined = ''.join(_body_of(r, '[slug:1] System prompt') for r in handler.records)
    assert rejoined == BODY
    assert handler.records[0].getMessage().startswith('[slug:1] System prompt (part 1/')


def test_worst_case_expanding_chars_stay_under_limit(captured):
    log, handler = captured
    body = '\U0001f600' * 40000
    log_chunked(log, logging.DEBUG, 'h', body)
    for record in handler.records:
        assert len(JSONFormatter().format(record).encode('utf-8')) < LIMIT
    assert ''.join(_body_of(r, 'h') for r in handler.records) == body


def test_short_body_is_one_unchanged_record(captured):
    log, handler = captured
    log_chunked(log, logging.DEBUG, 'hdr (5 chars)', 'a\nb\nc')
    assert [r.getMessage() for r in handler.records] == ['hdr (5 chars):\na\nb\nc']


def test_nothing_is_built_when_level_disabled(captured, monkeypatch):
    log, handler = captured
    log.setLevel(logging.INFO)
    monkeypatch.setattr('utils.log_format._chunk_body',
                        lambda body: pytest.fail('chunked while disabled'))
    log_chunked(log, logging.DEBUG, 'h', 'x' * 100000)
    assert handler.records == []


def test_assembled_system_prompt_uses_llm_io_logger(caplog):
    from ad_detector.prompts import log_assembled_system_prompt
    with caplog.at_level(logging.DEBUG, logger='podcast.llm_io'):
        log_assembled_system_prompt('slug', 7, 'prompt text')
    assert [r.name for r in caplog.records] == ['podcast.llm_io']
    assert 'System prompt (11 chars)' in caplog.records[0].getMessage()
