import math
import os
import subprocess
import sys

import httpx
import pytest
from openai import APIStatusError, AuthenticationError, RateLimitError, UnprocessableEntityError

from systemone import protocol
from systemone.protocol import (
    JevReviewValidationError,
    RequestLimitError,
    _review_answers,
    build_payload,
    jev_ask,
    jev_review_questions,
    parse_response,
)


ANSWER_BODY = {
    "answers": {"s1": {"noul": 0.98}, "s2": {"noul": 0.02}},
    "usage": {"input_tokens": 1000, "output_tokens": 5, "cost": 0.25},
}
REVIEW_QUESTIONS = {
    "evidence": {"type": "noul"},
    "choice": {"type": "choice", "criteria": {"unknown": "none", "word": "word"}},
}
REVIEW_BODY = {
    "answers": {
        "evidence": {"noul": 0.96},
        "choice": {"choice": "word", "confidence": 0.94,
                    "probabilities": {"unknown": 0.1, "word": 0.9}},
    },
    "usage": {"input_tokens": 3, "output_tokens": 2},
}


def test_payload_preserves_source_question_ids_and_full_shared_state():
    payload = build_payload(
        [{"sid": 8, "text": " first "}, {"sid": 9, "text": "second"}],
        model="jev-latest",
        uid="window-1",
        caller_context="episode cues",
    )
    assert payload["model"] == "jev-latest"
    assert payload["state"]["transcript"] == "L0008| first\nL0009| second"
    assert list(payload["questions"]) == ["s8", "s9"]
    assert "L0008" in payload["questions"]["s8"]["instructions"]
    assert payload["state"]["caller_context"] == "episode cues"
    assert payload["state"]["uid"] == "window-1"


def test_detection_validation_requires_every_answer_and_finite_probability():
    assert parse_response(ANSWER_BODY, {"s1", "s2"})["probabilities"] == {"s1": 0.98, "s2": 0.02}
    for value in (True, -0.01, 1.01, math.nan, math.inf, "0.5"):
        body = {"answers": {"s1": {"noul": value}}, "usage": {}}
        with pytest.raises(JevReviewValidationError, match="evidence_probability"):
            parse_response(body, {"s1"})
    with pytest.raises(JevReviewValidationError, match="answers_keys"):
        parse_response({"answers": {"s1": {"noul": 0.9}}}, {"s1", "s2"})


def test_missing_usage_stays_unknown_and_reported_cost_is_preserved():
    missing = parse_response({"answers": {"s1": {"noul": 0.9}}}, {"s1"})
    assert missing["input_tokens"] is None
    assert missing["output_tokens"] is None
    reported = parse_response(
        {"answers": {"s1": {"noul": 0.9}}, "usage": {"input_tokens": 7, "cost": 0.125}},
        {"s1"},
    )
    assert reported["input_tokens"] == 7
    assert reported["output_tokens"] is None
    assert reported["cost"] == 0.125


def test_review_validation_checks_complete_choice_distribution():
    parsed = _review_answers(REVIEW_BODY, REVIEW_QUESTIONS)
    assert parsed["answers"]["choice"]["choice"] == "word"
    for probabilities in (
        {"unknown": 0.2, "word": 0.2},
        {"unknown": 0.0, "word": math.inf},
        {"unknown": 0.0},
    ):
        body = {**REVIEW_BODY, "answers": {**REVIEW_BODY["answers"], "choice": {
            **REVIEW_BODY["answers"]["choice"], "probabilities": probabilities}}}
        with pytest.raises(JevReviewValidationError):
            _review_answers(body, REVIEW_QUESTIONS)


def test_detection_splits_questions_in_order_with_identical_state_and_validates_each_chunk():
    segments = [{"sid": sid, "text": f"line {sid}"} for sid in range(1, 6)]
    seen = []

    def fetcher(payload, **kwargs):
        seen.append((payload, kwargs))
        return {
            "answers": {key: {"noul": 0.98 if key in {"s2", "s3"} else 0.02}
                        for key in payload["questions"]},
            "usage": {"input_tokens": 10, "output_tokens": 2},
        }

    result = jev_ask(
        segments, model="jev-latest", fetcher=fetcher, max_questions=2,
        window_label="window-a", deadline_at=123.0,
    )
    assert [list(payload["questions"]) for payload, _ in seen] == [["s1", "s2"], ["s3", "s4"], ["s5"]]
    assert all(payload["state"] == seen[0][0]["state"] for payload, _ in seen)
    assert all(kwargs["request_kind"] == "detection" for _, kwargs in seen)
    assert all(kwargs["deadline_at"] == 123.0 for _, kwargs in seen)
    assert all(callable(kwargs["validate"]) for _, kwargs in seen)
    assert result["usage"] == {"input_tokens": 30, "output_tokens": 6, "cost": None}
    assert result["spans"] == [{"start_id": 2, "end_id": 3, "confidence": 0.98}]


