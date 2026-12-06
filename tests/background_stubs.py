"""Default stubs for daemon threads that would otherwise reach the network; a test opts back in with the marker."""
import sys

import pytest


def _noop(*args, **kwargs):
    return None


def _sync_finished(db, client, full, guids):
    sys.modules['community_sync_engine']._sync_lock.release()


def _probe_finished(db, client):
    status = sys.modules['community_status']
    status._cache.clear()
    status._probe_lock.release()


# Name -> {dotted target: replacement}. Targets are the work a thread runs, so the start/lock logic stays real.
STUBS = {
    'webhook': {'webhook_service._prepare_and_dispatch': _noop, 'email_service.send_event_email': _noop},
    'adsieve_sync': {'community_sync_engine._background_sync': _sync_finished},
    'adsieve_probe': {'community_status._run_probe': _probe_finished},
    'secondary_probe': {'llm_client._probe_secondary_provider_formats': _noop},
    'feed_refresh': {'main_app.routes._kick_background_refresh': _noop},
    'geo_lookup': {'geo_lookup.run_geo_lookup': _noop},
    'outbox_tick': {'community_outbox.outbox_tick': _noop},
    'primary_reprobe': {'api.settings.provider_phases._reprobe_primary': _noop},
    'rating_fingerprints': {'api.episodes.rating._fingerprint_job': _noop},
    'pricing_refresh': {'api.settings.provider_phases.force_refresh_pricing': _noop},
}
# Light modules the app imports later in a test; stub them even if not yet loaded.
EAGER = {'outbox_tick', 'primary_reprobe', 'pricing_refresh'}
_TARGETS = {
    name: [(*target.rpartition('.')[::2], replacement) for target, replacement in targets.items()]
    for name, targets in STUBS.items()
}


@pytest.fixture(autouse=True)
def _no_background_thread_work(request, monkeypatch):
    """Stub thread work; @pytest.mark.real_background('name', ...) keeps those real, a bare marker keeps all."""
    markers = list(request.node.iter_markers('real_background'))
    if any(not m.args for m in markers):
        keep = set(STUBS)
    else:
        keep = {name for m in markers for name in m.args}
    unknown = keep - set(STUBS)
    assert not unknown, f'unknown real_background names: {sorted(unknown)}'
    for name, targets in _TARGETS.items():
        if name in keep:
            continue
        for module, attr, replacement in targets:
            # A module no test has imported cannot have started its thread; importing it would boot the app.
            if name in EAGER:
                monkeypatch.setattr(f'{module}.{attr}', replacement)
            elif module in sys.modules:
                monkeypatch.setattr(sys.modules[module], attr, replacement)
