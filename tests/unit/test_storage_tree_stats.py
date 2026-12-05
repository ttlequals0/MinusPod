"""_tree_stats returns what the old rglob walk returned and survives races."""
import os

import storage as storage_module
from storage import _tree_stats
from utils.episode_paths import is_peaks_housekeeping_name


def _rglob_stats(root):
    """The previous algorithm, kept as the reference."""
    total, count = 0, 0
    for f in root.rglob('*'):
        if f.is_file() and not is_peaks_housekeeping_name(f.name):
            total += f.stat().st_size
            count += 1
    return total, count


def _tree(tmp_path):
    root = tmp_path / 'show'
    (root / 'a' / 'b' / 'c').mkdir(parents=True)
    (root / 'empty').mkdir()
    (root / 'one.mp3').write_bytes(b'x' * 100)
    (root / 'a' / 'two.mp3').write_bytes(b'x' * 250)
    (root / 'a' / 'b' / 'c' / 'three.txt').write_bytes(b'x' * 7)
    (root / 'a' / 'b' / 'ep-original.peaks.lock').write_bytes(b'x' * 999)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'hidden.bin').write_bytes(b'x' * 5000)
    (tmp_path / 'target.bin').write_bytes(b'x' * 40)
    os.symlink(tmp_path / 'target.bin', root / 'link-to-file')
    os.symlink(outside, root / 'link-to-dir')
    os.symlink(tmp_path / 'missing', root / 'dangling')
    return root


def test_matches_rglob_walk_with_symlinks(tmp_path):
    root = _tree(tmp_path)
    assert _tree_stats(root) == _rglob_stats(root) == (100 + 250 + 7 + 40, 4)


def test_empty_directory(tmp_path):
    assert _tree_stats(tmp_path) == (0, 0)


def test_file_deleted_between_listing_and_stat_is_skipped(tmp_path, monkeypatch):
    root = _tree(tmp_path)
    real_scandir = os.scandir

    class Entry:
        def __init__(self, entry):
            self._entry = entry
            self.name, self.path = entry.name, entry.path
            self.is_dir, self.is_file = entry.is_dir, entry.is_file

        def stat(self, *args, **kwargs):
            if self.name == 'one.mp3':
                raise FileNotFoundError(self.path)
            return self._entry.stat(*args, **kwargs)

    class Scan:
        def __init__(self, path):
            self._scan = real_scandir(path)

        def __enter__(self):
            return (Entry(e) for e in self._scan.__enter__())

        def __exit__(self, *exc):
            return self._scan.__exit__(*exc)

    monkeypatch.setattr(storage_module.os, 'scandir', Scan)
    assert _tree_stats(root) == (250 + 7 + 40, 3)


def test_unreadable_directory_is_skipped(tmp_path, monkeypatch):
    root = _tree(tmp_path)
    real_scandir = os.scandir

    def scandir(path):
        if str(path).endswith(os.sep + 'a'):
            raise PermissionError(path)
        return real_scandir(path)

    monkeypatch.setattr(storage_module.os, 'scandir', scandir)
    assert _tree_stats(root) == (100 + 40, 2)
