"""Pure input parsers: no Discord connection, no database."""

from datetime import datetime

import pytest

from megling.cogs.balance import apply_amount, diff_block
from megling.cogs.embed import extract_embeds
from megling.cogs.raid import parse_raid_time
from megling.events import describe_options
from megling.utils import emojize, parse_emoji, valid_url

# -- utils --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["🛡️", "🟥", " 👍 ", ":shield:", ":red_square:", "1️⃣", "🇫🇷", "👨‍👩‍👧"]
)
def test_parse_emoji_unicode_and_shortcodes(text):
    emoji = parse_emoji(text)
    assert emoji is not None
    assert emoji.id is None


@pytest.mark.parametrize("animated", [False, True])
def test_parse_emoji_custom(animated):
    emoji = parse_emoji(f"<{'a' if animated else ''}:pepe:123456789012345678>")
    assert emoji is not None
    assert (emoji.name, emoji.id, emoji.animated) == ("pepe", 123456789012345678, animated)


@pytest.mark.parametrize(
    "text",
    ["", "tank", ":not_a_real_emoji_name:", "a🛡️", "<:pepe:123>"],  # id too short
)
def test_parse_emoji_rejects(text):
    assert parse_emoji(text) is None


def test_emojize():
    assert emojize(":coin: Balance") == "🪙 Balance"
    assert emojize("no shortcode") == "no shortcode"


@pytest.mark.parametrize("url", ["https://example.com/a.png", "http://x.y"])
def test_valid_url(url):
    assert valid_url(url)


@pytest.mark.parametrize("url", [None, "", "example.com", "ftp://x.y", "javascript:alert(1)"])
def test_invalid_url(url):
    assert not valid_url(url)


# -- balance --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("current", "expression", "expected"),
    [
        (100, "+500", 600),
        (100, "500", 600),  # a bare number adds
        (100, "-500", -400),  # balances may go negative
        (200, "+30%", 260),
        (200, "-30%", 140),
        (-100, "+10%", -110),  # percentages scale the balance itself: debt grows
        (100, " +5 ", 105),
    ],
)
def test_apply_amount(current, expression, expected):
    assert apply_amount(current, expression) == expected


@pytest.mark.parametrize("expression", ["", "abc", "+-5", "5.5", "=5", "%"])
def test_apply_amount_rejects(expression):
    assert apply_amount(0, expression) is None


def test_diff_block():
    assert diff_block(100, -30, 70) == "```diff\n100\n-30\n----------\n70\n```"


# -- raid times -----------------------------------------------------------------------

NOW = datetime(2026, 7, 5, 20, 0)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("21:00", datetime(2026, 7, 5, 21, 0)),  # later today
        ("19:00", datetime(2026, 7, 6, 19, 0)),  # already passed -> tomorrow
        ("06/07 21:00", datetime(2026, 7, 6, 21, 0)),
        ("01/01 10:00", datetime(2027, 1, 1, 10, 0)),  # already passed -> next year
        ("2026-08-01 18:30", datetime(2026, 8, 1, 18, 30)),
        ("01/08/2026 18:30", datetime(2026, 8, 1, 18, 30)),
        ("+2h30m", datetime(2026, 7, 5, 22, 30)),
        ("+45m", datetime(2026, 7, 5, 20, 45)),
    ],
)
def test_parse_raid_time(text, expected):
    assert parse_raid_time(text, now=NOW) == expected


@pytest.mark.parametrize("text", ["", "tomorrow", "+", "25:00", "+2d"])
def test_parse_raid_time_rejects(text):
    assert parse_raid_time(text, now=NOW) is None


# -- embeds ---------------------------------------------------------------------------


def test_extract_embeds_shapes():
    assert len(extract_embeds({"title": "a"})) == 1
    assert len(extract_embeds([{"title": "a"}, {"title": "b"}])) == 2
    assert len(extract_embeds({"embeds": [{"title": "a"}]})) == 1
    assert len(extract_embeds([{"title": str(i)} for i in range(15)])) == 10  # Discord cap


# -- audit log --------------------------------------------------------------------------


def test_describe_options_flattens_subcommands():
    options = [
        {
            "name": "start",
            "type": 1,
            "options": [
                {"name": "title", "type": 3, "value": "Molten Core"},
                {"name": "when", "type": 3, "value": "21:00"},
            ],
        }
    ]
    assert describe_options(options) == "title='Molten Core' when='21:00'"


def test_describe_options_truncates_long_values():
    described = describe_options([{"name": "text", "type": 3, "value": "x" * 500}])
    assert len(described) < 100
    assert described.endswith("…'")
