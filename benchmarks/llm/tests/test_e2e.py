"""End-to-end seconds scoring: metrics, skip reasons, marker bucket selection."""
from __future__ import annotations

import json

import pytest

from benchmark import corpus
from benchmark.corpus import EpisodeMetadata
from benchmark.e2e import cut_markers, format_report, run_e2e, score_episode
from benchmark.metrics import aggregate_seconds, score_seconds, union_spans

BASE = "http://your-server:8000"
SEGMENTS = [
    {"start": 0.0, "end": 50.0, "text": "welcome"},
    {"start": 50.0, "end": 100.0, "text": "brought to you by Acme"},
]
TRUTH = "start: 0:50\nend: 1:40\ntext: brought to you by Acme\n"


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code, self._body, self.text = status_code, body, str(body)

    def json(self):
        return self._body


class FakeClient:
    def __init__(self, routes):
        self.routes = routes
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        for suffix, resp in self.routes.items():
            if url.endswith(suffix):
                return resp
        return FakeResponse(404, {})


def write_ep(root, ep_id="ep-example-podcast-a1b2c3d4e5f6", truth=TRUTH):
    ep_dir = root / ep_id
    ep_dir.mkdir(parents=True)
    corpus.write_metadata(ep_dir, EpisodeMetadata(
        ep_id=ep_id, podcast_slug="example-podcast", podcast_name="Example Podcast",
        episode_id="a1b2c3d4e5f6", title="t", duration=100.0,
        segments_hash=corpus.hash_segments(SEGMENTS),
    ))
    (ep_dir / "truth.txt").write_text(truth)
    return ep_dir


def routes(episode, segments=SEGMENTS, seg_status=200):
    ep_url = "/feeds/example-podcast/episodes/a1b2c3d4e5f6"
    return {
        ep_url + "/original-segments": FakeResponse(seg_status, {"segments": segments}),
        ep_url: FakeResponse(200, episode),
        "/api/v1/health": FakeResponse(200, {"version": "9.9.9"}),
    }


# metrics

def test_union_merges_overlaps_and_clips():
    assert union_spans([(10, 20), (5, 12), (30, 40), (-5, 2), (90, 120)], hi=100) == [(0.0, 2), (5, 20), (30, 40), (90, 100)]


def test_overlapping_cuts_not_double_counted():
    s = score_seconds([(10, 30), (20, 40)], [(10, 40)], 100)
    assert s.cut_seconds == 30 and s.overlap_seconds == 30
    assert s.precision == 1.0 and s.recall == 1.0


def test_partial_overlap():
    s = score_seconds([(10, 30)], [(20, 50)], 100)
    assert (s.cut_seconds, s.truth_seconds, s.overlap_seconds) == (20, 30, 10)
    assert (s.false_cut_seconds, s.missed_seconds) == (10, 20)
    assert s.precision == 0.5 and s.recall == pytest.approx(1 / 3)


@pytest.mark.parametrize("cuts,truth,false_cut,missed,precision,recall,no_ad_correct", [
    ([], [], 0, 0, None, None, True),
    ([(10, 20)], [], 10, 0, 0.0, None, False),
    ([], [(10, 20)], 0, 10, None, 0.0, False),
])
def test_empty_cases(cuts, truth, false_cut, missed, precision, recall, no_ad_correct):
    s = score_seconds(cuts, truth, 100)
    assert (s.false_cut_seconds, s.missed_seconds) == (false_cut, missed)
    assert (s.precision, s.recall, s.no_ad_correct) == (precision, recall, no_ad_correct)


def test_micro_aggregation_sums_seconds():
    a = score_seconds([(0, 10)], [(0, 10)], 100)
    b = score_seconds([(0, 90)], [(0, 10)], 100)
    c = score_seconds([], [], 100)
    agg = aggregate_seconds([a, b, c])
    assert agg["cut_seconds"] == 100 and agg["truth_seconds"] == 20
    assert agg["precision"] == pytest.approx(20 / 100) and agg["recall"] == 1.0
    assert agg["no_ad_episodes_correct"] == 1


def test_aggregate_empty_ratios_none():
    agg = aggregate_seconds([score_seconds([], [], 100)])
    assert agg["precision"] is None and agg["recall"] is None


# marker buckets

def test_cut_markers_uses_admarkers_only():
    ep = {
        "adMarkers": [{"start": 1, "end": 2}, {"start": 3, "end": 4, "was_cut": True}, {"start": 5, "end": 6, "was_cut": False}],
        "pendingReviewMarkers": [{"start": 7, "end": 8}],
        "rejectedAdMarkers": [{"start": 9, "end": 10}],
        "keptMarkers": [{"start": 11, "end": 12}],
    }
    assert [m["start"] for m in cut_markers(ep)] == [1, 3]


# episode scoring

def test_score_episode_scores_and_reports_pending(tmp_path):
    ep_dir = write_ep(tmp_path)
    episode = {
        "status": "completed",
        "adMarkers": [{"start": 40.0, "end": 90.0}],
        "pendingReviewMarkers": [{"start": 90.0, "end": 100.0}],
    }
    row = score_episode(FakeClient(routes(episode)), BASE, ep_dir)
    assert row.score.cut_seconds == 50 and row.score.overlap_seconds == 40
    assert row.score.false_cut_seconds == 10 and row.score.missed_seconds == 10
    assert row.pending_review_seconds == 10


OTHER_AUDIO = [{"start": 0.0, "end": 99.0, "text": "different audio"}]


@pytest.mark.parametrize("client_routes,truth,expected", [
    (routes({"status": "completed"}, segments=OTHER_AUDIO), TRUTH, "hash mismatch"),
    (routes({"status": "processing"}), TRUTH, "not completed"),
    ({}, TRUTH, "unavailable"),
    (routes({"status": "completed"}, segments=[]), TRUTH, "no original segments"),
    (routes({"status": "completed"}), "not a truth file", "truth unreadable"),
])
def test_skip_reasons(tmp_path, client_routes, truth, expected):
    ep_dir = write_ep(tmp_path, truth=truth)
    out = score_episode(FakeClient(client_routes), BASE, ep_dir)
    assert isinstance(out, str) and expected in out


def test_status_is_checked_before_segments_are_fetched(tmp_path):
    ep_dir = write_ep(tmp_path)
    client = FakeClient(routes({"status": "processing"}))
    score_episode(client, BASE, ep_dir)
    assert not any(u.endswith("/original-segments") for u in client.urls)


def test_run_e2e_filters_totals_and_report(tmp_path):
    write_ep(tmp_path)
    write_ep(tmp_path, ep_id="ep-example-podcast-zzz", truth="# Verified: no ads in this episode.\n")
    episode = {"status": "completed", "adMarkers": [{"start": 50.0, "end": 100.0}]}
    client = FakeClient(routes(episode))
    result = run_e2e(client, BASE, tmp_path, only=["ep-example-podcast-a1b2c3d4e5f6"])
    assert result["scored"] == 1 and result["app_version"] == "9.9.9"
    assert result["totals"]["precision"] == 1.0 and result["totals"]["recall"] == 1.0
    json.dumps(result)
    text = format_report(result)
    assert "| TOTAL (micro) |" in text and "app version: 9.9.9" in text

    both = run_e2e(FakeClient(routes(episode)), BASE, tmp_path)
    assert both["scored"] == 2
    assert both["totals"]["precision"] == pytest.approx(50 / 100)
