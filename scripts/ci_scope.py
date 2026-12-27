"""Classify changed paths into CI areas and print key=value lines for GITHUB_OUTPUT."""
import argparse
import sys
from pathlib import PurePosixPath

KEYS = ('python_full', 'python_repo_text', 'frontend', 'browser', 'dashboard', 'ruff', 'all')


def classify_path(path):
    """Return the set of areas a changed path belongs to."""
    p = path.strip().removeprefix('./')
    if p == 'openapi.yaml':
        return {'backend', 'frontend'}
    if p.startswith('.github/'):
        return {'ci'}
    if p.startswith('frontend/') or p.startswith('design-guide/'):
        return {'frontend'}
    if p.startswith('admin-dashboard/'):
        return {'dashboard'}
    name = PurePosixPath(p).name
    if p.startswith('docs/') or name.endswith('.md') or name.startswith('LICENSE'):
        return {'docs'}
    return {'backend'}


def compute_scope(paths, force_all=False):
    """Map changed paths to boolean CI outputs; no paths means run everything."""
    paths = [p for p in (x.strip() for x in paths) if p]
    if force_all or not paths:
        return {k: True for k in KEYS}
    areas = set()
    for p in paths:
        areas |= classify_path(p)
    python_full = 'backend' in areas or 'ci' in areas
    frontend = 'frontend' in areas or 'ci' in areas
    dashboard = 'dashboard' in areas or 'ci' in areas
    return {
        'python_full': python_full,
        'python_repo_text': not python_full,
        'frontend': frontend,
        'browser': frontend,
        'dashboard': dashboard,
        'ruff': python_full or dashboard,
        'all': python_full and frontend and dashboard,
    }


def split_paths(text):
    """Paths from `git diff -z` output (NUL separated) or one per line."""
    return text.split('\0') if '\0' in text else text.splitlines()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='*')
    parser.add_argument('--all', action='store_true', help='force every area on')
    args = parser.parse_args(argv)
    paths = args.paths or ([] if args.all or sys.stdin.isatty() else split_paths(sys.stdin.read()))
    for key, value in compute_scope(paths, args.all).items():
        print(f'{key}={"true" if value else "false"}')


if __name__ == '__main__':
    main()
