"""One-shot step that marks installs with a password or feeds as already set up."""
GATE = 'setup_completed_existing_installs_v1'


def _rerun(db):
    conn = db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.execute("DELETE FROM settings WHERE key = 'setup_completed'")
    conn.commit()
    return conn


def _gate_recorded(conn):
    return conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone() is not None


def test_fresh_install_is_not_complete_and_the_gate_is_recorded(temp_db):
    assert temp_db.get_setting('setup_completed') is None
    assert _gate_recorded(temp_db.get_connection())


def test_existing_install_with_a_password_reads_as_complete(temp_db):
    conn = _rerun(temp_db)
    temp_db.set_setting('app_password', 'hash')
    temp_db._run_setup_completed_for_existing_installs(conn)
    assert temp_db.get_setting_bool('setup_completed') is True
    assert _gate_recorded(conn)


def test_existing_install_with_feeds_reads_as_complete(temp_db):
    temp_db.create_podcast('example-podcast', 'https://example.com/feed.xml', title='Example')
    conn = _rerun(temp_db)
    temp_db._run_setup_completed_for_existing_installs(conn)
    assert temp_db.get_setting_bool('setup_completed') is True


def test_the_step_runs_once(temp_db):
    conn = _rerun(temp_db)
    temp_db._run_setup_completed_for_existing_installs(conn)
    assert temp_db.get_setting('setup_completed') is None
    temp_db.set_setting('app_password', 'hash')
    temp_db._run_setup_completed_for_existing_installs(conn)
    assert temp_db.get_setting('setup_completed') is None


def test_an_explicit_completion_is_not_overwritten(temp_db):
    conn = _rerun(temp_db)
    temp_db.set_setting('setup_completed', 'false')
    temp_db.set_setting('app_password', 'hash')
    temp_db._run_setup_completed_for_existing_installs(conn)
    assert temp_db.get_setting('setup_completed') == 'false'