def test_review_splits_questions_without_splitting_choice_options():
    questions = {
        "first": {"type": "noul"},
        "second": {"type": "noul"},
        "third": {"type": "choice", "criteria": {"no": "no", "yes": "yes"}},
    }
    seen = []

    def fetcher(payload, **kwargs):
        seen.append(payload)
        answers = {}
        for key, question in payload["questions"].items():
            answers[key] = ({"noul": 0.8} if question["type"] == "noul" else {
                "choice": "yes", "confidence": 0.9, "probabilities": {"no": 0.1, "yes": 0.9}})
        return {"answers": answers}

    result = jev_review_questions(
        state={"transcript": "unchanged"}, questions=questions, model="jev-latest",
        fetcher=fetcher, max_questions=2,
    )
    assert [list(payload["questions"]) for payload in seen] == [["first", "second"], ["third"]]
    assert all(payload["state"] == {"transcript": "unchanged"} for payload in seen)
    assert result["answers"]["third"]["choice"] == "yes"
    assert result["usage"] == {"input_tokens": None, "output_tokens": None, "cost": None}


def test_state_and_one_question_over_byte_limit_fails_before_dispatch():
    called = False

    def fetcher(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("oversized request was dispatched")

    with pytest.raises(RequestLimitError, match="state and one question"):
        jev_ask([{"sid": 1, "text": "x" * 1000}], model="jev-latest", fetcher=fetcher,
                max_request_bytes=300)
    assert called is False


def test_truncated_reply_is_terminal_coverage_failure():
    def fetcher(payload, **_kwargs):
        return {"answers": {key: {"noul": 0.9} for key in payload["questions"]}, "truncated": True}

    with pytest.raises(JevReviewValidationError, match="truncated_response"):
        jev_ask([{"sid": 1, "text": "line"}], model="jev-latest", fetcher=fetcher)


@pytest.mark.parametrize(
    "order",
    [
        "import systemone.adapter; import ad_detector; import llm_client",
        "import llm_client; import ad_detector; import systemone.adapter",
    ],
)
def test_cold_import_orders_do_not_create_cycles_or_require_runtime_setup(order):
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, ["src", env.get("PYTHONPATH", "")]))
    subprocess.run([sys.executable, "-c", order], check=True, env=env, timeout=20)


@pytest.fixture(autouse=True)
def _reset_learned_caps():
    protocol._learned_caps.clear()
    yield
    protocol._learned_caps.clear()


def _status_error(cls, status):
    request = httpx.Request("POST", "https://example.com/v1")
    return cls(f"HTTP {status}", response=httpx.Response(status, request=request), body=None)


class _Fetcher:
    """Rejects any request above `limit` questions with `error_factory()`."""

    url = "https://example.com/v1"

    def __init__(self, limit, error_factory):
        self.limit = limit
        self.error_factory = error_factory
        self.sizes = []

    def __call__(self, payload, **kwargs):
        self.sizes.append(len(payload["questions"]))
        if len(payload["questions"]) > self.limit:
            raise self.error_factory()
        return {"answers": {key: {"noul": 0.1} for key in payload["questions"]}}


def _segments(count):
    return [{"sid": sid, "text": f"line {sid}"} for sid in range(1, count + 1)]


@pytest.mark.parametrize("error_factory", [
    lambda: _status_error(UnprocessableEntityError, 422),
    lambda: _status_error(APIStatusError, 400),
    lambda: _status_error(APIStatusError, 413),
])
def test_rejected_request_is_halved_until_accepted(error_factory):
    fetcher = _Fetcher(64, error_factory)
    result = jev_ask(_segments(200), model="m", fetcher=fetcher)
    assert sorted(result["probabilities"]) == sorted(f"s{sid}" for sid in range(1, 201))
    assert fetcher.sizes == [200, 100, 50, 50, 50, 50]


def test_single_question_rejection_raises_original_error():
    error = _status_error(UnprocessableEntityError, 422)
    fetcher = _Fetcher(0, lambda: error)
    with pytest.raises(UnprocessableEntityError) as caught:
        jev_ask(_segments(1), model="m", fetcher=fetcher)
    assert caught.value is error
    assert fetcher.sizes == [1]


