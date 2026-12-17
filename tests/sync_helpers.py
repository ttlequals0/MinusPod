"""Fixtures and fakes shared by the gPodder and Audiobookshelf sync tests."""
from tests.app_bootstrap import bootstrap

bootstrap('sync_helpers_test_')

import secrets_crypto  # noqa: E402
from database import Database  # noqa: E402


def sync_db(tmp_path, monkeypatch, *, passphrase, base_url=None, settings=None, secrets=None):
    """Yield a fresh Database with a master passphrase, optional BASE_URL, settings and encrypted secrets."""
    import main_app  # noqa: F401  # lazy: loads at test time; binds the app db before this one replaces the singleton
    previous = Database._instance
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', passphrase)
    if base_url:
        monkeypatch.setenv('DATA_DIR', str(tmp_path))
        monkeypatch.setenv('BASE_URL', base_url)
    secrets_crypto.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    for key, value in (settings or {}).items():
        instance.set_setting(key, value, is_default=False)
    for key, value in (secrets or {}).items():
        instance.set_secret(key, value)
    yield instance
    Database._instance = previous  # type: ignore[attr-defined]
    secrets_crypto.reset_cache()


def reset_sync_settings(database, prefix, secret_keys=()):
    """Clear every stored setting with the prefix and the named secrets."""
    for key in database.settings_with_prefix(prefix):
        database.clear_setting(key)
    for key in secret_keys:
        database.clear_secret(key)


class RecordingFake:
    """Replaces functions on a client module with methods of this object and records each call.

    Each replaced function `name` calls `self._name(*args)` after the server and credentials; a `fail`
    hook for the name may answer first.
    """

    def __init__(self, monkeypatch, module, names, *, leading=2):
        self.calls = []
        self.fail = {}
        self._leading = leading
        for name in names:
            monkeypatch.setattr(module, name, self._wrap(name))

    def _wrap(self, name):
        def call(*args):
            args = args[self._leading:]
            self.calls.append((name, args))
            hook = self.fail.get(name)
            if hook and (result := hook(args)) is not None:
                return result
            return getattr(self, f'_{name}')(*args)
        return call

    def names(self):
        return [c[0] for c in self.calls]

    def args(self, name):
        return [c[1] for c in self.calls if c[0] == name]
