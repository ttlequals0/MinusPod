"""Scriptable stand-in for the model backends, driven by request fields."""
import json
import logging
import os
import sqlite3
import sys
import time

from transcribe_helper import protocol

PROTO_FD = None  # set by helper_fake_main to the helper's real protocol fd
ENV_KEYS = ('LD_LIBRARY_PATH', 'HF_HOME', 'HUGGINGFACE_HUB_CACHE', 'XDG_CACHE_HOME',
            'ORT_LOG_LEVEL', 'PYTHONPATH')


def _fd_targets():
    targets = {}
    if not os.path.isdir('/proc/self/fd'):  # no /proc (macOS): the fd-leak test skips itself
        return targets
    for name in os.listdir('/proc/self/fd'):
        try:
            targets[name] = os.readlink(f'/proc/self/fd/{name}')
        except OSError:
            continue
    return targets


def _state_path(name):
    return os.path.join(os.environ['HELPER_FAKE_STATE'], name)


def _first_call_ever():
    # one token file shared by every helper process of a test, so a restart sees the failure already spent
    try:
        os.close(os.open(_state_path('fail_once'), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


def _log_window():
    if os.environ.get('HELPER_FAKE_STATE'):
        with open(_state_path('windows'), 'ab') as f:
            f.write(b'w')


def _segment(i, text):
    start = i * 0.1 + 0.2
    end = start + 0.1
    return {'start': start, 'end': end, 'text': text,
            'words': [{'word': text, 'start': start, 'end': end}]}


class FakeBackend:
    def load(self, req):
        self.load_req = req
        model = req.get('model') or os.path.basename(req.get('model_dir') or '') or 'ok'
        if model == 'fail-load':
            raise protocol.BackendError('load', 'fake load failure', 'RuntimeError')
        if model == 'file-error-load':
            raise protocol.BackendError('load', 'fake model file error', 'RuntimeError', model_file_error=True)
        if model == 'other-load':
            raise protocol.BackendError('other', 'CUDA error: fake other load failure', 'RuntimeError')
        if model == 'oom-load':
            raise protocol.BackendError('oom', protocol.LOAD_OOM_MESSAGE, 'RuntimeError')
        if model == 'cpu-retry-failed-load':
            raise protocol.BackendError('other', 'fake cpu retry failure', 'RuntimeError', auto_cuda_failed=True)
        if model == 'unavailable-load':
            raise protocol.BackendError('unavailable', 'fake unavailable', 'ImportError')
        if model == 'crash-on-load':
            os._exit(3)
        if model == 'hang-load':
            logging.getLogger('helper.fake').warning('load started')
            while True:
                time.sleep(60)
        if model == 'slow-load':
            logging.getLogger('helper.fake').warning('load started')
            time.sleep(req.get('load_s', 1.5))
        if model == 'fallback-load':
            return {'device': 'cpu', 'compute_type': 'int8',
                    'fallback': {'from': 'cuda', 'reason': 'no_cuda_device'}, 'providers': None}
        return {'device': req.get('device', 'cpu'), 'compute_type': req.get('compute_type'),
                'fallback': None, 'providers': None}

    def decode(self, req, emit, cancelled):
        fake = (req.get('options') or {}).get('fake') or {}
        language = req.get('language')
        if isinstance(language, str) and language.startswith('fake:'):
            fake = json.loads(language[5:])
        text = fake.get('text', 'hello')
        if fake.get('echo_batch'):
            text = str((req.get('options') or {}).get('batch_size'))
        if fake.get('noise'):
            print('noise from print')
            os.write(1, b'noise from os.write\n')
        if fake.get('protocol_garbage'):
            os.write(PROTO_FD, b'this is not json\n')
        if fake.get('stderr_text'):
            sys.stderr.write(fake['stderr_text'] + '\n')
            sys.stderr.flush()
        if fake.get('stray_frame'):
            os.write(PROTO_FD, protocol.encode_frame({'id': 987654, 'ev': 'segment', **_segment(0, 'stray')}))
        if fake.get('log'):
            logging.getLogger('helper.fake').warning(fake['log'])
        if fake.get('log_exception'):
            try:
                raise ValueError('boom')
            except ValueError:
                logging.getLogger('helper.fake').exception(fake['log_exception'])
        if fake.get('memory_error'):
            raise MemoryError()
        if fake.get('probe_db'):
            probe = {}
            try:
                import database  # noqa: F401
            except Exception as exc:
                probe['database'] = type(exc).__name__
            try:
                sqlite3.connect(':memory:')
            except Exception as exc:
                probe['sqlite'] = type(exc).__name__
            emit({'ev': 'segment', **_segment(0, json.dumps(probe))})
            emit({'ev': 'done'})
            return
        if fake.get('hang'):
            while True:
                time.sleep(60)
        if fake.get('fail_once') and _first_call_ever():
            raise protocol.BackendError(fake['fail_once'], fake.get('error_text', f"fake {fake['fail_once']}"), 'FakeError')
        if fake.get('error'):
            raise protocol.BackendError(fake['error'], fake.get('error_text', f"fake {fake['error']}"), 'FakeError')
        if fake.get('report'):
            report = {k: os.environ.get(k) for k in ENV_KEYS}
            report['fds'] = _fd_targets()
            emit({'ev': 'info', 'language': 'en', 'language_probability': 0.99})
            emit({'ev': 'segment', **_segment(0, json.dumps(report))})
            emit({'ev': 'done'})
            return
        if fake.get('report_load'):
            fields = {k: self.load_req.get(k) for k in ('backend', 'device', 'model', 'model_dir', 'quantization')}
            report = _segment(0, json.dumps(fields))
            if req.get('mode') == 'parakeet':
                emit({'ev': 'result', 'segments': [report]})
            else:
                emit({'ev': 'info', 'language': 'en', 'language_probability': 0.99})
                emit({'ev': 'segment', **report})
                emit({'ev': 'done'})
            return
        if req.get('mode') == 'parakeet':
            windows = fake.get('windows', 1)
            for i in range(windows):
                if cancelled() and not fake.get('ignore_cancel'):
                    raise protocol.Cancelled()
                if fake.get('delay_s'):
                    time.sleep(fake['delay_s'])
                emit({'ev': 'progress', 'done_s': (i + 1) * 30.0, 'total_s': windows * 30.0})
                _log_window()
            emit({'ev': 'result', 'segments': [_segment(i, text) for i in range(windows)]})
            return
        emit({'ev': 'info', 'language': 'en', 'language_probability': 0.99})
        for i in range(fake.get('segments', 3)):
            if cancelled() and not fake.get('ignore_cancel'):
                raise protocol.Cancelled()
            if fake.get('delay_s'):
                time.sleep(fake['delay_s'])
            emit({'ev': 'segment', **_segment(i, text)})
            if 'exit_code' in fake and i + 1 >= fake.get('after', 0):
                sys.stderr.flush()
                os._exit(fake['exit_code'])
        if fake.get('no_terminal'):
            return
        emit({'ev': 'done'})
        if fake.get('done_then_raise'):
            raise RuntimeError('raised after done')

    def close(self):
        pass