def test_always_rejected_payload_stops_after_four_halvings_and_learns_nothing():
    error = _status_error(UnprocessableEntityError, 422)
    fetcher = _Fetcher(0, lambda: error)
    with pytest.raises(UnprocessableEntityError) as caught:
        jev_ask(_segments(200), model="m", fetcher=fetcher)
    assert caught.value is error
    assert fetcher.sizes == [200, 100, 50, 25, 12]
    assert protocol._learned_caps.get(("https://example.com/v1", "m")) is None


@pytest.mark.parametrize("cls,status", [(RateLimitError, 429), (AuthenticationError, 401)])
def test_other_statuses_are_not_split(cls, status):
    fetcher = _Fetcher(0, lambda: _status_error(cls, status))
    with pytest.raises(cls):
        jev_ask(_segments(10), model="m", fetcher=fetcher)
    assert fetcher.sizes == [10]


def test_learned_cap_is_reused_by_later_calls():
    first = _Fetcher(64, lambda: _status_error(UnprocessableEntityError, 422))
    jev_ask(_segments(200), model="m", fetcher=first)
    second = _Fetcher(64, lambda: _status_error(UnprocessableEntityError, 422))
    jev_ask(_segments(200), model="m", fetcher=second)
    assert second.sizes == [50, 50, 50, 50]


def test_configured_lower_cap_wins_over_learned_cap():
    protocol._learned_caps.set(("https://example.com/v1", "m"), 50)
    fetcher = _Fetcher(64, lambda: _status_error(UnprocessableEntityError, 422))
    jev_ask(_segments(60), model="m", fetcher=fetcher, max_questions=20)
    assert fetcher.sizes == [20, 20, 20]


def test_context_overflow_400_is_not_split_by_questions():
    def overflow():
        request = httpx.Request("POST", "https://example.com/v1")
        return APIStatusError("request exceeds the available context size",
                              response=httpx.Response(400, request=request), body=None)
    fetcher = _Fetcher(0, overflow)
    with pytest.raises(APIStatusError):
        jev_ask(_segments(10), model="m", fetcher=fetcher)
    assert fetcher.sizes == [10]


def test_limit_needing_more_than_four_halvings_raises():
    fetcher = _Fetcher(5, lambda: _status_error(UnprocessableEntityError, 422))
    with pytest.raises(UnprocessableEntityError):
        jev_ask(_segments(200), model="m", fetcher=fetcher)
    assert fetcher.sizes == [200, 100, 50, 25, 12]
    assert protocol._learned_caps.get(("https://example.com/v1", "m")) is None


def test_learned_cap_expires_after_an_hour(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(protocol._learned_caps, "_clock", lambda: clock[0])
    first = _Fetcher(64, lambda: _status_error(UnprocessableEntityError, 422))
    jev_ask(_segments(200), model="m", fetcher=first)
    clock[0] += protocol.LEARNED_CAP_TTL_SECONDS - 1
    within = _Fetcher(64, lambda: _status_error(UnprocessableEntityError, 422))
    jev_ask(_segments(200), model="m", fetcher=within)
    assert within.sizes == [50, 50, 50, 50]
    clock[0] += protocol.LEARNED_CAP_TTL_SECONDS
    after = _Fetcher(64, lambda: _status_error(UnprocessableEntityError, 422))
    jev_ask(_segments(200), model="m", fetcher=after)
    assert after.sizes == [200, 100, 50, 50, 50, 50]


class _LabelFetcher(_Fetcher):
    def __init__(self, limit):
        super().__init__(limit, lambda: _status_error(UnprocessableEntityError, 422))
        self.labels = []

    def __call__(self, payload, **kwargs):
        self.labels.append(kwargs.get("window_label"))
        return super().__call__(payload, **kwargs)


def test_labels_unchanged_without_rechunk():
    fetcher = _LabelFetcher(1000)
    jev_ask(_segments(60), model="m", fetcher=fetcher, max_questions=20, window_label="w")
    assert fetcher.labels == ["w:1/3", "w:2/3", "w:3/3"]


def test_labels_carry_generation_after_rechunk_and_never_repeat():
    fetcher = _LabelFetcher(64)
    jev_ask(_segments(200), model="m", fetcher=fetcher, window_label="w")
    assert fetcher.labels == ["w", "w:r1:1/2", "w:r2:1/4", "w:r2:2/4", "w:r2:3/4", "w:r2:4/4"]
    assert len(set(fetcher.labels)) == len(fetcher.labels)
