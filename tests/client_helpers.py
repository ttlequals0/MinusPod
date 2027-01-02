"""Helpers for tests of the client identity tables."""


def issue_device(db, profile_id, device_id='dev-1', *, name=None, app_id='app.example', paired_by=None,
                 app_version=None):
    """Issue a device token through a pairing code, the path the server takes."""
    code = db.create_pairing_code(profile_id, created_by_device_id=paired_by)
    status, issued = db.pair_device(qr_token=code['qr_token'], device_id=device_id, device_name=name or device_id,
                                    app_id=app_id, app_version=app_version)
    assert status == 'ok', status
    return issued


def profile_by_username(db, username):
    match = next((p for p in db.list_profiles() if p['username'] == username), None)
    return None if match is None else db.get_profile(match['id'])


def new_feeds_used_today(db, profile_id):
    """The profile's count of new feeds on the ledger for today."""
    # Inline: test modules import this file before bootstrap sets up the environment.
    from database.client_requests import local_day
    from database.settings import instance_zone
    row = db.get_connection().execute(
        "SELECT added FROM client_feed_additions WHERE profile_id = ? AND day = ?",
        (profile_id, local_day(instance_zone(db)))).fetchone()
    return row['added'] if row else 0
