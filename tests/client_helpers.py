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
