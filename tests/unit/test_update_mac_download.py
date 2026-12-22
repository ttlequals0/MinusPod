import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

import update_checker  # noqa: E402
from update_checker import build_status, mac_download_url  # noqa: E402

BASE = 'https://github.com/example/minuspod/releases/download'


def asset(tag, name=None, url=None, state='uploaded'):
    name = name or f'MinusPod-{tag.lstrip("v")}-arm64.dmg'
    return {'name': name, 'state': state,
            'browser_download_url': url or f'{BASE}/{tag}/{name}'}


def rel(tag, prerelease=False, assets=None):
    return {'tag_name': tag, 'prerelease': prerelease, 'draft': False,
            'published_at': '2026-07-22T20:00:00Z', 'body': '',
            'html_url': f'https://example.invalid/{tag}', 'assets': assets or []}


class TestMacDownloadUrl:
    def test_present(self):
        r = rel('v2.75.0', assets=[asset('v2.75.0')])
        assert mac_download_url(r) == f'{BASE}/v2.75.0/MinusPod-2.75.0-arm64.dmg'

    def test_absent(self):
        assert mac_download_url(rel('v2.75.0')) is None
        assert mac_download_url({'tag_name': 'v2.75.0', 'assets': None}) is None

    @pytest.mark.parametrize('name', [
        'MinusPod-2.75.0-x86_64.dmg', 'MinusPod-2.74.0-arm64.dmg', 'MinusPod-2.75.0-arm64.zip'])
    def test_wrong_arch_version_or_type(self, name):
        r = rel('v2.75.0', assets=[asset('v2.75.0', name=name)])
        assert mac_download_url(r) is None

    @pytest.mark.parametrize('url', [
        'http://github.com/example/minuspod/releases/download/v2.75.0/MinusPod-2.75.0-arm64.dmg',
        'https://evil.example/MinusPod-2.75.0-arm64.dmg',
        'https://github.com.evil.example/MinusPod-2.75.0-arm64.dmg',
        'https://user@github.com/example/MinusPod-2.75.0-arm64.dmg',
        'https://github.com:8443/example/MinusPod-2.75.0-arm64.dmg',
        'file:///tmp/MinusPod-2.75.0-arm64.dmg',
    ])
    def test_non_https_or_foreign_host_rejected(self, url):
        r = rel('v2.75.0', assets=[asset('v2.75.0', url=url)])
        assert mac_download_url(r) is None

    def test_objects_host_accepted(self):
        url = 'https://objects.githubusercontent.com/x/MinusPod-2.75.0-arm64.dmg'
        assert mac_download_url(rel('v2.75.0', assets=[asset('v2.75.0', url=url)])) == url

    def test_unfinished_upload_ignored(self):
        r = rel('v2.75.0', assets=[asset('v2.75.0', state='starter')])
        assert mac_download_url(r) is None


class TestBuildStatusMac:
    def test_mac_waits_for_the_dmg(self):
        s = build_status([rel('v2.75.0')], 'stable', current_version='2.74.0', mac_app=True)
        assert s['updateAvailable'] is False
        assert 'macDownloadUrl' not in s

    def test_mac_announces_with_the_dmg(self):
        r = rel('v2.75.0', assets=[asset('v2.75.0')])
        s = build_status([r], 'stable', current_version='2.74.0', mac_app=True)
        assert s['updateAvailable'] is True
        assert s['macDownloadUrl'].endswith('MinusPod-2.75.0-arm64.dmg')

    def test_other_platforms_unchanged(self):
        s = build_status([rel('v2.75.0')], 'stable', current_version='2.74.0')
        assert s['updateAvailable'] is True
        assert 'macDownloadUrl' not in s

    def test_up_to_date_has_no_url(self):
        r = rel('v2.74.0', assets=[asset('v2.74.0')])
        s = build_status([r], 'stable', current_version='2.74.0', mac_app=True)
        assert s['updateAvailable'] is False
        assert 'macDownloadUrl' not in s

    def test_channels_use_their_own_release(self):
        edge = rel('v2.76.0', prerelease=True)
        stable = rel('v2.75.0', assets=[asset('v2.75.0')])
        releases = [edge, stable]
        s = build_status(releases, 'stable', current_version='2.74.0', mac_app=True)
        assert s['updateAvailable'] is True and s['macDownloadUrl'].endswith('2.75.0-arm64.dmg')
        e = build_status(releases, 'edge', current_version='2.74.0', mac_app=True)
        assert e['updateAvailable'] is False


class TestGetUpdateStatusMacFlag:
    class Db:
        def get_setting(self, key):
            return 'stable'

        def get_setting_bool(self, key, default=True):
            return True

    def test_flag_follows_the_launcher_secret(self, monkeypatch):
        releases = [rel('v99.0.0', assets=[asset('v99.0.0')])]
        monkeypatch.setattr(update_checker, 'get_releases', lambda force=False: releases)
        monkeypatch.delenv('MINUSPOD_APP_LAUNCHER_SECRET', raising=False)
        assert 'macDownloadUrl' not in update_checker.get_update_status(self.Db())
        monkeypatch.setenv('MINUSPOD_APP_LAUNCHER_SECRET', 's')
        assert update_checker.get_update_status(self.Db())['macDownloadUrl'].endswith('99.0.0-arm64.dmg')
