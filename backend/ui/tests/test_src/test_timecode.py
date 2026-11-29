"""The timecode linkifier: what becomes a link, and what stays text.

Every assertion here is a sentence the page will show a reader, so the cases are
the ones people actually write: a stamp at either end of a sentence, a clock hour,
a ratio, and a URL that happens to contain digits. A stamp that links wrongly
points at the wrong second while looking right, which is worse than not linking.
"""

from ui.src.timecode import linkify


def test_a_timecode_at_the_very_start_becomes_a_link():
    assert linkify("12:34 intro") == '<a href="?t=754">12:34</a> intro'


def test_a_timecode_at_the_very_end_becomes_a_link():
    assert linkify("listen from 1:23:45") == (
        'listen from <a href="?t=5025">1:23:45</a>'
    )


def test_a_full_hour_form_becomes_a_link():
    assert linkify("at 1:23:45 the cam fires") == (
        'at <a href="?t=5025">1:23:45</a> the cam fires'
    )


def test_an_aspect_ratio_is_not_a_seek():
    assert linkify("framed at 16:9") == "framed at 16:9"


def test_a_one_digit_second_is_not_a_seek():
    assert linkify("3:4") == "3:4"


def test_minutes_past_59_are_not_a_seek():
    assert linkify("75:30") == "75:30"


def test_seconds_past_59_are_not_a_seek():
    assert linkify("12:60") == "12:60"


def test_a_timecode_inside_a_word_is_text():
    assert linkify("abc12:34 and 12:34x") == "abc12:34 and 12:34x"


def test_a_stamp_run_together_with_another_is_text():
    assert linkify("12:34:56:78") == "12:34:56:78"


def test_a_timecode_keeping_sentence_punctuation():
    assert linkify("at 12:34.") == 'at <a href="?t=754">12:34</a>.'


def test_a_url_becomes_an_anchor_that_opens_safely():
    assert linkify("see http://example.com/x") == (
        'see <a href="http://example.com/x" rel="noopener noreferrer" '
        'target="_blank">http://example.com/x</a>'
    )


def test_a_url_with_a_colon_and_digits_is_not_also_a_seek():
    assert linkify("clip at https://example.com/v/12:34") == (
        'clip at <a href="https://example.com/v/12:34" rel="noopener noreferrer" '
        'target="_blank">https://example.com/v/12:34</a>'
    )


def test_trailing_punctuation_stays_out_of_the_url():
    assert linkify("read https://example.com/x, then act.") == (
        'read <a href="https://example.com/x" rel="noopener noreferrer" '
        'target="_blank">https://example.com/x</a>, then act.'
    )


def test_an_ampersand_in_a_url_is_escaped_for_the_attribute():
    assert linkify("http://example.com/?a=1&b=2") == (
        '<a href="http://example.com/?a=1&amp;b=2" rel="noopener noreferrer" '
        'target="_blank">http://example.com/?a=1&amp;b=2</a>'
    )


def test_user_text_is_escaped_around_the_links():
    assert linkify("<b>12:34</b>") == ('&lt;b&gt;<a href="?t=754">12:34</a>&lt;/b&gt;')


def test_a_markup_injection_through_the_url_is_escaped():
    out = linkify('http://example.com/"onmouseover=alert(1)')
    # One anchor, and the quote that tried to leave the attribute is &quot; inside it.
    assert out.count("<a") == 1
    assert 'href="http://example.com/&quot;onmouseover=alert(1' in out


def test_an_empty_text_is_an_empty_markup():
    assert linkify("") == ""


def test_a_none_text_is_an_empty_markup():
    assert linkify(None) == ""
