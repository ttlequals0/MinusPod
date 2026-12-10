"""Runs the helper entry point with the fake backend, for tests that spawn a process."""
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'src')]

from tests import helper_fakes  # noqa: E402
from tests.helper_fakes import FakeBackend  # noqa: E402
from transcribe_helper.__main__ import main  # noqa: E402


def _block_db():
    sys.modules['database'] = None

    def refuse(*args, **kwargs):
        raise RuntimeError('the helper must not open a database')

    sqlite3.connect = refuse


def _record_protocol_fd():
    real_dup = os.dup

    def dup(fd):
        new = real_dup(fd)
        if fd == 1 and helper_fakes.PROTO_FD is None:
            helper_fakes.PROTO_FD = new
        return new

    os.dup = dup


if __name__ == '__main__':
    _record_protocol_fd()
    if '--block-db' in sys.argv:
        _block_db()
    os._exit(main(backends={'local': FakeBackend, 'parakeet': FakeBackend}))
