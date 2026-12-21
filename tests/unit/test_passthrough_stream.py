"""Registry and entry behaviour for following a pass-through download live."""
import threading

import pytest

import passthrough_stream as ps

MP3_HEADERS = {'Content-Type': 'audio/mpeg', 'Content-Length': '10'}
DEADLINE = 5


@pytest.fixture(autouse=True)
def _clean_registry():
    yield
    assert ps._entries == {}, 'a test left an entry registered'


def _streaming_entry(tmp_path, body=b'ID3abcdefg'):
    path = tmp_path / 'dl.mp3'
    path.write_bytes(b'')
    entry = ps.StreamEntry()
    entry.begin(str(path), MP3_HEADERS)
    return entry, path


def _write(path, entry, data, total):
    with open(path, 'ab') as fh:
        fh.write(data)
    entry.advance(total)


@pytest.mark.parametrize('head,expected', [
    (b'ID3\x04', True),
    (b'\xff\xfb\x90', True),        # MPEG-1 Layer III
    (b'\xff\xf3\x90', True),        # MPEG-2 Layer III
    (b'\xff\xf1\x50', False),       # ADTS AAC
    (b'\x00\x00\x00\x20ftyp', False),
    (b'\xff\xe9\x90', False),       # reserved version
    (b'', False),
])
def test_looks_like_mp3(head, expected):
    assert ps.looks_like_mp3(head) is expected


@pytest.mark.parametrize('headers', [
    {'Content-Type': 'audio/mp4', 'Content-Length': '10'},
    {'Content-Type': 'audio/mpeg'},
    {'Content-Type': 'audio/mpeg', 'Content-Length': '0'},
    {'Content-Type': 'audio/mpeg', 'Content-Length': '10', 'Content-Encoding': 'gzip'},
])
def test_begin_marks_ineligible(tmp_path, headers):
    entry = ps.StreamEntry()
    entry.begin(str(tmp_path / 'x.mp3'), headers)
    assert entry.state == ps.INELIGIBLE


@pytest.mark.parametrize('content_type', ['audio/mpeg', 'audio/mp3', 'Audio/MPEG; charset=x'])
def test_begin_accepts_mp3_types_and_stays_pending(tmp_path, content_type):
    entry = ps.StreamEntry()
    entry.begin(str(tmp_path / 'x.mp3'), {'Content-Type': content_type, 'Content-Length': '10'})
    assert entry.state == ps.PENDING and entry.length == 10


def test_first_bytes_decide_streaming_or_ineligible(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID', 2)
    assert entry.state == ps.PENDING
    _write(path, entry, b'3abc', 6)
    assert entry.state == ps.STREAMING and entry.written == 6
    entry.close()

    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'\xff\xf1\x50abc', 6)
    assert entry.state == ps.INELIGIBLE and entry._fd is None


