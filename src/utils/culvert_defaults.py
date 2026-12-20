"""Culvert setting keys, default server and readers, importable without the relay modules."""
CULVERT_DEFAULT_SERVER_URL = 'https://culvert.minuspod.app'
CULVERT_ENABLED_KEY = 'culvert_enabled'
CULVERT_SERVER_URL_KEY = 'culvert_server_url'
_TRUE = ('true', '1', 'yes', 'on')


class SettingRows:
    """get_setting over rows that were read in one query."""

    def __init__(self, rows: dict[str, str]):
        self._rows = rows

    def get_setting(self, key: str) -> str | None:
        return self._rows.get(key)


def culvert_enabled(source) -> bool:
    """True when the on switch is set; source is the database or SettingRows."""
    return (source.get_setting(CULVERT_ENABLED_KEY) or '').strip().lower() in _TRUE


def culvert_server_url(source) -> str:
    """The stored relay server, or the default when none is stored."""
    return source.get_setting(CULVERT_SERVER_URL_KEY) or CULVERT_DEFAULT_SERVER_URL
