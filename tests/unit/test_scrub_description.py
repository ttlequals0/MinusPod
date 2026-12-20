"""Tests for prompt text normalization helpers."""
import time

import pytest

from utils.prompt import format_detection_notes_block, scrub_description, strip_html


def test_scrub_description_strips_html_and_normalizes_content():
    description = (
        "\n<p> Welcome &amp; hello at 1:02. </p>   \n\n"
        "<div>Discussion at 0:45 <br/>continued. </div>\n"
        "<div>More at 01:02:03 and https://example.com/path/to/page</div>\n"
    )

    assert scrub_description(description) == (
        "Welcome & hello at XX:XX.\n"
        "Discussion at XX:XX\ncontinued.\n"
        "More at XX:XX and https://example.com/..."
    )


def test_scrub_description_truncates_at_a_word_boundary():
    assert scrub_description("one two three four", max_length=15, split_location=0.0) == "... three four"
    assert scrub_description("one two three four", max_length=15, split_location=0.33) == "one ... four"
    assert scrub_description("one two three four", max_length=15, split_location=0.50) == "one ... four"
    assert scrub_description("one two three four", max_length=15, split_location=0.67) == "one two ...four"
    assert scrub_description("one two three four", max_length=15, split_location=1.0) == "one two ..."
    assert scrub_description("one two three four", max_length=16, split_location=1.0) == "one two three..."
    assert scrub_description("one two three four", max_length=16, split_location=0.0) == "... three four"


def test_scrub_description_truncates_unbroken_text_correctly():
    assert scrub_description("abcdefghij", max_length=5, split_location=0.0) == "...ij"
    assert scrub_description("abcdefghij", max_length=5, split_location=1.0) == "ab..."
    assert scrub_description("abcdefghij", max_length=5, split_location=0.5) == "a...j"


def test_scrub_description_edge_cases():
    assert scrub_description("") == ""
    assert scrub_description(None) == ""
    assert scrub_description("foo", max_length=None) == "foo"
    assert scrub_description("foo", max_length=-1) == "..."
    assert scrub_description("foo", max_length=0) == "..."
    assert scrub_description("foo", max_length=1) == "..."
    assert scrub_description("foo", max_length=2) == "..."
    assert scrub_description("foo", max_length=3) == "foo"
    assert scrub_description("fooo", max_length=3) == "..."
    assert scrub_description("fooo", max_length=4) == "fooo"
    assert scrub_description("foooo", max_length=4) == "f..."


HOSTILE_FILLERS = [' ', '\n', '\u00a0', ' \n', '\t \n', '<', '1', 'a-', '1:1:']


@pytest.mark.parametrize('filler', HOSTILE_FILLERS)
@pytest.mark.parametrize('call', [scrub_description, strip_html, format_detection_notes_block])
def test_prompt_text_helpers_are_linear_on_hostile_input(call, filler):
    text = 'x' + filler * (60_000 // len(filler)) + 'y'
    start = time.perf_counter()
    call(text)
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize('text,expected', [
    ('a  \n \n\n b', 'a\n b'),
    ('a\n  b', 'a\n b'),
    ('a \u00a0\n\u00a0 \n\n  b', 'a\n b'),
    ('a\n\u00a0\u00a0b', 'a\n\u00a0\u00a0b'),
    ('a \u00a0\u00a0 b', 'a \u00a0\u00a0 b'),
])
def test_blank_line_collapse_keeps_trailing_spaces_after_the_last_break(text, expected):
    assert scrub_description(text) == expected


def test_strip_html_keeps_text_after_an_unclosed_angle_bracket():
    assert strip_html('<b>x</b> 1 < 2 <i') == 'x 1 < 2 <i'
    assert strip_html('a<b<c>d') == 'ad'
    assert strip_html('a<>b') == 'a<>b'


def test_timestamp_scrub_keeps_prefixed_and_mid_run_matches():
    assert scrub_description('1:02:03 and 1234:56 and 12:34:567') == 'XX:XX and 12XX:XX and XX:XX7'