def test_begin_after_bytes_were_exposed_fails(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3abc', 6)
    entry.begin(str(path), MP3_HEADERS)
    assert entry.state == ps.FAILED
    entry.close()


def test_begin_keeps_an_earlier_ineligible_verdict(tmp_path):
    entry = ps.StreamEntry()
    entry.ineligible()
    entry.begin(str(tmp_path / 'x.mp3'), MP3_HEADERS)
    assert entry.state == ps.INELIGIBLE


def test_wait_decided_wakes_on_state_change(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    seen = []
    thread = threading.Thread(target=lambda: seen.append(entry.wait_decided(DEADLINE)))
    thread.start()
    _write(path, entry, b'ID3abc', 6)
    thread.join(DEADLINE)
    assert seen == [ps.STREAMING]
    entry.close()


def test_wait_decided_times_out_pending():
    assert ps.StreamEntry().wait_decided(0.05) == ps.PENDING


def test_claim_gives_a_handle_that_survives_rename_and_removal(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3abcdefg', 10)
    entry.finish()
    reader = entry.claim(True)
    path.rename(tmp_path / 'moved.mp3')
    entry.close()
    assert reader.read() == b'ID3abcdefg'
    reader.close()
    assert entry.claim(True) is None and entry.fetched_live is True


def test_claim_refuses_before_streaming_and_twice(tmp_path):
    assert ps.StreamEntry().claim(False) is None
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3abc', 6)
    first = entry.claim(False)
    assert first is not None and entry.claim(False) is None
    first.close()
    entry.close()


def test_follower_yields_bytes_as_they_arrive(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3ab', 5)
    follower = entry.follow(entry.claim(False))
    assert next(follower) == b'ID3ab'
    out = []
    thread = threading.Thread(target=lambda: out.extend(follower))
    thread.start()
    _write(path, entry, b'cdefg', 10)
    entry.finish()
    thread.join(DEADLINE)
    assert b''.join(out) == b'cdefg'
    follower.close()
    entry.close()


def test_follower_stops_short_when_the_download_fails(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3ab', 5)
    follower = entry.follow(entry.claim(False))
    assert next(follower) == b'ID3ab'
    entry.fail()
    with pytest.raises(ps.StreamAborted):
        next(follower)
    follower.close()
    entry.close()


def test_follower_ends_short_when_upstream_finishes_early(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3ab', 5)
    entry.finish()
    follower = entry.follow(entry.claim(False))
    assert next(follower) == b'ID3ab'
    with pytest.raises(ps.StreamAborted):
        next(follower)
    follower.close()
    entry.close()


def test_follower_ends_when_no_bytes_arrive_for_the_stall_window(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, 'STALL_SECONDS', 0.1)
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3ab', 5)
    follower = entry.follow(entry.claim(False))
    assert next(follower) == b'ID3ab'
    with pytest.raises(ps.StreamAborted, match='stalled'):
        next(follower)
    follower.close()
    entry.close()


def test_follower_never_reads_past_content_length(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3abcdefgEXTRA', 15)
    entry.finish()
    follower = entry.follow(entry.claim(False))
    assert b''.join(follower) == b'ID3abcdefg'
    follower.close()
    entry.close()


def test_follower_close_releases_the_handle(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3abc', 6)
    reader = entry.claim(False)
    entry.follow(reader).close()
    assert reader.closed
    entry.close()
    assert entry._fd is None


def test_close_fails_an_unfinished_entry_and_is_idempotent(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3abc', 6)
    entry.close()
    entry.close()
    assert entry.state == ps.FAILED


def test_expect_register_remove_lifecycle():
    entry = ps.expect('s', 'e')
    assert ps.expect('s', 'e') is None
    assert ps.register('s', 'e') is entry and entry.adopted
    ps.abandon('s', 'e', entry)           # adopted entries are the job's to remove
    assert ps._entries
    entry.claim(True)                      # no handle yet: a no-op
    assert ps.remove('s', 'e', entry) is False
    assert ps.register('s', 'e') is not entry
    ps.remove('s', 'e', ps._entries[('s', 'e')])


def test_abandon_drops_an_entry_no_job_adopted():
    entry = ps.expect('s', 'e2')
    ps.abandon('s', 'e2', entry)
    assert ps._entries == {}


def test_remove_ignores_a_replaced_entry():
    old = ps.expect('s', 'e3')
    ps.remove('s', 'e3', old)
    new = ps.register('s', 'e3')
    ps.remove('s', 'e3', old)
    assert ps._entries[('s', 'e3')] is new
    ps.remove('s', 'e3', new)


def test_registry_is_safe_under_concurrent_use():
    errors = []

    def worker(n):
        try:
            for i in range(200):
                entry = ps.register('s', f'c{n}-{i % 5}')
                ps.remove('s', f'c{n}-{i % 5}', entry)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(DEADLINE * 4)
    assert not errors and ps._entries == {}


def test_abandon_cannot_remove_an_entry_the_job_adopts_at_the_same_moment():
    gate_read, job_done = threading.Event(), threading.Event()

    class Spy(ps.StreamEntry):
        _adopted = False

        @property
        def adopted(self):
            value = self._adopted
            gate_read.set()
            job_done.wait(0.3)  # upper bound: with the fix the job is blocked on the registry lock
            return value

        @adopted.setter
        def adopted(self, value):
            self._adopted = value

    entry = Spy()
    ps._entries[('s', 'race')] = entry
    adopted = []

    def job():
        gate_read.wait(DEADLINE)
        adopted.append(ps.register('s', 'race'))
        job_done.set()

    thread = threading.Thread(target=job)
    thread.start()
    ps.abandon('s', 'race', entry)
    thread.join(DEADLINE)
    held = adopted[0]
    assert ps._entries[('s', 'race')] is held and held.state == ps.PENDING
    ps.remove('s', 'race', held)


def test_follower_close_wakes_a_blocked_reader_and_is_idempotent(tmp_path):
    entry, path = _streaming_entry(tmp_path)
    _write(path, entry, b'ID3ab', 5)
    reader = entry.claim(False)
    follower = entry.follow(reader)
    assert next(follower) == b'ID3ab'
    outcome = []

    def block():
        try:
            outcome.append(next(follower))
        except StopIteration:
            outcome.append('stopped')

    thread = threading.Thread(target=block)
    thread.start()
    follower.close()
    follower.close()
    thread.join(DEADLINE)
    assert outcome == ['stopped'] and reader.closed
    entry.close()
