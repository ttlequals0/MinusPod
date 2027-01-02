"""The import schema declares every key of an exported session, and an old-style file still validates."""
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from session_archive import export_session

SCHEMA = json.loads((Path(__file__).resolve().parents[2] / 'docs/client-api/minuspod-import.schema.json').read_text())
SESSION_PROPERTIES = SCHEMA['properties']['sessions']['items']['properties']
ROW = {
    'session_id': '0b7c1a52-3f0e-4d6e-9c1a-5a8e2f4d7b10', 'show_key': 'example-podcast', 'episode_id': 'a1b2c3d4e5f6',
    'started_at': 1_800_000_000_000, 'utc_offset_minutes': -300, 'wall_seconds': 120.5, 'from_position': 0.0,
    'to_position': 180.0, 'speed': 1.5, 'skipped_seconds': 4.0, 'device_id': 'phone', 'slug': 'example-podcast',
    'media_version': 2, 'audio': 'clean', 'trim_saved_seconds': 1.25, 'ad_seconds_saved': 30.0,
    'end_reason': 'finished', 'episode_title': 'Episode 1', 'show_title': 'Example Podcast',
    'original_from': 0.0, 'original_to': 210.0,
}
BARE = {'format': 'minuspod-import', 'version': 1, 'source': {'app': 'minuspod'}, 'shows': []}


def errors(document):
    return list(Draft202012Validator(SCHEMA).iter_errors(document))


def test_every_key_export_session_can_write_is_a_declared_property():
    assert set(export_session(ROW)) <= set(SESSION_PROPERTIES)
    assert set(export_session({**ROW, 'original_from': None, 'original_to': None})) < set(export_session(ROW))


def test_an_export_with_every_session_field_validates():
    document = {**BARE, 'profile': {'username': 'example-user', 'displayName': 'Example User'},
                'shows': [{'sourceId': 'example-podcast', 'title': 'Example Podcast'}], 'sessions': [export_session(ROW)]}
    assert errors(document) == []


def test_nullable_fields_validate_as_null():
    row = {**ROW, 'media_version': None, 'episode_title': None, 'show_title': None}
    assert errors({**BARE, 'sessions': [export_session(row)]}) == []


def test_an_old_style_file_still_validates():
    old = {**BARE, 'profile': {'username': 'example-user'}, 'shows': [{'sourceId': 's', 'title': 'Show'}],
           'sessions': [{'sourceId': 'x', 'showSourceId': 's', 'startedAt': 1, 'wallSeconds': 2}]}
    assert errors(BARE) == [] and errors(old) == []


def test_an_unlisted_enum_value_is_rejected():
    bad = {**BARE, 'sessions': [{**export_session(ROW), 'endReason': 'crashed'}]}
    assert errors(bad) != []
