"""The vendored Culvert contract fixtures: provenance, version and the replay coverage table."""
import json
import re
from pathlib import Path

import culvert_contract
from tests.culvert_replay_table import PLAYED, RELAY_ONLY, SKIPPED

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'culvert'


def _load(name):
    return json.loads((FIXTURES / name).read_text())


def _transcripts():
    return sorted(p.stem for p in FIXTURES.glob('*.json') if p.name not in ('index.json', 'source.json'))


def test_source_json_lists_every_vendored_file():
    source = _load('source.json')
    vendored = sorted(str(p.relative_to(FIXTURES)) for p in FIXTURES.rglob('*') if p.is_file() and p.name != 'source.json')
    assert source['fixtures'] == vendored
    assert source['repository'] == 'https://github.com/ttlequals0/Culvert'
    assert re.fullmatch(r'[0-9a-f]{40}', source['commit'])


def test_vendored_contract_version_is_the_pinned_one():
    assert _load('source.json')['contract_version'] == _load('index.json')['contract'] == culvert_contract.PINNED_CONTRACT_VERSION


def test_every_transcript_matches_the_pinned_contract():
    for name in _transcripts():
        assert _load(f'{name}.json')['contract'] == culvert_contract.PINNED_CONTRACT_VERSION, name


def test_index_lists_every_transcript():
    listed = sorted(entry['name'] for entry in _load('index.json')['fixtures'])
    assert listed == _transcripts()
    for entry in _load('index.json')['fixtures']:
        assert (FIXTURES / entry['file']).is_file()


def test_every_fixture_is_replayed_skipped_or_relay_only():
    tables = (set(PLAYED), set(SKIPPED), set(RELAY_ONLY))
    assert sum(len(t) for t in tables) == len(set().union(*tables)), 'a fixture is in more than one list'
    assert set().union(*tables) == set(_transcripts())


def test_relay_only_transcripts_have_no_app_step():
    for name in RELAY_ONLY:
        assert not [s for s in _load(f'{name}.json')['steps'] if s['actor'] == 'app'], name


def test_skipped_transcripts_name_a_reason():
    assert all(reason.strip() for reason in SKIPPED.values())
