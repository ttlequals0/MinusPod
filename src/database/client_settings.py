"""The client API settings: one table of keys, defaults and ranges that the registry and the routes share."""

# ClientSettings.limits name -> (setting key, default, minimum, maximum)
CLIENT_LIMITS = {
    'profiles': ('client_max_profiles', 50, 1, 500),
    'devicesPerProfile': ('client_max_devices_per_profile', 25, 1, 100),
    'sessionsPerProfile': ('client_sessions_per_profile', 500_000, 10_000, 5_000_000),
    'sessionArchiveBytesPerProfile': ('client_session_archive_bytes_per_profile', 1024 ** 3, 16 * 1024 ** 2, 64 * 1024 ** 3),
    'itemsPerProfile': ('client_items_per_profile', 200_000, 10_000, 2_000_000),
    'itemBytesPerProfile': ('client_item_bytes_per_profile', 64 * 1024 * 1024, 8 * 1024 * 1024, 1024 * 1024 * 1024),
    'statisticsRowsPerProfile': ('client_statistics_rows_per_profile', 1_000_000, 100_000, 10_000_000),
    'eventRetentionDays': ('client_event_retention_days', 30, 1, 365),
    'latestPerRequest': ('client_latest_per_request', 10, 1, 50),
    'pairingCodeMinutes': ('client_pairing_code_minutes', 10, 1, 60),
    'pairingPinAttempts': ('client_pairing_max_attempts', 5, 3, 10),
    'requestsPerDay': ('client_requests_per_day', 50, 1, 1000),
    'newFeedsPerDay': ('client_new_feeds_per_day', 50, 1, 500),
}

def client_limit(db, name: str) -> int:
    """The stored value of a client limit, or its default when missing or not a number."""
    key, default, *_ = CLIENT_LIMITS[name]
    return db.get_setting_int(key, default)


# ClientSettings top-level name -> (setting key, default, minimum, maximum) for the whole-number settings
CLIENT_INT_SETTINGS = {
    'retentionProtectDays': ('client_retention_protect_days', 30, 1, 365),
}

# ClientSettings top-level name -> (setting key, default) for the true or false settings
CLIENT_BOOL_SETTINGS = {
    'deviceCanAddProcessedShow': ('client_device_can_add_show', True),
    'retentionProtectInUse': ('client_retention_protect_in_use', True),
}


def client_int_setting(db, name: str) -> int:
    """The stored value of a whole-number client setting, or its default when missing or not a number."""
    key, default, *_ = CLIENT_INT_SETTINGS[name]
    return db.get_setting_int(key, default)


def client_bool_setting(db, name: str) -> bool:
    """The stored value of a true or false client setting, or its default when missing."""
    key, default = CLIENT_BOOL_SETTINGS[name]
    return db.get_setting_bool(key, default)

FEEDBACK_MODES = ('review', 'direct')
DEFAULT_FEEDBACK_MODE = 'review'
DEFAULT_SERVER_NAME = 'MinusPod'
MAX_SERVER_NAME_LENGTH = 64
